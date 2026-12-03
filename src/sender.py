"""
Telegram bot sender for delivering digests.
"""

import asyncio
import datetime as dt
import logging
import warnings
from typing import Awaitable, Callable, Literal, Optional, TypeVar

from telegram import Bot
from telegram import Message as TelegramMessage
from telegram.constants import ParseMode
from telegram.error import BadRequest, Forbidden, RetryAfter, TelegramError

from src.config_loader import Config
from src.formatter import DigestFormatter
from src.utils import (
    clear_digest_message_ids,
    get_digest_message_ids,
    markdown_to_telegram_html,
    save_digest_message_ids,
    split_message,
)

T = TypeVar("T")

FLOOD_WAIT_CAP = 60
FLOOD_WAIT_BUDGET = 120


def _retry_after_seconds(error: RetryAfter) -> float:
    # PTB 22.x warns on int access and switches to timedelta under PTB_TIMEDELTA
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        value = error.retry_after
    if isinstance(value, dt.timedelta):
        return value.total_seconds()
    return float(value)


class DigestSender:
    """Sends digests via Telegram bot."""

    def __init__(self, config: Config, logger: logging.Logger):
        """
        Initialize sender.

        Args:
            config: Application configuration
            logger: Logger instance
        """
        self.config = config
        self.logger = logger
        self.bot = Bot(token=config.telegram_bot_token)
        self.target_user_id = config.settings.target_user_id
        self.formatter = DigestFormatter(config, logger)
        self._flood_budget: float = FLOOD_WAIT_BUDGET

    async def _with_flood_retry(self, call: Callable[[], Awaitable[T]], what: str) -> T:
        """Run a Bot API call, waiting out one RetryAfter within the cap and the run budget.

        Raises:
            RetryAfter: If the wait is too long or the retry hits flood control again
        """
        try:
            return await call()
        except RetryAfter as e:
            wait = _retry_after_seconds(e) + 1
            if wait > FLOOD_WAIT_CAP or wait > self._flood_budget:
                self.logger.warning(
                    f"Flood control on {what}: wait {wait:.0f}s exceeds limit "
                    f"(budget left {self._flood_budget:.0f}s), not retrying"
                )
                raise
            self._flood_budget -= wait
            self.logger.warning(f"Flood control on {what}, retrying in {wait:.0f}s")
            await asyncio.sleep(wait)
            return await call()

    async def _send_formatted(self, user_id: int, text: str, what: str) -> TelegramMessage:
        """Send Markdown text as Telegram HTML, falling back to plain text if Telegram rejects it.

        Raises:
            TelegramError: If sending fails for any reason other than entity parsing
        """
        try:
            return await self.bot.send_message(
                chat_id=user_id,
                text=markdown_to_telegram_html(text),
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=False,
            )
        except TelegramError as e:
            if "Can't parse entities" not in str(e):
                raise
            self.logger.warning(f"Formatting error in {what}, falling back to plain text: {e}")
            return await self.bot.send_message(
                chat_id=user_id,
                text=text,
                parse_mode=None,
                disable_web_page_preview=False,
            )

    async def _send_message_part(self, user_id: int, text: str, part_num: int) -> None:
        """Send a single message part."""
        await self._send_formatted(user_id, text, f"part {part_num}")

    async def send_digest(self, digest: str, user_id: Optional[int] = None) -> bool:
        """
        Send digest to user.

        Args:
            digest: Formatted digest text
            user_id: Target user ID (defaults to configured user)

        Returns:
            True if successful, False otherwise
        """
        if user_id is None:
            user_id = self.target_user_id

        # Verify authorized user
        if user_id != self.target_user_id:
            self.logger.warning(f"Unauthorized send attempt to user {user_id}")
            return False

        self.logger.info(f"Sending digest to user {user_id}")

        try:
            # Split message if too long
            parts = split_message(digest, max_length=4000)

            if len(parts) > 1:
                self.logger.info(f"Digest split into {len(parts)} messages")

            # Send each part
            for i, part in enumerate(parts, 1):
                await self._send_message_part(user_id, part, i)

                if len(parts) > 1:
                    self.logger.info(f"Sent part {i}/{len(parts)}")

            self.logger.info("✅ Digest sent successfully")
            return True

        except TelegramError as e:
            self.logger.error(f"❌ Failed to send digest: {e}")
            return False

    async def send_channel_messages(
        self, channel_messages: list[tuple[str, str]], user_id: Optional[int] = None
    ) -> bool:
        """
        Send separate messages for each channel.

        Args:
            channel_messages: List of (channel_name, message_text) tuples
            user_id: Target user ID (defaults to configured user)

        Returns:
            True if all messages sent successfully, False otherwise
        """
        if user_id is None:
            user_id = self.target_user_id

        # Verify authorized user
        if user_id != self.target_user_id:
            self.logger.warning(f"Unauthorized send attempt to user {user_id}")
            return False

        self.logger.info(f"Sending {len(channel_messages)} channel messages to user {user_id}")

        success_count = 0
        failed_channels = []

        for i, (channel_name, message_text) in enumerate(channel_messages, 1):
            try:
                self.logger.info(f"Sending message {i}/{len(channel_messages)}: {channel_name}")

                # Verify message length
                if len(message_text) > 4096:
                    self.logger.error(
                        f"Message for '{channel_name}' exceeds 4096 chars ({len(message_text)}), splitting..."
                    )
                    # Split and send parts
                    parts = split_message(message_text, max_length=4000)
                    for part_num, part in enumerate(parts, 1):
                        await self._send_message_part(user_id, part, part_num)
                        self.logger.info(f"Sent part {part_num}/{len(parts)} for {channel_name}")
                else:
                    # Send as single message
                    await self._send_message_part(user_id, message_text, 1)

                success_count += 1
                self.logger.info(f"✅ Successfully sent message for {channel_name}")

                # Small delay between messages to avoid rate limiting
                if i < len(channel_messages):
                    await asyncio.sleep(0.5)

            except TelegramError as e:
                self.logger.error(f"❌ Failed to send message for {channel_name}: {e}")
                failed_channels.append(channel_name)
                continue

        # Log summary
        if success_count == len(channel_messages):
            self.logger.info(f"✅ All {success_count} channel messages sent successfully")
            return True
        else:
            self.logger.warning(
                f"⚠️ Sent {success_count}/{len(channel_messages)} messages. "
                f"Failed: {', '.join(failed_channels)}"
            )
            return False

    async def send_message(self, text: str, user_id: Optional[int] = None) -> bool:
        """
        Send a simple text message.

        Args:
            text: Message text
            user_id: Target user ID

        Returns:
            True if successful
        """
        if user_id is None:
            user_id = self.target_user_id

        if user_id != self.target_user_id:
            return False

        try:
            await self._send_formatted(user_id, text, "send_message")
            return True
        except TelegramError as e:
            self.logger.error(f"Failed to send message: {e}")
            return False

    async def cleanup_old_digests(self, user_id: Optional[int] = None) -> bool:
        """
        Delete previous digest messages.

        IDs that failed with a transient error stay stored for the next cleanup;
        IDs Telegram refuses to delete (BadRequest, Forbidden) are dropped: a retry
        cannot change the outcome, so they do not count as a failure.

        Args:
            user_id: Target user ID (defaults to configured user)

        Returns:
            True if nothing is left to retry, False if some IDs are kept for retry
        """
        if user_id is None:
            user_id = self.target_user_id

        # Verify authorized user
        if user_id != self.target_user_id:
            self.logger.warning(f"Unauthorized cleanup attempt for user {user_id}")
            return False

        # Get stored message IDs
        message_ids = get_digest_message_ids(user_id)

        if not message_ids:
            self.logger.info("No previous digest messages to clean up")
            return True

        self.logger.info(f"Cleaning up {len(message_ids)} previous digest messages")

        self._flood_budget = FLOOD_WAIT_BUDGET
        outcomes: dict[int, Literal["deleted", "retry", "dropped"]] = {}
        for i, mid in enumerate(message_ids):
            try:
                outcomes[mid] = await self._delete_message(user_id, mid)
            except RetryAfter:
                self.logger.warning(
                    f"Flood control persists, stopping cleanup: "
                    f"{len(message_ids) - i} messages kept for retry"
                )
                outcomes.update({m: "retry" for m in message_ids[i:]})
                break
        retry_ids = [mid for mid, outcome in outcomes.items() if outcome == "retry"]
        dropped_count = sum(outcome == "dropped" for outcome in outcomes.values())
        deleted_count = len(outcomes) - len(retry_ids) - dropped_count

        if retry_ids:
            save_digest_message_ids(retry_ids, user_id)
            self.logger.warning(
                f"⚠️ Cleaned up {deleted_count} messages, {dropped_count} dropped, "
                f"{len(retry_ids)} kept for retry"
            )
            return False

        clear_digest_message_ids(user_id)
        self.logger.info(f"✅ Cleaned up {deleted_count} messages, {dropped_count} dropped")
        return True

    async def _delete_message(
        self, user_id: int, message_id: int
    ) -> Literal["deleted", "retry", "dropped"]:
        """Delete one message and report what happened to it.

        Raises:
            RetryAfter: If flood control outlasts one retry, so the caller can stop
        """
        try:
            await self._with_flood_retry(
                lambda: self.bot.delete_message(chat_id=user_id, message_id=message_id),
                f"delete {message_id}",
            )
            return "deleted"
        except (BadRequest, Forbidden) as e:
            if "message to delete not found" in str(e).lower():
                self.logger.debug(f"Message {message_id} already deleted")
                return "deleted"
            self.logger.warning(f"Cannot delete message {message_id}, dropping it: {e}")
            return "dropped"
        except RetryAfter:
            raise
        except TelegramError as e:
            self.logger.warning(f"Failed to delete message {message_id}, will retry: {e}")
            return "retry"

    async def _send_message_with_tracking(
        self, user_id: int, message_text: str, channel_name: str
    ) -> Optional[int]:
        """
        Send a message with markdown fallback and return message ID.

        Args:
            user_id: Target user ID
            message_text: Message text to send
            channel_name: Channel name for logging

        Returns:
            Message ID if successful, None otherwise
        """
        message = await self._with_flood_retry(
            lambda: self._send_formatted(user_id, message_text, channel_name), channel_name
        )
        return message.message_id

    async def _send_summary_message(
        self,
        user_id: int,
        summary_message: str,
    ) -> Optional[int]:
        """
        Send summary message and return message ID.

        Args:
            user_id: Target user ID
            summary_message: Summary message text

        Returns:
            Message ID if successful, None otherwise
        """
        try:
            message = await self._with_flood_retry(
                lambda: self._send_formatted(user_id, summary_message, "summary"), "summary"
            )
        except TelegramError as e:
            self.logger.warning(f"⚠️ Failed to send summary message: {e}")
            return None
        self.logger.info("✅ Summary message sent")
        return message.message_id

    def _log_and_return_result(
        self, success_count: int, total_count: int, failed_channels: list[str]
    ) -> bool:
        """
        Log summary and return success status.

        Args:
            success_count: Number of successful sends
            total_count: Total number of messages
            failed_channels: List of failed channel names

        Returns:
            True if all successful, False otherwise
        """
        if success_count == total_count:
            self.logger.info(f"✅ All {success_count} channel messages sent successfully")
            return True
        self.logger.warning(
            f"⚠️ Sent {success_count}/{total_count} messages. "
            f"Failed: {', '.join(failed_channels)}"
        )
        return success_count > 0

    async def _send_channel_messages_loop(
        self, user_id: int, channel_messages: list[tuple[str, str]]
    ) -> tuple[list[int], int, list[str]]:
        """
        Send messages for all channels.

        Args:
            user_id: Target user ID
            channel_messages: List of (channel_name, message_text) tuples

        Returns:
            Tuple of (sent_message_ids, success_count, failed_channels)
        """
        sent_message_ids = []
        success_count = 0
        failed_channels = []

        for i, (channel_name, message_text) in enumerate(channel_messages, 1):
            try:
                self.logger.info(f"Sending message {i}/{len(channel_messages)}: {channel_name}")

                message_id = await self._send_message_with_tracking(
                    user_id, message_text, channel_name
                )
                if message_id is not None:
                    sent_message_ids.append(message_id)
                    success_count += 1
                    self.logger.info(f"✅ Successfully sent message for {channel_name}")

                if i < len(channel_messages):
                    await asyncio.sleep(0.5)

            except TelegramError as e:
                self.logger.error(f"❌ Failed to send message for {channel_name}: {e}")
                failed_channels.append(channel_name)
                continue

        return sent_message_ids, success_count, failed_channels

    async def send_channel_messages_with_tracking(
        self,
        channel_messages: list[tuple[str, str]],
        summary_message: Optional[str] = None,
        user_id: Optional[int] = None,
    ) -> bool:
        """
        Send separate messages for each channel and track message IDs for cleanup.

        Sends the summary placeholder first so it appears at the top, then sends
        each channel message.

        Args:
            channel_messages: List of (channel_name, message_text) tuples
            summary_message: Optional summary message to send first as digest header
            user_id: Target user ID (defaults to configured user)

        Returns:
            True if all messages sent successfully, False otherwise
        """
        if user_id is None:
            user_id = self.target_user_id

        if user_id != self.target_user_id:
            self.logger.warning(f"Unauthorized send attempt to user {user_id}")
            return False

        self.logger.info(f"Sending {len(channel_messages)} channel messages to user {user_id}")

        self._flood_budget = FLOOD_WAIT_BUDGET

        # Send summary placeholder FIRST so it appears at the top of the chat
        summary_id = None
        if summary_message:
            summary_id = await self._send_summary_message(user_id, summary_message)

        # Send all channel messages and collect their IDs
        sent_message_ids, success_count, failed_channels = await self._send_channel_messages_loop(
            user_id, channel_messages
        )

        if summary_id is not None and success_count == 0:
            # All channel sends failed; remove the orphaned placeholder
            placeholder_id = summary_id
            try:
                await self._with_flood_retry(
                    lambda: self.bot.delete_message(chat_id=user_id, message_id=placeholder_id),
                    "orphaned summary",
                )
                self.logger.info("🗑️ Removed orphaned summary placeholder (no channels succeeded)")
                summary_id = None
            except TelegramError as e:
                self.logger.warning(f"⚠️ Failed to delete orphaned summary placeholder: {e}")

        # Save all message IDs for future cleanup (summary first for correct order)
        all_ids = ([summary_id] if summary_id else []) + sent_message_ids
        if all_ids and self.config.settings.auto_cleanup_old_digests:
            # ponytail: merge only with auto-cleanup, keep retry IDs under their own key if /cleanup leftovers must survive with it off
            all_ids = get_digest_message_ids(user_id) + all_ids
        if all_ids:
            save_digest_message_ids(all_ids, user_id)
            self.logger.info(f"Saved {len(all_ids)} message IDs for cleanup")

        return self._log_and_return_result(success_count, len(channel_messages), failed_channels)


async def main():
    """Test sender."""
    from src.config_loader import load_config
    from src.utils import setup_logging

    config = load_config()
    logger = setup_logging(config.log_level)

    sender = DigestSender(config, logger)

    test_digest = """
📰Тестовый дайджест

📌Краткий обзор
Это тестовое сообщение для проверки отправки дайджеста.

💻 Test Channel
- Тестовый пункт 1
- Тестовый пункт 2

---
📈 **Статистика**: 1 канал, 10 сообщений
    """

    success = await sender.send_digest(test_digest)
    print(f"Send result: {'✅ Success' if success else '❌ Failed'}")


if __name__ == "__main__":
    asyncio.run(main())
