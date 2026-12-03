"""Tests for core module."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.collector import Message
from src.config_loader import ChannelConfig, FilterSpec, StorageConfig
from src.core import (
    _apply_filters,
    _collect_messages,
    _log_unlinked_points,
    _resolve_channel,
    build_digest,
    collect_channel_messages,
    generate_and_send_digest,
    read_last_digest,
    search_messages,
    validate_hours,
)
from src.grouper import GroupedPoint


@pytest.fixture(autouse=True)
def _isolate_digest_cache(tmp_path, monkeypatch):
    """Keep the digest cache out of the repo while tests run."""
    monkeypatch.setattr("src.core._DIGEST_CACHE_PATH", tmp_path / "last_digest.json")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_build_digest_success(sample_config, mock_logger, sample_messages):
    """build_digest returns the header and channel messages joined into one document."""
    sample_config.settings.digest_mode = "channel"

    with (
        patch("src.core.MessageCollector") as mock_collector_class,
        patch("src.core.Summarizer") as mock_summarizer_class,
        patch("src.core.DigestFormatter") as mock_formatter_class,
    ):

        # Set up mocks
        mock_collector = MagicMock()
        mock_collector.connect = AsyncMock()
        mock_collector.fetch_messages = AsyncMock(return_value={"Test Channel": sample_messages})
        mock_collector.disconnect = AsyncMock()
        mock_collector_class.return_value = mock_collector

        mock_summarizer = MagicMock()
        mock_summarizer.summarize_all = AsyncMock(
            return_value={
                "channel_summaries": {"Test Channel": "Summary"},
                "overview": "Overview",
            }
        )
        mock_summarizer_class.return_value = mock_summarizer

        mock_formatter = MagicMock()
        mock_formatter.format_channel_message = MagicMock(return_value="Channel msg")
        mock_formatter.format_summary_message = MagicMock(return_value="Header")
        mock_formatter_class.return_value = mock_formatter

        # Run function
        digest = await build_digest(sample_config, mock_logger, hours=24)

        # Assertions
        assert digest == "Header\n\nChannel msg"
        mock_collector.connect.assert_called_once()
        mock_collector.fetch_messages.assert_called_once_with(hours=24)
        mock_collector.disconnect.assert_called_once()
        mock_summarizer.summarize_all.assert_called_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_build_digest_caches_result(sample_config, mock_logger, sample_messages):
    """A successful build is cached so get_last_digest can serve it later."""
    sample_config.settings.digest_mode = "channel"

    with (
        patch("src.core.MessageCollector") as mock_collector_class,
        patch("src.core.Summarizer") as mock_summarizer_class,
        patch("src.core.DigestFormatter") as mock_formatter_class,
    ):
        mock_collector_class.return_value = _make_collector_mock(sample_messages)

        mock_summarizer = MagicMock()
        mock_summarizer.summarize_all = AsyncMock(
            return_value={"channel_summaries": {"Test Channel": "Summary"}, "overview": ""}
        )
        mock_summarizer_class.return_value = mock_summarizer

        mock_formatter = MagicMock()
        mock_formatter.format_channel_message = MagicMock(return_value="Channel msg")
        mock_formatter.format_summary_message = MagicMock(return_value="Header")
        mock_formatter_class.return_value = mock_formatter

        assert read_last_digest() is None
        await build_digest(sample_config, mock_logger, hours=12)

    cached = read_last_digest()
    assert cached is not None
    assert cached["text"] == "Header\n\nChannel msg"
    assert cached["hours"] == 12
    assert cached["generated_at"]


@pytest.mark.unit
def test_read_last_digest_ignores_corrupt_cache(tmp_path, monkeypatch):
    """A truncated or non-JSON cache file reads as absent, not as an exception."""
    cache = tmp_path / "corrupt.json"
    cache.write_text('{"text": "half-writ', encoding="utf-8")
    monkeypatch.setattr("src.core._DIGEST_CACHE_PATH", cache)

    assert read_last_digest() is None


@pytest.mark.unit
@pytest.mark.parametrize("hours", [0, -1, 169, 1000, True, 2.5, "24"])
def test_validate_hours_rejects_bad_input(hours):
    """Lookback window outside 1..168 (or not an int) is rejected."""
    with pytest.raises(ValueError):
        validate_hours(hours)


@pytest.mark.unit
@pytest.mark.parametrize("hours", [1, 24, 168])
def test_validate_hours_accepts_valid_input(hours):
    """Sane lookback windows pass validation."""
    validate_hours(hours)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_build_digest_collector_error(sample_config, mock_logger):
    """Test error handling in message collection."""
    with patch("src.core.MessageCollector") as mock_collector_class:
        mock_collector = MagicMock()
        mock_collector.connect = AsyncMock()
        mock_collector.fetch_messages = AsyncMock(side_effect=Exception("Collection failed"))
        mock_collector.disconnect = AsyncMock()
        mock_collector_class.return_value = mock_collector

        with pytest.raises(Exception, match="Collection failed"):
            await build_digest(sample_config, mock_logger, hours=24)

        # Should still disconnect
        mock_collector.disconnect.assert_called_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_generate_and_send_digest_success(sample_config, mock_logger, sample_messages):
    """Test successful digest generation and sending."""
    sample_config.settings.digest_mode = "channel"

    with (
        patch("src.core.MessageCollector") as mock_collector_class,
        patch("src.core.Summarizer") as mock_summarizer_class,
        patch("src.core.DigestFormatter") as mock_formatter_class,
        patch("src.core.DigestSender") as mock_sender_class,
    ):

        # Set up mocks
        mock_collector_class.return_value = _make_collector_mock(sample_messages)

        mock_summarizer = MagicMock()
        mock_summarizer.summarize_all = AsyncMock(
            return_value={
                "channel_summaries": {"Test Channel": "Summary"},
                "overview": "Overview",
            }
        )
        mock_summarizer_class.return_value = mock_summarizer

        mock_formatter = MagicMock()
        mock_formatter.format_channel_message = MagicMock(return_value="Channel msg")
        mock_formatter.format_summary_message = MagicMock(return_value="Header")
        mock_formatter_class.return_value = mock_formatter

        mock_sender = MagicMock()
        mock_sender.cleanup_old_digests = AsyncMock()
        mock_sender.send_channel_messages_with_tracking = AsyncMock(return_value=True)
        mock_sender_class.return_value = mock_sender

        # Run function
        result = await generate_and_send_digest(
            sample_config, mock_logger, hours=24, user_id=123456789
        )

        # Assertions
        assert result is True
        mock_sender.send_channel_messages_with_tracking.assert_called_once_with(
            [("Test Channel", "Channel msg")], "Header", 123456789
        )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_generate_and_send_digest_send_failure(sample_config, mock_logger, sample_messages):
    """Test handling of send failure."""
    sample_config.settings.digest_mode = "channel"

    with (
        patch("src.core.MessageCollector") as mock_collector_class,
        patch("src.core.Summarizer") as mock_summarizer_class,
        patch("src.core.DigestFormatter") as mock_formatter_class,
        patch("src.core.DigestSender") as mock_sender_class,
    ):

        # Set up mocks (same as success case)
        mock_collector_class.return_value = _make_collector_mock(sample_messages)

        mock_summarizer = MagicMock()
        mock_summarizer.summarize_all = AsyncMock(
            return_value={
                "channel_summaries": {"Test Channel": "Summary"},
                "overview": "Overview",
            }
        )
        mock_summarizer_class.return_value = mock_summarizer

        mock_formatter = MagicMock()
        mock_formatter.format_channel_message = MagicMock(return_value="Channel msg")
        mock_formatter.format_summary_message = MagicMock(return_value="Header")
        mock_formatter_class.return_value = mock_formatter

        # Send fails
        mock_sender = MagicMock()
        mock_sender.cleanup_old_digests = AsyncMock()
        mock_sender.send_channel_messages_with_tracking = AsyncMock(return_value=False)
        mock_sender_class.return_value = mock_sender

        # Run function
        result = await generate_and_send_digest(sample_config, mock_logger, hours=24)

        # Should return False
        assert result is False


@pytest.mark.unit
@pytest.mark.asyncio
async def test_generate_and_send_digest_rejects_bad_hours(sample_config, mock_logger):
    """Invalid lookback windows raise instead of silently returning False."""
    with pytest.raises(ValueError):
        await generate_and_send_digest(sample_config, mock_logger, hours=0)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_generate_and_send_digest_grouped_success(
    sample_config, mock_logger, sample_messages
):
    """Test digest-grouped flow calls grouper and formatter correctly."""
    sample_config.settings.digest_mode = "digest"

    with (
        patch("src.core.MessageCollector") as mock_collector_class,
        patch("src.core.Summarizer") as mock_summarizer_class,
        patch("src.core.DigestGrouper") as mock_grouper_class,
        patch("src.core.DigestFormatter") as mock_formatter_class,
        patch("src.core.DigestSender") as mock_sender_class,
    ):
        # Collector
        mock_collector = MagicMock()
        mock_collector.connect = AsyncMock()
        mock_collector.fetch_messages = AsyncMock(return_value={"Test Channel": sample_messages})
        mock_collector.disconnect = AsyncMock()
        mock_collector_class.return_value = mock_collector

        # Summarizer
        mock_summarizer = MagicMock()
        mock_summarizer.summarize_all = AsyncMock(
            return_value={
                "channel_summaries": {"Test Channel": "- Point A\n- Point B"},
                "overview": "Overview",
            }
        )
        mock_summarizer_class.return_value = mock_summarizer

        # Grouper
        mock_grouper = MagicMock()
        grouped_result = {
            "News": [GroupedPoint(point="Point A", source="Test Channel")],
            "Other": [GroupedPoint(point="Point B", source="Test Channel")],
        }
        mock_grouper.group_summaries = AsyncMock(return_value=grouped_result)
        mock_grouper_class.return_value = mock_grouper

        # Formatter
        mock_formatter = MagicMock()
        mock_formatter.format_group_message = MagicMock(side_effect=["News msg", "Other msg"])
        mock_formatter.format_group_summary_message = MagicMock(return_value="Summary header")
        mock_formatter_class.return_value = mock_formatter

        # Sender
        mock_sender = MagicMock()
        mock_sender.cleanup_old_digests = AsyncMock()
        mock_sender.send_channel_messages_with_tracking = AsyncMock(return_value=True)
        mock_sender_class.return_value = mock_sender

        result = await generate_and_send_digest(
            sample_config, mock_logger, hours=24, user_id=123456789
        )

        assert result is True
        mock_grouper.group_summaries.assert_called_once()
        assert mock_formatter.format_group_message.call_count == 2
        mock_formatter.format_group_summary_message.assert_called_once()
        mock_sender.send_channel_messages_with_tracking.assert_called_once()
        # Verify the channel_messages tuples passed to sender
        call_args = mock_sender.send_channel_messages_with_tracking.call_args
        sent_messages = call_args[0][0]
        assert len(sent_messages) == 2
        assert sent_messages[0] == ("News", "News msg")
        assert sent_messages[1] == ("Other", "Other msg")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_generate_and_send_digest_grouped_skips_empty_groups(
    sample_config, mock_logger, sample_messages
):
    """Test that empty groups produce no message."""
    sample_config.settings.digest_mode = "digest"

    with (
        patch("src.core.MessageCollector") as mock_collector_class,
        patch("src.core.Summarizer") as mock_summarizer_class,
        patch("src.core.DigestGrouper") as mock_grouper_class,
        patch("src.core.DigestFormatter") as mock_formatter_class,
        patch("src.core.DigestSender") as mock_sender_class,
    ):
        mock_collector = MagicMock()
        mock_collector.connect = AsyncMock()
        mock_collector.fetch_messages = AsyncMock(return_value={"Test Channel": sample_messages})
        mock_collector.disconnect = AsyncMock()
        mock_collector_class.return_value = mock_collector

        mock_summarizer = MagicMock()
        mock_summarizer.summarize_all = AsyncMock(
            return_value={
                "channel_summaries": {"Test Channel": "- Point A"},
                "overview": "Overview",
            }
        )
        mock_summarizer_class.return_value = mock_summarizer

        # Grouper returns one group with points, one empty
        mock_grouper = MagicMock()
        grouped_result = {
            "News": [GroupedPoint(point="Point A", source="Test Channel")],
            "Sport": [],  # empty group
        }
        mock_grouper.group_summaries = AsyncMock(return_value=grouped_result)
        mock_grouper_class.return_value = mock_grouper

        mock_formatter = MagicMock()
        mock_formatter.format_group_message = MagicMock(return_value="News msg")
        mock_formatter.format_group_summary_message = MagicMock(return_value="Summary header")
        mock_formatter_class.return_value = mock_formatter

        mock_sender = MagicMock()
        mock_sender.cleanup_old_digests = AsyncMock()
        mock_sender.send_channel_messages_with_tracking = AsyncMock(return_value=True)
        mock_sender_class.return_value = mock_sender

        result = await generate_and_send_digest(
            sample_config, mock_logger, hours=24, user_id=123456789
        )

        assert result is True
        # format_group_message called only for News (Sport was empty, skipped)
        mock_formatter.format_group_message.assert_called_once_with(
            group_name="News",
            points=[GroupedPoint(point="Point A", source="Test Channel")],
            hours=24,
        )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_digest_mode_uses_grouper(sample_config, mock_logger, sample_messages):
    """Mode 'digest' routes through the topic grouper."""
    sample_config.settings.digest_mode = "digest"

    with (
        patch("src.core.MessageCollector") as mock_collector_class,
        patch("src.core.Summarizer") as mock_summarizer_class,
        patch("src.core.DigestGrouper") as mock_grouper_class,
        patch("src.core.DigestFormatter") as mock_formatter_class,
        patch("src.core.DigestSender") as mock_sender_class,
    ):
        mock_collector_class.return_value = _make_collector_mock(sample_messages)

        mock_summarizer = MagicMock()
        mock_summarizer.summarize_all = AsyncMock(
            return_value={
                "channel_summaries": {"Test Channel": "- Point A"},
                "overview": "Overview",
            }
        )
        mock_summarizer_class.return_value = mock_summarizer

        mock_grouper = MagicMock()
        mock_grouper.group_summaries = AsyncMock(
            return_value={"News": [GroupedPoint(point="Point A", source="Test Channel")]}
        )
        mock_grouper_class.return_value = mock_grouper

        mock_formatter = MagicMock()
        mock_formatter.format_group_message = MagicMock(return_value="News msg")
        mock_formatter.format_group_summary_message = MagicMock(return_value="Summary header")
        mock_formatter_class.return_value = mock_formatter

        mock_sender = MagicMock()
        mock_sender.cleanup_old_digests = AsyncMock()
        mock_sender.send_channel_messages_with_tracking = AsyncMock(return_value=True)
        mock_sender_class.return_value = mock_sender

        result = await generate_and_send_digest(sample_config, mock_logger, hours=12, user_id=999)

        assert result is True
        mock_grouper.group_summaries.assert_called_once()
        mock_formatter.format_channel_message.assert_not_called()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_channel_mode_skips_grouper(sample_config, mock_logger, sample_messages):
    """Mode 'channel' formats per channel and never touches the grouper."""
    sample_config.settings.digest_mode = "channel"

    with (
        patch("src.core.MessageCollector") as mock_collector_class,
        patch("src.core.Summarizer") as mock_summarizer_class,
        patch("src.core.DigestFormatter") as mock_formatter_class,
        patch("src.core.DigestSender") as mock_sender_class,
        patch("src.core.DigestGrouper") as mock_grouper_class,
    ):
        mock_collector_class.return_value = _make_collector_mock(sample_messages)

        mock_summarizer = MagicMock()
        mock_summarizer.summarize_all = AsyncMock(
            return_value={
                "channel_summaries": {"Test Channel": "Summary text"},
                "overview": "Overview",
            }
        )
        mock_summarizer_class.return_value = mock_summarizer

        mock_formatter = MagicMock()
        mock_formatter.format_channel_message = MagicMock(return_value="Formatted channel msg")
        mock_formatter.format_summary_message = MagicMock(return_value="Summary")
        mock_formatter_class.return_value = mock_formatter

        mock_sender = MagicMock()
        mock_sender.cleanup_old_digests = AsyncMock()
        mock_sender.send_channel_messages_with_tracking = AsyncMock(return_value=True)
        mock_sender_class.return_value = mock_sender

        result = await generate_and_send_digest(
            sample_config, mock_logger, hours=24, user_id=123456789
        )

        assert result is True
        # Should NOT have used the grouped flow
        mock_grouper_class.assert_not_called()
        # Should have used per-channel formatting
        mock_formatter.format_channel_message.assert_called_once()
        mock_sender.send_channel_messages_with_tracking.assert_called_once()
        mock_logger.info.assert_any_call("%d of %d digest points have no message link%s", 0, 0, "")


@pytest.mark.unit
def test_log_unlinked_points_names_channels(mock_logger):
    summaries = {
        "Fern Valley": "1️⃣ Bridge reopened [→ https://t.me/fernvalley/10]\n• Market moved",
        "Quarry Notes": "• Quarry closed\n• Road works",
        "Tidy Feed": "1️⃣ Fully linked [→ https://t.me/tidyfeed/3]",
    }
    _log_unlinked_points(summaries, mock_logger)

    mock_logger.info.assert_called_once_with(
        "%d of %d digest points have no message link%s",
        3,
        5,
        " (Fern Valley: 1, Quarry Notes: 2)",
    )


def _make_collector_mock(sample_messages):
    mock_collector = MagicMock()
    mock_collector.connect = AsyncMock()
    mock_collector.fetch_messages = AsyncMock(return_value={"Test Channel": sample_messages})
    mock_collector.disconnect = AsyncMock()
    return mock_collector


@pytest.mark.unit
@pytest.mark.asyncio
async def test_collect_messages_storage_disabled(sample_config, mock_logger, sample_messages):
    """storage.enabled=False: create_storage returns None, save_messages never called."""
    sample_config.storage = StorageConfig(enabled=False)
    with (
        patch("src.core.MessageCollector") as mock_collector_class,
        patch("src.core.create_storage", new_callable=AsyncMock) as mock_create,
    ):
        mock_collector_class.return_value = _make_collector_mock(sample_messages)
        mock_create.return_value = None

        result = await _collect_messages(sample_config, mock_logger, 24)

        mock_create.assert_called_once_with(sample_config.storage)
        assert result == {"Test Channel": sample_messages}


@pytest.mark.unit
@pytest.mark.asyncio
async def test_collect_messages_storage_enabled_saves_flat_list(
    sample_config, mock_logger, sample_messages
):
    """storage.enabled=True: save_messages called with all messages flattened."""
    sample_config.storage = StorageConfig(enabled=True, backend="sqlite", path=":memory:")
    mock_backend = MagicMock()
    mock_backend.save_messages = AsyncMock(return_value=len(sample_messages))
    mock_backend.close = AsyncMock()

    with (
        patch("src.core.MessageCollector") as mock_collector_class,
        patch("src.core.create_storage", new_callable=AsyncMock) as mock_create,
    ):
        mock_collector_class.return_value = _make_collector_mock(sample_messages)
        mock_create.return_value = mock_backend

        result = await _collect_messages(sample_config, mock_logger, 24)

        mock_create.assert_called_once_with(sample_config.storage)
        mock_backend.save_messages.assert_called_once_with(sample_messages)
        mock_backend.close.assert_called_once()
        assert result == {"Test Channel": sample_messages}


@pytest.mark.unit
@pytest.mark.asyncio
async def test_collect_messages_storage_error_logged_digest_continues(
    sample_config, mock_logger, sample_messages
):
    """save_messages raises: error logged, _collect_messages still returns messages."""
    sample_config.storage = StorageConfig(enabled=True, backend="sqlite", path=":memory:")
    mock_backend = MagicMock()
    mock_backend.save_messages = AsyncMock(side_effect=RuntimeError("disk full"))
    mock_backend.close = AsyncMock()

    with (
        patch("src.core.MessageCollector") as mock_collector_class,
        patch("src.core.create_storage", new_callable=AsyncMock) as mock_create,
    ):
        mock_collector_class.return_value = _make_collector_mock(sample_messages)
        mock_create.return_value = mock_backend

        result = await _collect_messages(sample_config, mock_logger, 24)

        mock_logger.error.assert_called_once()
        assert "RuntimeError" in mock_logger.error.call_args[0][0]
        assert result == {"Test Channel": sample_messages}


@pytest.mark.unit
@pytest.mark.asyncio
async def test_collect_messages_close_called_even_on_save_error(
    sample_config, mock_logger, sample_messages
):
    """close() called in finally even when save_messages raises."""
    sample_config.storage = StorageConfig(enabled=True, backend="sqlite", path=":memory:")
    mock_backend = MagicMock()
    mock_backend.save_messages = AsyncMock(side_effect=RuntimeError("oops"))
    mock_backend.close = AsyncMock()

    with (
        patch("src.core.MessageCollector") as mock_collector_class,
        patch("src.core.create_storage", new_callable=AsyncMock) as mock_create,
    ):
        mock_collector_class.return_value = _make_collector_mock(sample_messages)
        mock_create.return_value = mock_backend

        await _collect_messages(sample_config, mock_logger, 24)

        mock_backend.close.assert_called_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_collect_messages_storage_init_failure_is_non_fatal(
    sample_config, mock_logger, sample_messages
):
    """create_storage raises: error logged, _collect_messages still returns messages."""
    sample_config.storage = StorageConfig(enabled=True, backend="sqlite", path=":memory:")
    with (
        patch("src.core.MessageCollector") as mock_collector_class,
        patch("src.core.create_storage", new_callable=AsyncMock) as mock_create,
    ):
        mock_collector_class.return_value = _make_collector_mock(sample_messages)
        mock_create.side_effect = RuntimeError("cannot open db")

        result = await _collect_messages(sample_config, mock_logger, 24)

        mock_logger.error.assert_called_once()
        assert "RuntimeError" in mock_logger.error.call_args[0][0]
        assert result == {"Test Channel": sample_messages}


@pytest.mark.unit
@pytest.mark.asyncio
async def test_build_digest_calls_storage_when_enabled(sample_config, mock_logger, sample_messages):
    """build_digest saves messages to storage when enabled."""
    sample_config.storage = StorageConfig(enabled=True, backend="sqlite", path=":memory:")
    mock_backend = MagicMock()
    mock_backend.save_messages = AsyncMock(return_value=len(sample_messages))
    mock_backend.close = AsyncMock()

    with (
        patch("src.core.MessageCollector") as mock_collector_class,
        patch("src.core.Summarizer") as mock_summarizer_class,
        patch("src.core.DigestFormatter") as mock_formatter_class,
        patch("src.core.create_storage", new_callable=AsyncMock) as mock_create,
    ):
        mock_collector_class.return_value = _make_collector_mock(sample_messages)
        mock_create.return_value = mock_backend

        mock_summarizer = MagicMock()
        mock_summarizer.summarize_all = AsyncMock(
            return_value={"channel_summaries": {}, "overview": ""}
        )
        mock_summarizer_class.return_value = mock_summarizer

        mock_formatter = MagicMock()
        mock_formatter.create_digest = MagicMock(return_value="digest")
        mock_formatter_class.return_value = mock_formatter

        await build_digest(sample_config, mock_logger, hours=24)

        mock_create.assert_called_once_with(sample_config.storage)
        mock_backend.save_messages.assert_called_once_with(sample_messages)
        mock_backend.close.assert_called_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_save_to_storage_close_failure_is_non_fatal(
    sample_config, mock_logger, sample_messages
):
    """storage.close() raises: error logged, no exception propagated."""
    from src.core import _save_to_storage

    sample_config.storage = StorageConfig(enabled=True, backend="sqlite", path=":memory:")
    mock_backend = MagicMock()
    mock_backend.save_messages = AsyncMock(return_value=len(sample_messages))
    mock_backend.close = AsyncMock(side_effect=RuntimeError("close boom"))

    with patch("src.core.create_storage", new_callable=AsyncMock) as mock_create:
        mock_create.return_value = mock_backend
        await _save_to_storage(sample_config, {"Test Channel": sample_messages}, mock_logger)

    mock_logger.error.assert_called()
    error_calls = [str(c) for c in mock_logger.error.call_args_list]
    assert any("close" in c.lower() for c in error_calls)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_build_digest_storage_disabled_does_not_save(
    sample_config, mock_logger, sample_messages
):
    """build_digest skips storage when disabled."""
    sample_config.storage = StorageConfig(enabled=False)
    with (
        patch("src.core.MessageCollector") as mock_collector_class,
        patch("src.core.Summarizer") as mock_summarizer_class,
        patch("src.core.DigestFormatter") as mock_formatter_class,
        patch("src.core.create_storage", new_callable=AsyncMock) as mock_create,
    ):
        mock_collector_class.return_value = _make_collector_mock(sample_messages)
        mock_create.return_value = None

        mock_summarizer = MagicMock()
        mock_summarizer.summarize_all = AsyncMock(
            return_value={"channel_summaries": {}, "overview": ""}
        )
        mock_summarizer_class.return_value = mock_summarizer

        mock_formatter = MagicMock()
        mock_formatter.create_digest = MagicMock(return_value="digest")
        mock_formatter_class.return_value = mock_formatter

        await build_digest(sample_config, mock_logger, hours=24)

        mock_create.assert_called_once_with(sample_config.storage)


# --- _apply_filters tests ---


def _make_filter_spec(class_path: str, **cfg) -> FilterSpec:
    return FilterSpec(class_path=class_path, config=dict(cfg))


class _BrokenFilter:
    name = "broken"

    async def filter(self, channel, messages):
        raise RuntimeError("kaboom")


class _PassFilter:
    name = "pass"

    async def filter(self, channel, messages):
        return messages[:1]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_apply_filters_empty_global_specs_returns_unchanged(
    sample_config, mock_logger, sample_messages
):
    """No global filters configured -> messages unchanged."""
    sample_config.settings.filters = []
    ch_cfg = ChannelConfig(id="@test", name="Test Channel")
    result = await _apply_filters(ch_cfg, sample_messages, sample_config, mock_logger)
    assert result == sample_messages


@pytest.mark.unit
@pytest.mark.asyncio
async def test_apply_filters_channel_none_uses_global(sample_config, mock_logger, sample_messages):
    """channel.filters=None falls back to global filter list."""
    sample_config.settings.filters = [
        _make_filter_spec("src.extensions.filters.KeywordFilter", include=["message 1"])
    ]
    ch_cfg = ChannelConfig(id="@test", name="Test Channel", filters=None)
    result = await _apply_filters(ch_cfg, sample_messages, sample_config, mock_logger)
    assert len(result) == 1
    assert result[0].text == "Test message 1"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_apply_filters_channel_empty_list_overrides_global(
    sample_config, mock_logger, sample_messages
):
    """channel.filters=[] is explicit no-op even when global has filters."""
    sample_config.settings.filters = [
        _make_filter_spec("src.extensions.filters.MinLengthFilter", min_chars=9999)
    ]
    ch_cfg = ChannelConfig(id="@test", name="Test Channel", filters=[])
    result = await _apply_filters(ch_cfg, sample_messages, sample_config, mock_logger)
    assert result == sample_messages


@pytest.mark.unit
@pytest.mark.asyncio
async def test_apply_filters_channel_list_overrides_global(
    sample_config, mock_logger, sample_messages
):
    """channel.filters with entries overrides global entirely."""
    sample_config.settings.filters = [
        _make_filter_spec("src.extensions.filters.MinLengthFilter", min_chars=9999)
    ]
    ch_cfg = ChannelConfig(
        id="@test",
        name="Test Channel",
        filters=[_make_filter_spec("src.extensions.filters.MinLengthFilter", min_chars=1)],
    )
    result = await _apply_filters(ch_cfg, sample_messages, sample_config, mock_logger)
    assert result == sample_messages


@pytest.mark.unit
@pytest.mark.asyncio
async def test_apply_filters_chain_ordering(sample_config, mock_logger):
    """Filters apply in order: output of first feeds second."""
    from datetime import datetime, timezone

    from src.collector import Message

    msgs = [
        Message(
            "hello world job", "u", datetime(2025, 1, 1, tzinfo=timezone.utc), "#", "ch", False, ""
        ),
        Message(
            "hello world", "u", datetime(2025, 1, 1, tzinfo=timezone.utc), "#", "ch", False, ""
        ),
        Message(
            "job offer at company",
            "u",
            datetime(2025, 1, 1, tzinfo=timezone.utc),
            "#",
            "ch",
            False,
            "",
        ),
    ]
    sample_config.settings.filters = [
        _make_filter_spec("src.extensions.filters.KeywordFilter", include=["job"]),
        _make_filter_spec("src.extensions.filters.KeywordFilter", exclude=["company"]),
    ]
    ch_cfg = ChannelConfig(id="@test", name="ch")
    result = await _apply_filters(ch_cfg, msgs, sample_config, mock_logger)
    assert len(result) == 1
    assert result[0].text == "hello world job"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_apply_filters_unresolvable_class_path_logged_and_skipped(
    sample_config, mock_logger, sample_messages
):
    """Unresolvable class_path: error logged, filter skipped, messages preserved."""
    sample_config.settings.filters = [
        _make_filter_spec("nonexistent.module.BadFilter"),
    ]
    ch_cfg = ChannelConfig(id="@test", name="Test Channel")
    result = await _apply_filters(ch_cfg, sample_messages, sample_config, mock_logger)
    mock_logger.error.assert_called_once()
    assert "nonexistent.module.BadFilter" in mock_logger.error.call_args[0][0]
    assert result == sample_messages


@pytest.mark.unit
@pytest.mark.asyncio
async def test_apply_filters_init_error_logged_and_skipped(
    sample_config, mock_logger, sample_messages
):
    """Filter instantiation error: logged, filter skipped, messages preserved."""
    sample_config.settings.filters = [
        _make_filter_spec("src.extensions.filters.MinLengthFilter", min_chars="not_an_int"),
    ]
    ch_cfg = ChannelConfig(id="@test", name="Test Channel")
    result = await _apply_filters(ch_cfg, sample_messages, sample_config, mock_logger)
    mock_logger.error.assert_called_once()
    assert result == sample_messages


@pytest.mark.unit
@pytest.mark.asyncio
async def test_apply_filters_filter_exception_skips_that_filter_preserves_list(
    sample_config, mock_logger, sample_messages
):
    """filter() raises -> error logged, that step skipped, next filter still runs."""
    sample_config.settings.filters = [
        _make_filter_spec("tests.test_core._BrokenFilter"),
        _make_filter_spec("tests.test_core._PassFilter"),
    ]
    ch_cfg = ChannelConfig(id="@test", name="Test Channel")
    result = await _apply_filters(ch_cfg, sample_messages, sample_config, mock_logger)
    assert len(result) == 1
    mock_logger.error.assert_called_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_collect_messages_applies_filters_before_storage(
    sample_config, mock_logger, sample_messages
):
    """_collect_messages applies filters; only filtered messages reach storage."""
    sample_config.settings.filters = [
        _make_filter_spec("src.extensions.filters.MinLengthFilter", min_chars=99999)
    ]
    sample_config.storage = StorageConfig(enabled=True, backend="sqlite", path=":memory:")
    mock_backend = MagicMock()
    mock_backend.save_messages = AsyncMock(return_value=0)
    mock_backend.close = AsyncMock()

    with (
        patch("src.core.MessageCollector") as mock_collector_class,
        patch("src.core.create_storage", new_callable=AsyncMock) as mock_create,
    ):
        mock_collector_class.return_value = _make_collector_mock(sample_messages)
        mock_create.return_value = mock_backend

        result = await _collect_messages(sample_config, mock_logger, 24)

    assert result == {"Test Channel": []}
    mock_backend.save_messages.assert_called_once_with([])


@pytest.mark.unit
def test_order_groups_pushes_literal_other_last_when_locale_differs(sample_config):
    """Literal "Other" must sort last even when output_language localizes the bucket name."""
    from src.core import _order_groups

    sample_config.settings.output_language = "Russian"
    grouped = {"News": [], "Other": [], "Sport": []}
    order = _order_groups(grouped, sample_config)
    assert order[-1] == "Other"
    assert set(order) == {"News", "Other", "Sport"}


@pytest.mark.unit
def test_order_groups_pushes_literal_other_case_insensitive(sample_config):
    """Case variants of "Other" (e.g. "OTHER", "other") all push to the end."""
    from src.core import _order_groups

    sample_config.settings.output_language = "English"
    grouped = {"News": [], "OTHER": [], "Sport": []}
    order = _order_groups(grouped, sample_config)
    assert order[-1] == "OTHER"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_summary_message_dedupes_split_group_names(
    sample_config, mock_logger, sample_messages
):
    """When a group's formatted message is split into >1 chunk, the summary header
    must list that group exactly once — not once per chunk."""
    long_news = "a" * 4500  # exceeds split_message default max_length=4000
    sample_config.settings.digest_mode = "digest"

    with (
        patch("src.core.MessageCollector") as mock_collector_class,
        patch("src.core.Summarizer") as mock_summarizer_class,
        patch("src.core.DigestGrouper") as mock_grouper_class,
        patch("src.core.DigestFormatter") as mock_formatter_class,
        patch("src.core.DigestSender") as mock_sender_class,
    ):
        mock_collector = MagicMock()
        mock_collector.connect = AsyncMock()
        mock_collector.fetch_messages = AsyncMock(return_value={"Test Channel": sample_messages})
        mock_collector.disconnect = AsyncMock()
        mock_collector_class.return_value = mock_collector

        mock_summarizer = MagicMock()
        mock_summarizer.summarize_all = AsyncMock(
            return_value={
                "channel_summaries": {"Test Channel": "- Long news"},
                "overview": "",
            }
        )
        mock_summarizer_class.return_value = mock_summarizer

        mock_grouper = MagicMock()
        mock_grouper.group_summaries = AsyncMock(
            return_value={"News": [GroupedPoint(point="X", source="Test Channel")]}
        )
        mock_grouper_class.return_value = mock_grouper

        mock_formatter = MagicMock()
        mock_formatter.format_group_message = MagicMock(return_value=long_news)
        mock_formatter.format_group_summary_message = MagicMock(return_value="Summary")
        mock_formatter_class.return_value = mock_formatter

        mock_sender = MagicMock()
        mock_sender.cleanup_old_digests = AsyncMock()
        mock_sender.send_channel_messages_with_tracking = AsyncMock(return_value=True)
        mock_sender_class.return_value = mock_sender

        await generate_and_send_digest(sample_config, mock_logger, hours=24, user_id=123456789)

        call_kwargs = mock_formatter.format_group_summary_message.call_args.kwargs
        assert call_kwargs["group_names"] == ["News"]


def _make_single_channel_collector(messages):
    """Collector mock for the single-channel path."""
    mock_collector = MagicMock()
    mock_collector.connect = AsyncMock()
    mock_collector.fetch_channel_messages = AsyncMock(return_value=messages)
    mock_collector.disconnect = AsyncMock()
    return mock_collector


@pytest.mark.unit
@pytest.mark.parametrize(
    "wanted", ["Test Channel", "test channel", "@test_channel", " @TEST_CHANNEL "]
)
def test_resolve_channel_matches_name_or_id(sample_config, wanted):
    """A channel is addressable by its config name or its id, case-insensitively."""
    assert _resolve_channel(sample_config, wanted).name == "Test Channel"


@pytest.mark.unit
def test_resolve_channel_lists_known_names(sample_config):
    """An unknown channel fails with the configured names, so the caller can retry."""
    with pytest.raises(ValueError, match="Test Channel, Private Group"):
        _resolve_channel(sample_config, "Nope")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_collect_channel_messages_prefers_storage(
    sample_config, mock_logger, sample_messages
):
    """Stored messages are served without touching Telegram, newest-first flipped to chronological."""
    mock_backend = MagicMock()
    mock_backend.query_messages = AsyncMock(return_value=list(reversed(sample_messages)))
    mock_backend.close = AsyncMock()

    with (
        patch("src.core.create_storage", new_callable=AsyncMock) as mock_create,
        patch("src.core.MessageCollector") as mock_collector_class,
    ):
        mock_create.return_value = mock_backend

        messages, source = await collect_channel_messages(
            sample_config, mock_logger, "Test Channel", hours=12, limit=50
        )

        assert source == "storage"
        assert messages == sample_messages
        assert mock_backend.query_messages.call_args.kwargs["channel_name"] == "Test Channel"
        assert mock_backend.query_messages.call_args.kwargs["limit"] == 50
        mock_backend.close.assert_called_once()
        mock_collector_class.assert_not_called()


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "storage_result",
    [None, []],
    ids=["storage_disabled", "storage_empty"],
)
async def test_collect_channel_messages_falls_back_to_telegram(
    sample_config, mock_logger, sample_messages, storage_result
):
    """No usable stored data means a live read, with the config filters applied."""
    mock_backend = MagicMock()
    mock_backend.query_messages = AsyncMock(return_value=[])
    mock_backend.close = AsyncMock()

    with (
        patch("src.core.create_storage", new_callable=AsyncMock) as mock_create,
        patch("src.core.MessageCollector") as mock_collector_class,
        patch("src.core._apply_filters", new_callable=AsyncMock) as mock_filters,
    ):
        mock_create.return_value = None if storage_result is None else mock_backend
        collector = _make_single_channel_collector(sample_messages)
        mock_collector_class.return_value = collector
        mock_filters.return_value = sample_messages

        messages, source = await collect_channel_messages(
            sample_config, mock_logger, "@test_channel", hours=6
        )

        assert source == "telegram"
        assert messages == sample_messages
        collector.disconnect.assert_called_once()
        mock_filters.assert_called_once()
        assert mock_filters.call_args[0][0].name == "Test Channel"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_collect_channel_messages_falls_back_when_storage_raises(
    sample_config, mock_logger, sample_messages
):
    """A broken store logs and degrades to Telegram instead of failing the call."""
    with (
        patch("src.core.create_storage", new_callable=AsyncMock) as mock_create,
        patch("src.core.MessageCollector") as mock_collector_class,
        patch("src.core._apply_filters", new_callable=AsyncMock) as mock_filters,
    ):
        mock_create.side_effect = RuntimeError("db down")
        mock_collector_class.return_value = _make_single_channel_collector(sample_messages)
        mock_filters.return_value = sample_messages

        _, source = await collect_channel_messages(sample_config, mock_logger, "Test Channel")

        assert source == "telegram"
        assert "RuntimeError" in mock_logger.error.call_args[0][0]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_collect_channel_messages_keeps_newest_within_limit(
    sample_config, mock_logger, sample_messages
):
    """The limit trims the oldest messages, since the newest ones matter most."""
    with (
        patch("src.core.create_storage", new_callable=AsyncMock) as mock_create,
        patch("src.core.MessageCollector") as mock_collector_class,
        patch("src.core._apply_filters", new_callable=AsyncMock) as mock_filters,
    ):
        mock_create.return_value = None
        mock_collector_class.return_value = _make_single_channel_collector(sample_messages)
        mock_filters.return_value = sample_messages

        messages, _ = await collect_channel_messages(
            sample_config, mock_logger, "Test Channel", limit=1
        )

        assert messages == sample_messages[-1:]


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [0, -1, 501, True, 2.5, "10"])
async def test_collect_channel_messages_rejects_bad_limit(sample_config, mock_logger, limit):
    """An out-of-range limit fails before any storage or Telegram work happens."""
    with patch("src.core.create_storage", new_callable=AsyncMock) as mock_create:
        with pytest.raises(ValueError, match="limit must be between"):
            await collect_channel_messages(sample_config, mock_logger, "Test Channel", limit=limit)

        mock_create.assert_not_called()


def _msg(channel: str, hour: int, text: str = "hit"):
    return Message(
        text=text,
        sender="U",
        timestamp=datetime(2026, 9, 1, hour, tzinfo=timezone.utc),
        link=f"https://t.me/x/{hour}",
        channel_name=channel,
        has_media=False,
        media_type="",
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_search_messages_merges_channels_newest_first(sample_config, mock_logger):
    """Matches from every channel are merged, sorted newest first and capped at limit."""
    results = {
        "Test Channel": [_msg("Test Channel", 1), _msg("Test Channel", 5)],
        "Private Group": [_msg("Private Group", 3)],
    }
    with patch("src.core.MessageCollector") as mock_cls:
        collector = mock_cls.return_value
        collector.connect = AsyncMock()
        collector.disconnect = AsyncMock()
        collector.fetch_channel_messages = AsyncMock(
            side_effect=lambda ch, since, search, limit: results[ch.name]
        )

        found, failed = await search_messages(
            sample_config, mock_logger, "  kubernetes  ", days=7, limit=2
        )

    assert [m.timestamp.hour for m in found] == [5, 3]
    assert failed == []
    for call in collector.fetch_channel_messages.call_args_list:
        assert call.kwargs == {"search": "kubernetes", "limit": 2}
    collector.disconnect.assert_awaited_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_search_messages_reports_failed_channel(sample_config, mock_logger):
    """A channel that errors is reported by name; the others still return matches."""

    async def fetch(ch, since, search, limit):
        if ch.name == "Private Group":
            raise RuntimeError("channel is private")
        return [_msg(ch.name, 2)]

    with patch("src.core.MessageCollector") as mock_cls:
        collector = mock_cls.return_value
        collector.connect = AsyncMock()
        collector.disconnect = AsyncMock()
        collector.fetch_channel_messages = AsyncMock(side_effect=fetch)

        found, failed = await search_messages(sample_config, mock_logger, "q")

    assert [m.channel_name for m in found] == ["Test Channel"]
    assert failed == ["Private Group"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_search_messages_single_channel(sample_config, mock_logger):
    """channel narrows the search to that one configured channel, matched by name."""
    with patch("src.core.MessageCollector") as mock_cls:
        collector = mock_cls.return_value
        collector.connect = AsyncMock()
        collector.disconnect = AsyncMock()
        collector.fetch_channel_messages = AsyncMock(return_value=[])

        await search_messages(sample_config, mock_logger, "q", channel="private group")

    searched = [c.args[0].name for c in collector.fetch_channel_messages.call_args_list]
    assert searched == ["Private Group"]


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kwargs,match",
    [
        ({"query": "   "}, "query must be"),
        ({"query": "q", "days": 0}, "days must be between"),
        ({"query": "q", "days": 366}, "days must be between"),
        ({"query": "q", "limit": 101}, "limit must be between"),
        ({"query": "q", "limit": True}, "limit must be between"),
        ({"query": "q", "channel": "Nope"}, "Unknown channel"),
    ],
)
async def test_search_messages_rejects_bad_arguments(sample_config, mock_logger, kwargs, match):
    """Bad arguments fail before any Telegram connection is opened."""
    with patch("src.core.MessageCollector") as mock_cls:
        with pytest.raises(ValueError, match=match):
            await search_messages(sample_config, mock_logger, **kwargs)

    mock_cls.assert_not_called()
