"""Tests for setup_wizard module."""

import io
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from dotenv import dotenv_values
from telethon import TelegramClient
from telethon.errors import PasswordHashInvalidError, SessionPasswordNeededError
from telethon.tl import types
from telethon.tl.custom.qrlogin import QRLogin

from src.config_loader import load_config
from src.setup_wizard import (
    channel_entries,
    login,
    parse_phone,
    parse_selection,
    parse_time,
    parse_timezone,
    print_qr,
    qr_wait_seconds,
    render_files,
    sign_in_user,
    sign_in_with_code,
    sign_in_with_qr,
    write_files,
)


@pytest.mark.unit
@pytest.mark.parametrize(
    "text,expected",
    [
        ("1", [0]),
        ("1,4,7-9", [0, 3, 6, 7, 8]),
        (" 2 , 2, 1-2 ", [0, 1]),
        ("10", [9]),
    ],
)
def test_parse_selection_valid(text, expected):
    assert parse_selection(text, 10) == expected


@pytest.mark.unit
@pytest.mark.parametrize("text", ["", ",", "0", "11", "3-1", "a", "1-b", "1--2", "5-12"])
def test_parse_selection_invalid(text):
    with pytest.raises(ValueError):
        parse_selection(text, 10)


@pytest.mark.unit
def test_parse_time_and_timezone():
    assert parse_time("08:00") == "08:00"
    assert parse_timezone("Europe/Berlin") == "Europe/Berlin"
    with pytest.raises(ValueError):
        parse_time("8am")
    with pytest.raises(ValueError):
        parse_timezone("Mars/Base")


@pytest.mark.unit
def test_parse_phone():
    assert parse_phone("+7 999 123-45-67") == "+79991234567"
    with pytest.raises(ValueError, match="bot token"):
        parse_phone("123456789:ABC-DEF")
    with pytest.raises(ValueError):
        parse_phone("call me")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_login_logs_out_bot_session(tmp_path, monkeypatch):
    clients = []

    def make_client(*_args):
        is_bot = not clients
        client = SimpleNamespace(
            connect=AsyncMock(),
            is_user_authorized=AsyncMock(return_value=True),
            get_me=AsyncMock(return_value=SimpleNamespace(bot=is_bot, id=7, first_name="U")),
            log_out=AsyncMock(),
        )
        clients.append(client)
        return client

    monkeypatch.setattr("src.setup_wizard.TelegramClient", make_client)
    answers = iter(["12345", "hash"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))

    client, env, user_id = await login(tmp_path / "user")

    assert len(clients) == 2
    clients[0].log_out.assert_awaited_once()
    assert client is clients[1]
    assert user_id == 7
    assert env == {"TELEGRAM_API_ID": "12345", "TELEGRAM_API_HASH": "hash"}


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sign_in_with_code_restarts_after_expired_code():
    start = AsyncMock(
        side_effect=[
            ValueError("You also need to provide a phone_code_hash."),
            RuntimeError("3 consecutive sign-in attempts failed. Aborting"),
            None,
        ]
    )

    await sign_in_with_code(SimpleNamespace(start=start))

    assert start.await_count == 3


def make_unauthorized_client(**methods):
    defaults = {
        "connect": AsyncMock(),
        "is_user_authorized": AsyncMock(return_value=False),
        "start": AsyncMock(),
        "qr_login": AsyncMock(),
        "sign_in": AsyncMock(),
    }
    return SimpleNamespace(**(defaults | methods))


def make_qr(wait_effects, refreshed=None):
    expires = datetime.now(UTC) + timedelta(seconds=30)
    qr = SimpleNamespace(
        url="tg://login?token=abc",
        expires=expires,
        wait=AsyncMock(side_effect=wait_effects),
        _resp=types.auth.LoginToken(expires=expires, token=b"abc"),
    )

    async def recreate():
        if isinstance(refreshed, Exception):
            raise refreshed
        if refreshed is not None:
            qr._resp = refreshed

    qr.recreate = AsyncMock(side_effect=recreate)
    return qr


def login_success(user_id=7):
    return types.auth.LoginTokenSuccess(
        authorization=types.auth.Authorization(user=types.User(id=user_id))
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sign_in_user_skips_choice_when_session_is_authorized(monkeypatch):
    client = make_unauthorized_client()
    client.is_user_authorized.return_value = True
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("no prompt expected"))

    await sign_in_user(client)

    client.qr_login.assert_not_awaited()
    client.start.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sign_in_user_code_choice_uses_start(monkeypatch):
    client = make_unauthorized_client()
    monkeypatch.setattr("builtins.input", lambda _: "2")

    await sign_in_user(client)

    client.start.assert_awaited_once()
    client.qr_login.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sign_in_user_defaults_to_qr_and_refreshes_expired_token(monkeypatch, capsys):
    qr = make_qr([TimeoutError(), None])
    client = make_unauthorized_client(qr_login=AsyncMock(return_value=qr))
    monkeypatch.setattr("builtins.input", lambda _: "")

    await sign_in_user(client)

    qr.recreate.assert_awaited_once()
    assert qr.wait.await_count == 2
    assert "Link Desktop Device" in capsys.readouterr().out
    client.start.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sign_in_with_qr_asks_2fa_password_until_accepted(monkeypatch):
    qr = make_qr([SessionPasswordNeededError(request=None)])
    client = make_unauthorized_client(
        qr_login=AsyncMock(return_value=qr),
        sign_in=AsyncMock(side_effect=[PasswordHashInvalidError(request=None), None]),
    )
    passwords = iter(["wrong", "right"])
    monkeypatch.setattr("src.setup_wizard.getpass.getpass", lambda _: next(passwords))

    await sign_in_with_qr(client)

    assert [c.kwargs for c in client.sign_in.await_args_list] == [
        {"password": "wrong"},
        {"password": "right"},
    ]
    qr.recreate.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sign_in_with_qr_reasks_empty_2fa_password(monkeypatch):
    qr = make_qr([SessionPasswordNeededError(request=None)])
    client = make_unauthorized_client(qr_login=AsyncMock(return_value=qr))
    passwords = iter(["", "right"])
    monkeypatch.setattr("src.setup_wizard.getpass.getpass", lambda _: next(passwords))

    await sign_in_with_qr(client)

    client.sign_in.assert_awaited_once_with(password="right")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sign_in_with_qr_finishes_login_accepted_during_refresh():
    success = login_success()
    qr = make_qr([TimeoutError()], refreshed=success)
    client = make_unauthorized_client(qr_login=AsyncMock(return_value=qr), _on_login=AsyncMock())

    assert await sign_in_with_qr(client) is True

    client._on_login.assert_awaited_once_with(success.authorization.user)
    assert qr.wait.await_count == 1


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sign_in_with_qr_follows_dc_migration_during_refresh():
    success = login_success()
    qr = make_qr([TimeoutError()], refreshed=types.auth.LoginTokenMigrateTo(dc_id=4, token=b"t"))
    client = AsyncMock(return_value=success)
    client.qr_login.return_value = qr

    assert await sign_in_with_qr(client) is True

    client._switch_dc.assert_awaited_once_with(4)
    client._on_login.assert_awaited_once_with(success.authorization.user)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sign_in_with_qr_asks_2fa_password_when_refresh_needs_it(monkeypatch):
    qr = make_qr([TimeoutError()], refreshed=SessionPasswordNeededError(request=None))
    client = make_unauthorized_client(qr_login=AsyncMock(return_value=qr))
    monkeypatch.setattr("src.setup_wizard.getpass.getpass", lambda _: "right")

    assert await sign_in_with_qr(client) is True

    client.sign_in.assert_awaited_once_with(password="right")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sign_in_user_offers_choice_again_after_qr_gives_up(monkeypatch):
    qr = make_qr([TimeoutError()])
    client = make_unauthorized_client(qr_login=AsyncMock(return_value=qr))
    monkeypatch.setattr("src.setup_wizard.QR_LOGIN_SECONDS", 0)
    answers = iter(["1", "2"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))

    await sign_in_user(client)

    qr.recreate.assert_awaited_once()
    client.start.assert_awaited_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sign_in_with_code_keeps_asking_2fa_password_after_start_gives_up(monkeypatch):
    client = make_unauthorized_client(
        start=AsyncMock(side_effect=PasswordHashInvalidError(request=None))
    )
    monkeypatch.setattr("src.setup_wizard.getpass.getpass", lambda _: "right")

    assert await sign_in_with_code(client) is True

    client.start.assert_awaited_once()
    client.sign_in.assert_awaited_once_with(password="right")


@pytest.mark.unit
def test_telethon_still_has_the_private_qr_login_parts():
    """finish_accepted_token relies on these; mocks in the QR tests would hide a rename."""
    assert hasattr(TelegramClient, "_switch_dc")
    assert hasattr(TelegramClient, "_on_login")
    assert hasattr(QRLogin(SimpleNamespace(api_id=1, api_hash="h"), []), "_resp")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sign_in_with_code_empty_code_returns_to_choice(monkeypatch):
    async def start(**kwargs):
        kwargs["code_callback"]()

    monkeypatch.setattr("builtins.input", lambda _: "")

    assert await sign_in_with_code(SimpleNamespace(start=start)) is False


@pytest.mark.unit
def test_print_qr_sets_explicit_colors_on_a_terminal(monkeypatch):
    class Terminal(io.StringIO):
        def isatty(self):
            return True

    out = Terminal()
    monkeypatch.setattr("sys.stdout", out)

    print_qr("tg://login?token=abc")

    assert "\x1b[48;5;232m" in out.getvalue()


@pytest.mark.unit
def test_qr_wait_seconds_is_bounded_against_clock_skew():
    now = datetime.now(UTC)
    assert qr_wait_seconds(now - timedelta(hours=1)) == 5
    assert qr_wait_seconds(now + timedelta(hours=1)) == 30
    assert 20 < qr_wait_seconds(now + timedelta(seconds=30)) <= 30


@pytest.mark.unit
def test_channel_entries_suffixes_duplicate_names():
    entries = channel_entries([(-1001, "News"), (-1002, "News"), (-1003, "Tech")])
    assert [e["name"] for e in entries] == ["News (-1001)", "News (-1002)", "Tech"]


@pytest.mark.unit
def test_generated_files_load(tmp_path, monkeypatch):
    env = {
        "TELEGRAM_API_ID": "12345",
        "TELEGRAM_API_HASH": "abc",
        "TELEGRAM_BOT_TOKEN": "1:tok",
        "ANTHROPIC_API_KEY": "sk-ant",
    }
    settings = {
        "ai_provider": "anthropic",
        "ai_model": "claude-x",
        "output_language": "English",
        "schedule_time": "07:30",
        "timezone": "Europe/Berlin",
        "target_user_id": 42,
    }
    channels = channel_entries([(-1001234567890, "Канал"), (-1009, "Group")])

    write_files(tmp_path, render_files(env, channels, settings))

    assert (tmp_path / ".env").stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "docker-compose.yml").read_text().startswith("services:")
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    for key, value in dotenv_values(tmp_path / ".env").items():
        monkeypatch.setenv(key, value)

    config = load_config(str(tmp_path / "config.yaml"))

    assert config.settings.target_user_id == 42
    assert [c.id for c in config.channels] == [-1001234567890, -1009]
    assert config.channels[0].name == "Канал"
    assert config.settings.ai_provider == "anthropic"
    assert config.settings.timezone == "Europe/Berlin"
    assert config.anthropic_api_key == "sk-ant"


@pytest.mark.unit
def test_write_files_keeps_existing_on_no(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text("old")
    monkeypatch.setattr("builtins.input", lambda _: "n")

    write_files(tmp_path, {"config.yaml": "new", ".env": "A=1\n"})

    assert (tmp_path / "config.yaml").read_text() == "old"
    assert (tmp_path / ".env").read_text() == "A=1\n"


@pytest.mark.unit
def test_write_files_overwrites_on_yes(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text("old")
    monkeypatch.setattr("builtins.input", lambda _: "y")

    write_files(tmp_path, {"config.yaml": "new"})

    assert (tmp_path / "config.yaml").read_text() == "new"
