"""Tests for sender module."""

import datetime as dt
import warnings
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram.error import BadRequest, Forbidden, RetryAfter, TelegramError, TimedOut
from telegram.warnings import PTBDeprecationWarning

from src.sender import FLOOD_WAIT_BUDGET, DigestSender, _retry_after_seconds


@pytest.mark.unit
def test_sender_initialization(sample_config, mock_logger):
    """Test sender initialization."""
    sender = DigestSender(sample_config, mock_logger)

    assert sender.config == sample_config
    assert sender.logger == mock_logger
    assert sender.target_user_id == 123456789


@pytest.mark.unit
@pytest.mark.asyncio
async def test_send_digest_success(sample_config, mock_logger):
    """Test successful digest sending."""
    with patch("src.sender.Bot") as mock_bot_class:
        mock_bot = MagicMock()
        mock_bot.send_message = AsyncMock()
        mock_bot_class.return_value = mock_bot

        sender = DigestSender(sample_config, mock_logger)
        result = await sender.send_digest("Test digest", user_id=123456789)

    assert result is True
    assert mock_bot.send_message.called


@pytest.mark.unit
@pytest.mark.asyncio
async def test_send_digest_unauthorized(sample_config, mock_logger):
    """Test sending to unauthorized user."""
    sender = DigestSender(sample_config, mock_logger)

    result = await sender.send_digest("Test digest", user_id=999999999)

    assert result is False


@pytest.mark.unit
@pytest.mark.asyncio
async def test_send_digest_error(sample_config, mock_logger):
    """Test error handling in digest sending."""
    from telegram.error import TelegramError

    with patch("src.sender.Bot") as mock_bot_class:
        mock_bot = MagicMock()
        mock_bot.send_message = AsyncMock(side_effect=TelegramError("API Error"))
        mock_bot_class.return_value = mock_bot

        sender = DigestSender(sample_config, mock_logger)
        result = await sender.send_digest("Test digest", user_id=123456789)

    assert result is False


@pytest.mark.unit
@pytest.mark.asyncio
async def test_send_long_digest(sample_config, mock_logger):
    """Test sending long digest that needs splitting."""
    # Create a long digest
    long_digest = "A" * 5000

    with patch("src.sender.Bot") as mock_bot_class:
        mock_bot = MagicMock()
        send_message_mock = AsyncMock()
        mock_bot.send_message = send_message_mock
        mock_bot_class.return_value = mock_bot

        sender = DigestSender(sample_config, mock_logger)
        result = await sender.send_digest(long_digest, user_id=123456789)

    assert result is True
    # Should be called multiple times for split messages
    assert send_message_mock.call_count > 1


@pytest.mark.unit
@pytest.mark.asyncio
async def test_send_message_success(sample_config, mock_logger):
    """Test sending simple message."""
    with patch("src.sender.Bot") as mock_bot_class:
        mock_bot = MagicMock()
        mock_bot.send_message = AsyncMock()
        mock_bot_class.return_value = mock_bot

        sender = DigestSender(sample_config, mock_logger)
        result = await sender.send_message("Test message", user_id=123456789)

    assert result is True
    assert mock_bot.send_message.called


@pytest.mark.unit
@pytest.mark.asyncio
async def test_send_message_unauthorized(sample_config, mock_logger):
    """Test sending message to unauthorized user."""
    sender = DigestSender(sample_config, mock_logger)

    result = await sender.send_message("Test message", user_id=999999999)

    assert result is False


@pytest.mark.unit
@pytest.mark.asyncio
async def test_send_digest_markdown_fallback(sample_config, mock_logger):
    """Test markdown parsing error fallback to plain text."""
    from telegram.error import TelegramError

    with patch("src.sender.Bot") as mock_bot_class:
        mock_bot = MagicMock()

        # First call fails with markdown parsing error
        # Second call succeeds with plain text
        send_message_mock = AsyncMock(
            side_effect=[
                TelegramError("Can't parse entities: can't find end of the entity"),
                None,  # Second call succeeds
            ]
        )
        mock_bot.send_message = send_message_mock
        mock_bot_class.return_value = mock_bot

        sender = DigestSender(sample_config, mock_logger)
        result = await sender.send_digest("Test *invalid markdown", user_id=123456789)

    assert result is True
    # Should be called twice: first with Markdown (fails), then with plain text (succeeds)
    assert send_message_mock.call_count == 2

    # Verify the second call used plain text (parse_mode=None)
    second_call_kwargs = send_message_mock.call_args_list[1][1]
    assert second_call_kwargs.get("parse_mode") is None


@pytest.mark.unit
@pytest.mark.asyncio
async def test_channel_message_sent_as_html(sample_config, mock_logger):
    """Channel messages go out as escaped HTML, so '_' and '[...]' no longer break formatting."""
    from telegram.constants import ParseMode

    with patch("src.sender.Bot") as mock_bot_class:
        mock_bot = MagicMock()
        mock_bot.send_message = AsyncMock(return_value=MagicMock(message_id=42))
        mock_bot_class.return_value = mock_bot

        sender = DigestSender(sample_config, mock_logger)
        message_id = await sender._send_message_with_tracking(
            123456789, "## Acme [beta]\n- link https://example.com/p?ref_src=feed", "Acme [beta]"
        )

    assert message_id == 42
    kwargs = mock_bot.send_message.call_args.kwargs
    assert kwargs["parse_mode"] == ParseMode.HTML
    assert kwargs["text"] == "<b>Acme [beta]</b>\n- link https://example.com/p?ref_src=feed"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cleanup_old_digests_success(sample_config, mock_logger, tmp_path, monkeypatch):
    """Test cleaning up old digest messages."""
    from src.utils import save_digest_message_ids

    # Setup storage
    storage_file = tmp_path / "digest_messages.json"
    monkeypatch.setattr("src.utils.MESSAGE_STORAGE_FILE", str(storage_file))

    # Save some message IDs
    user_id = 123456789
    message_ids = [101, 102, 103]
    save_digest_message_ids(message_ids, user_id)

    with patch("src.sender.Bot") as mock_bot_class:
        mock_bot = MagicMock()
        mock_bot.delete_message = AsyncMock()
        mock_bot_class.return_value = mock_bot

        sender = DigestSender(sample_config, mock_logger)
        result = await sender.cleanup_old_digests(user_id)

    assert result is True
    assert mock_bot.delete_message.call_count == 3


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cleanup_old_digests_no_messages(sample_config, mock_logger, tmp_path, monkeypatch):
    """Test cleanup when no messages exist."""
    storage_file = tmp_path / "nonexistent.json"
    monkeypatch.setattr("src.utils.MESSAGE_STORAGE_FILE", str(storage_file))

    with patch("src.sender.Bot") as mock_bot_class:
        mock_bot = MagicMock()
        mock_bot_class.return_value = mock_bot

        sender = DigestSender(sample_config, mock_logger)
        result = await sender.cleanup_old_digests(123456789)

    assert result is True


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cleanup_old_digests_unauthorized(sample_config, mock_logger):
    """Test cleanup with unauthorized user."""
    sender = DigestSender(sample_config, mock_logger)
    result = await sender.cleanup_old_digests(999999999)

    assert result is False


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error, expected_ids, expected_result",
    [
        (TimedOut(), [102], False),
        (TelegramError("Timed out"), [102], False),
        (BadRequest("Message can't be deleted for everyone"), [], True),
        (Forbidden("Forbidden: bot was blocked by the user"), [], True),
    ],
)
async def test_cleanup_old_digests_keeps_only_retryable_ids(
    sample_config, mock_logger, tmp_path, monkeypatch, error, expected_ids, expected_result
):
    from src.utils import get_digest_message_ids, save_digest_message_ids

    monkeypatch.setattr("src.utils.MESSAGE_STORAGE_FILE", str(tmp_path / "digest_messages.json"))
    user_id = 123456789
    save_digest_message_ids([101, 102, 103], user_id)

    with patch("src.sender.Bot") as mock_bot_class:
        mock_bot = MagicMock()
        mock_bot.delete_message = AsyncMock(side_effect=[None, error, None])
        mock_bot_class.return_value = mock_bot

        sender = DigestSender(sample_config, mock_logger)
        result = await sender.cleanup_old_digests(user_id)

    assert result is expected_result
    assert mock_bot.delete_message.call_count == 3
    assert get_digest_message_ids(user_id) == expected_ids


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cleanup_old_digests_not_found_counts_as_deleted(
    sample_config, mock_logger, tmp_path, monkeypatch
):
    from src.utils import get_digest_message_ids, save_digest_message_ids

    monkeypatch.setattr("src.utils.MESSAGE_STORAGE_FILE", str(tmp_path / "digest_messages.json"))
    user_id = 123456789
    save_digest_message_ids([101, 102], user_id)

    with patch("src.sender.Bot") as mock_bot_class:
        mock_bot = MagicMock()
        mock_bot.delete_message = AsyncMock(
            side_effect=[None, BadRequest("Message to delete not found")]
        )
        mock_bot_class.return_value = mock_bot

        sender = DigestSender(sample_config, mock_logger)
        result = await sender.cleanup_old_digests(user_id)

    assert result is True
    assert get_digest_message_ids(user_id) == []


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "auto_cleanup, expected_ids", [(True, [102, 201, 202]), (False, [201, 202])]
)
async def test_send_with_tracking_keeps_pending_retry_ids(
    sample_config, mock_logger, tmp_path, monkeypatch, auto_cleanup, expected_ids
):
    from src.utils import get_digest_message_ids, save_digest_message_ids

    monkeypatch.setattr("src.utils.MESSAGE_STORAGE_FILE", str(tmp_path / "digest_messages.json"))
    sample_config.settings.auto_cleanup_old_digests = auto_cleanup
    user_id = 123456789
    save_digest_message_ids([102], user_id)

    with patch("src.sender.Bot") as mock_bot_class:
        mock_bot = MagicMock()
        mock_bot.send_message = AsyncMock(
            side_effect=[MagicMock(message_id=201), MagicMock(message_id=202)]
        )
        mock_bot_class.return_value = mock_bot

        sender = DigestSender(sample_config, mock_logger)
        await sender.send_channel_messages_with_tracking(
            [("Channel 1", "Message 1")], summary_message="Summary", user_id=user_id
        )

    assert get_digest_message_ids(user_id) == expected_ids


@pytest.mark.unit
@pytest.mark.asyncio
async def test_send_channel_messages_success(sample_config, mock_logger):
    """Test sending channel messages."""
    channel_messages = [
        ("Channel 1", "Message 1"),
        ("Channel 2", "Message 2"),
    ]

    with patch("src.sender.Bot") as mock_bot_class:
        mock_bot = MagicMock()
        mock_bot.send_message = AsyncMock()
        mock_bot_class.return_value = mock_bot

        sender = DigestSender(sample_config, mock_logger)
        result = await sender.send_channel_messages(channel_messages, user_id=123456789)

    assert result is True
    assert mock_bot.send_message.call_count == 2


@pytest.mark.unit
@pytest.mark.asyncio
async def test_send_channel_messages_with_failure(sample_config, mock_logger):
    """Test sending channel messages with one failure."""
    from telegram.error import TelegramError

    channel_messages = [
        ("Channel 1", "Message 1"),
        ("Channel 2", "Message 2"),
    ]

    with patch("src.sender.Bot") as mock_bot_class:
        mock_bot = MagicMock()
        # First call fails, second succeeds
        mock_bot.send_message = AsyncMock(side_effect=[TelegramError("API Error"), MagicMock()])
        mock_bot_class.return_value = mock_bot

        sender = DigestSender(sample_config, mock_logger)
        result = await sender.send_channel_messages(channel_messages, user_id=123456789)

    assert result is False  # Not all succeeded
    assert mock_bot.send_message.call_count == 2


@pytest.mark.unit
@pytest.mark.asyncio
async def test_send_channel_messages_with_tracking(
    sample_config, mock_logger, tmp_path, monkeypatch
):
    """Test sending channel messages with message tracking."""
    storage_file = tmp_path / "digest_messages.json"
    monkeypatch.setattr("src.utils.MESSAGE_STORAGE_FILE", str(storage_file))

    channel_messages = [
        ("Channel 1", "Message 1"),
        ("Channel 2", "Message 2"),
    ]
    summary_message = "Summary of digest"

    with patch("src.sender.Bot") as mock_bot_class:
        mock_bot = MagicMock()

        # Summary placeholder sent first (id=101), then channels (102, 103)
        mock_message1 = MagicMock()
        mock_message1.message_id = 101
        mock_message2 = MagicMock()
        mock_message2.message_id = 102
        mock_message3 = MagicMock()
        mock_message3.message_id = 103

        mock_bot.send_message = AsyncMock(side_effect=[mock_message1, mock_message2, mock_message3])
        mock_bot_class.return_value = mock_bot

        sender = DigestSender(sample_config, mock_logger)
        result = await sender.send_channel_messages_with_tracking(
            channel_messages, summary_message=summary_message, user_id=123456789
        )

    assert result is True
    # 3 send_message calls: 1 for summary placeholder + 2 for channels
    assert mock_bot.send_message.call_count == 3

    # Verify message IDs were saved
    from src.utils import get_digest_message_ids

    saved_ids = get_digest_message_ids(123456789)
    assert len(saved_ids) == 3
    assert 101 in saved_ids
    assert 102 in saved_ids
    assert 103 in saved_ids


@pytest.mark.unit
@pytest.mark.asyncio
async def test_send_channel_messages_with_tracking_no_summary(
    sample_config, mock_logger, tmp_path, monkeypatch
):
    """Test sending channel messages without summary message."""
    storage_file = tmp_path / "digest_messages.json"
    monkeypatch.setattr("src.utils.MESSAGE_STORAGE_FILE", str(storage_file))

    channel_messages = [("Channel 1", "Message 1")]

    with patch("src.sender.Bot") as mock_bot_class:
        mock_bot = MagicMock()
        mock_message = MagicMock()
        mock_message.message_id = 101
        mock_bot.send_message = AsyncMock(return_value=mock_message)
        mock_bot_class.return_value = mock_bot

        sender = DigestSender(sample_config, mock_logger)
        result = await sender.send_channel_messages_with_tracking(
            channel_messages, summary_message=None, user_id=123456789
        )

    assert result is True
    # Should only send channel message, no summary
    assert mock_bot.send_message.call_count == 1


@pytest.mark.unit
@pytest.mark.asyncio
async def test_orphaned_summary_deleted_when_all_channels_fail(
    sample_config, mock_logger, tmp_path, monkeypatch
):
    """Test that orphaned summary placeholder is deleted when all channel sends fail."""
    from telegram.error import TelegramError

    storage_file = tmp_path / "digest_messages.json"
    monkeypatch.setattr("src.utils.MESSAGE_STORAGE_FILE", str(storage_file))

    channel_messages = [("Channel 1", "Message 1")]

    with patch("src.sender.Bot") as mock_bot_class:
        mock_bot = MagicMock()
        mock_summary = MagicMock()
        mock_summary.message_id = 100
        # Summary placeholder succeeds; channel fails
        mock_bot.send_message = AsyncMock(side_effect=[mock_summary, TelegramError("API Error")])
        mock_bot.delete_message = AsyncMock()
        mock_bot_class.return_value = mock_bot

        sender = DigestSender(sample_config, mock_logger)
        await sender.send_channel_messages_with_tracking(
            channel_messages, summary_message="Summary", user_id=123456789
        )

    # Orphaned summary placeholder must be deleted
    mock_bot.delete_message.assert_called_once_with(chat_id=123456789, message_id=100)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_send_channel_messages_long_message(sample_config, mock_logger):
    """Test sending channel message that exceeds length limit."""
    # Create a message longer than 4096 characters
    long_message = "A" * 5000
    channel_messages = [("Channel 1", long_message)]

    with patch("src.sender.Bot") as mock_bot_class:
        mock_bot = MagicMock()
        mock_bot.send_message = AsyncMock()
        mock_bot_class.return_value = mock_bot

        sender = DigestSender(sample_config, mock_logger)
        result = await sender.send_channel_messages(channel_messages, user_id=123456789)

    assert result is True
    # Should be called multiple times to send split parts
    assert mock_bot.send_message.call_count > 1


@pytest.mark.unit
@pytest.mark.asyncio
async def test_summary_sent_before_channel_messages(
    sample_config, mock_logger, tmp_path, monkeypatch
):
    """Test that the summary message is sent FIRST, before any channel messages."""
    storage_file = tmp_path / "digest_messages.json"
    monkeypatch.setattr("src.utils.MESSAGE_STORAGE_FILE", str(storage_file))

    channel_messages = [("Channel 1", "Message 1"), ("Channel 2", "Message 2")]
    summary_message = "Summary text"

    with patch("src.sender.Bot") as mock_bot_class:
        mock_bot = MagicMock()
        mock_summary = MagicMock()
        mock_summary.message_id = 100
        mock_ch1 = MagicMock()
        mock_ch1.message_id = 101
        mock_ch2 = MagicMock()
        mock_ch2.message_id = 102

        mock_bot.send_message = AsyncMock(side_effect=[mock_summary, mock_ch1, mock_ch2])
        mock_bot_class.return_value = mock_bot

        sender = DigestSender(sample_config, mock_logger)
        await sender.send_channel_messages_with_tracking(
            channel_messages, summary_message=summary_message, user_id=123456789
        )

    # First send_message call must be the summary placeholder (no reply_markup)
    first_call_kwargs = mock_bot.send_message.call_args_list[0][1]
    assert first_call_kwargs.get("text") == summary_message
    assert first_call_kwargs.get("reply_markup") is None

    # Second and third calls must be the channel messages
    second_call_kwargs = mock_bot.send_message.call_args_list[1][1]
    assert second_call_kwargs.get("text") == "Message 1"

    third_call_kwargs = mock_bot.send_message.call_args_list[2][1]
    assert third_call_kwargs.get("text") == "Message 2"


def _flood_sleeps(mock_sleep):
    return [c.args[0] for c in mock_sleep.call_args_list if c.args[0] != 0.5]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_send_with_tracking_retries_once_after_retry_after(
    sample_config, mock_logger, tmp_path, monkeypatch
):
    monkeypatch.setattr("src.utils.MESSAGE_STORAGE_FILE", str(tmp_path / "digest_messages.json"))

    with (
        patch("src.sender.Bot") as mock_bot_class,
        patch("src.sender.asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
    ):
        mock_bot = MagicMock()
        mock_bot.send_message = AsyncMock(
            side_effect=[RetryAfter(5), MagicMock(message_id=201), MagicMock(message_id=202)]
        )
        mock_bot_class.return_value = mock_bot

        sender = DigestSender(sample_config, mock_logger)
        result = await sender.send_channel_messages_with_tracking(
            [("Channel 1", "Message 1"), ("Channel 2", "Message 2")], user_id=123456789
        )

    assert result is True
    assert _flood_sleeps(mock_sleep) == [6]
    assert mock_bot.send_message.call_count == 3


@pytest.mark.unit
@pytest.mark.asyncio
async def test_send_with_tracking_does_not_sleep_past_cap(
    sample_config, mock_logger, tmp_path, monkeypatch
):
    monkeypatch.setattr("src.utils.MESSAGE_STORAGE_FILE", str(tmp_path / "digest_messages.json"))

    with (
        patch("src.sender.Bot") as mock_bot_class,
        patch("src.sender.asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
    ):
        mock_bot = MagicMock()
        mock_bot.send_message = AsyncMock(side_effect=[RetryAfter(3600), MagicMock(message_id=202)])
        mock_bot_class.return_value = mock_bot

        sender = DigestSender(sample_config, mock_logger)
        loop_result = await sender._send_channel_messages_loop(
            123456789, [("Channel 1", "Message 1"), ("Channel 2", "Message 2")]
        )

    assert _flood_sleeps(mock_sleep) == []
    assert loop_result == ([202], 1, ["Channel 1"])


@pytest.mark.unit
@pytest.mark.asyncio
async def test_send_with_tracking_flood_sleep_stays_within_budget(
    sample_config, mock_logger, tmp_path, monkeypatch
):
    monkeypatch.setattr("src.utils.MESSAGE_STORAGE_FILE", str(tmp_path / "digest_messages.json"))
    channels = [(f"Channel {i}", f"Message {i}") for i in range(8)]

    with (
        patch("src.sender.Bot") as mock_bot_class,
        patch("src.sender.asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
    ):
        mock_bot = MagicMock()
        mock_bot.send_message = AsyncMock(side_effect=RetryAfter(59))
        mock_bot_class.return_value = mock_bot

        sender = DigestSender(sample_config, mock_logger)
        result = await sender.send_channel_messages_with_tracking(channels, user_id=123456789)

    assert result is False
    assert sum(_flood_sleeps(mock_sleep)) <= FLOOD_WAIT_BUDGET
    assert _flood_sleeps(mock_sleep) == [60, 60]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cleanup_retries_once_after_retry_after(
    sample_config, mock_logger, tmp_path, monkeypatch
):
    from src.utils import get_digest_message_ids, save_digest_message_ids

    monkeypatch.setattr("src.utils.MESSAGE_STORAGE_FILE", str(tmp_path / "digest_messages.json"))
    user_id = 123456789
    save_digest_message_ids([101, 102], user_id)

    with (
        patch("src.sender.Bot") as mock_bot_class,
        patch("src.sender.asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
    ):
        mock_bot = MagicMock()
        mock_bot.delete_message = AsyncMock(side_effect=[RetryAfter(5), None, None])
        mock_bot_class.return_value = mock_bot

        sender = DigestSender(sample_config, mock_logger)
        result = await sender.cleanup_old_digests(user_id)

    assert result is True
    mock_sleep.assert_awaited_once_with(6)
    assert mock_bot.delete_message.call_count == 3
    assert get_digest_message_ids(user_id) == []


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "side_effect, expected_calls, expected_sleeps",
    [
        ([RetryAfter(3600)], 1, []),
        ([RetryAfter(5), RetryAfter(5)], 2, [6]),
    ],
)
async def test_cleanup_stops_when_flood_control_persists(
    sample_config, mock_logger, tmp_path, monkeypatch, side_effect, expected_calls, expected_sleeps
):
    from src.utils import get_digest_message_ids, save_digest_message_ids

    monkeypatch.setattr("src.utils.MESSAGE_STORAGE_FILE", str(tmp_path / "digest_messages.json"))
    user_id = 123456789
    save_digest_message_ids([101, 102, 103], user_id)

    with (
        patch("src.sender.Bot") as mock_bot_class,
        patch("src.sender.asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
    ):
        mock_bot = MagicMock()
        mock_bot.delete_message = AsyncMock(side_effect=side_effect)
        mock_bot_class.return_value = mock_bot

        sender = DigestSender(sample_config, mock_logger)
        result = await sender.cleanup_old_digests(user_id)

    assert result is False
    assert mock_bot.delete_message.call_count == expected_calls
    assert [c.args[0] for c in mock_sleep.call_args_list] == expected_sleeps
    assert get_digest_message_ids(user_id) == [101, 102, 103]


@pytest.mark.unit
@pytest.mark.parametrize("ptb_timedelta", ["", "1"])
def test_retry_after_seconds_reads_int_and_timedelta(monkeypatch, ptb_timedelta):
    monkeypatch.setenv("PTB_TIMEDELTA", ptb_timedelta)
    # RetryAfter.__init__ itself warns in PTB 22.x, only our read must stay silent
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        error = RetryAfter(dt.timedelta(seconds=7))

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        seconds = _retry_after_seconds(error)

    assert seconds == 7.0
    assert not [w for w in caught if issubclass(w.category, PTBDeprecationWarning)]
