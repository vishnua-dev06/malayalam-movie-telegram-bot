"""Opt-in per-update timing for handler, MongoDB, and Bot API work."""

from __future__ import annotations

import contextvars
import os
import time
from dataclasses import dataclass

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject
from app.core.logging import get_logger

logger = get_logger(__name__)
_enabled = os.getenv("BOT_TIMING_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}


@dataclass(slots=True)
class UpdateTimings:
    database_seconds: float = 0.0
    telegram_seconds: float = 0.0


_current_timings: contextvars.ContextVar[UpdateTimings | None] = contextvars.ContextVar(
    "bot_update_timings", default=None
)


def timing_enabled() -> bool:
    return _enabled


def set_timing_enabled(enabled: bool) -> None:
    global _enabled
    _enabled = bool(enabled)


def record_telegram_time(seconds: float) -> None:
    timings = _current_timings.get()
    if timings is not None:
        timings.telegram_seconds += max(0.0, seconds)


def record_database_time(seconds: float) -> None:
    timings = _current_timings.get()
    if timings is not None:
        timings.database_seconds += max(0.0, seconds)


class UpdateTimingMiddleware(BaseMiddleware):
    """Log elapsed local, database, and Telegram time without user identifiers."""

    async def __call__(self, handler, event: TelegramObject, data: dict):
        if not _enabled:
            return await handler(event, data)
        timings = UpdateTimings()
        token = _current_timings.set(timings)
        started = time.perf_counter()
        try:
            return await handler(event, data)
        finally:
            elapsed = time.perf_counter() - started
            logger.info(
                "UPDATE_TIMING handler_ms=%.2f db_ms=%.2f telegram_ms=%.2f update_ms=%.2f",
                elapsed * 1000,
                timings.database_seconds * 1000,
                timings.telegram_seconds * 1000,
                elapsed * 1000,
            )
            _current_timings.reset(token)

