"""Bounded background delivery of operator events to a configured Telegram channel."""

from __future__ import annotations

import asyncio

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest

from app.core.logging import get_logger
logger = get_logger(__name__)
LOG_QUEUE_MAX_SIZE = 500


def initialize_log_channel(bot: Bot, channel_id: int | None) -> None:
    setattr(bot, "_admin_log_channel_id", channel_id)
    setattr(bot, "_admin_log_queue", asyncio.Queue(maxsize=LOG_QUEUE_MAX_SIZE))


def enqueue_admin_log(bot: Bot, text: str) -> bool:
    channel_id = getattr(bot, "_admin_log_channel_id", None)
    queue = getattr(bot, "_admin_log_queue", None)
    if not channel_id or queue is None:
        return False
    try:
        queue.put_nowait((int(channel_id), text[:4000]))
        return True
    except asyncio.QueueFull:
        logger.warning("Admin log queue is full; dropping one low-priority event")
        return False


def set_admin_log_channel(bot: Bot, channel_id: int | None) -> None:
    setattr(bot, "_admin_log_channel_id", channel_id)


async def run_log_channel_worker(
    bot: Bot, shutdown: asyncio.Event, *, max_retries: int = 2
) -> None:
    queue: asyncio.Queue[tuple[int, str]] | None = getattr(bot, "_admin_log_queue", None)
    if queue is None:
        return
    while not shutdown.is_set() or not queue.empty():
        try:
            channel_id, text = await asyncio.wait_for(queue.get(), timeout=0.5)
        except TimeoutError:
            continue
        try:
            for attempt in range(max_retries + 1):
                try:
                    await bot.send_message(
                        chat_id=channel_id,
                        text=text,
                        parse_mode="HTML",
                        disable_notification=True,
                    )
                    break
                except TelegramBadRequest:
                    try:
                        await bot.send_message(
                            chat_id=channel_id,
                            text=text,
                            parse_mode=None,
                            disable_notification=True,
                        )
                    except Exception as fallback_exc:
                        logger.warning(
                            "Could not deliver an admin log event: %s",
                            type(fallback_exc).__name__,
                        )
                    break
                except Exception as exc:
                    if attempt >= max_retries:
                        logger.warning(
                            "Could not deliver an admin log event: %s",
                            type(exc).__name__,
                        )
                    else:
                        await asyncio.sleep(0.5 * (attempt + 1))
        finally:
            queue.task_done()
