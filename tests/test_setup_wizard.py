"""Tests for setup_wizard module."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from dotenv import dotenv_values
from telethon.errors import PasswordHashInvalidError, SessionPasswordNeededError

from src.config_loader import load_config
from src.setup_wizard import (
    channel_entries,
    login,
    parse_phone,
    parse_selection,
    parse_time,
    parse_timezone,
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
async def test_sign_in_user_restarts_after_expired_code():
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


def make_qr(wait_effects):
    return SimpleNamespace(
        url="tg://login?token=abc", wait=AsyncMock(side_effect=wait_effects), recreate=AsyncMock()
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
