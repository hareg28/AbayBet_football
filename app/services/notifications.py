"""Outbound Telegram push receipts.

Mass settlements can fan out to thousands of messages at once. To stay well
below Telegram's ~30 msg/sec broadcast cap (and avoid HTTP 429 flood blocks)
messages are pushed onto an in-process queue and drained by a single worker
throttled to ``RATE_PER_SEC`` messages per second.
"""
from __future__ import annotations

import asyncio

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardMarkup

from app.utils.logging import get_logger

log = get_logger(__name__)

RATE_PER_SEC = 25


class NotificationService:
    def __init__(self, bot: Bot) -> None:
        self._bot = bot
        self._queue: asyncio.Queue[
            tuple[int, str, InlineKeyboardMarkup | None]
        ] = asyncio.Queue()

    async def enqueue(
        self,
        chat_id: int,
        text: str,
        reply_markup: InlineKeyboardMarkup | None = None,
    ) -> None:
        await self._queue.put((chat_id, text, reply_markup))

    async def run(self) -> None:
        """Drain the queue forever, throttled to ``RATE_PER_SEC``."""
        delay = 1.0 / RATE_PER_SEC
        while True:
            chat_id, text, reply_markup = await self._queue.get()
            try:
                await self._bot.send_message(
                    chat_id, text, parse_mode="HTML", reply_markup=reply_markup
                )
            except TelegramAPIError as exc:
                log.warning("notification to %s failed: %s", chat_id, exc)
            finally:
                self._queue.task_done()
            await asyncio.sleep(delay)


_notifier: NotificationService | None = None


def set_notifier(service: NotificationService) -> None:
    global _notifier
    _notifier = service


def get_notifier() -> NotificationService | None:
    return _notifier
