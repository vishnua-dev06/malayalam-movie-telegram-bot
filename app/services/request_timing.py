"""Opt-in per-update timing for local handler, SQL, and Bot API work."""

from __future__ import annotations

import contextvars
import os
import re
import time
from dataclasses import dataclass

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject
from sqlalchemy import event
from sqlalchemy.engine import Engine

from app.core.logging import get_logger

logger = get_logger(__name__)
_enabled = os.getenv("BOT_TIMING_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}
_slow_sql_threshold_seconds = 0.1


def _safe_sql_preview(statement: str, limit: int = 320) -> str:
    """Return query shape only; never include literal values or bind parameters."""
    preview = re.sub(r"'(?:''|[^'])*'", lambda _match: "'?'", statement)
    preview = re.sub(r"\b\d+(?:\.\d+)?\b", "?", preview)
    preview = re.sub(r"\s+", " ", preview).strip()
    if len(preview) > limit:
        preview = preview[: limit - 3] + "..."
    return preview


@dataclass(slots=True)
class UpdateTimings:
    database_seconds: float = 0.0
    telegram_seconds: float = 0.0


_current_timings: contextvars.ContextVar[UpdateTimings | None] = contextvars.ContextVar(
    "bot_update_timings", default=None
)


def timing_enabled() -> bool:
    return _enabled


def record_telegram_time(seconds: float) -> None:
    timings = _current_timings.get()
    if timings is not None:
        timings.telegram_seconds += max(0.0, seconds)


if _enabled:
    @event.listens_for(Engine, "before_cursor_execute")
    def _before_sql(conn, cursor, statement, parameters, context, executemany) -> None:
        timings = _current_timings.get()
        if timings is not None:
            conn.info.setdefault("_bot_sql_timing_stack", []).append(time.perf_counter())

    @event.listens_for(Engine, "after_cursor_execute")
    def _after_sql(conn, cursor, statement, parameters, context, executemany) -> None:
        stack = conn.info.get("_bot_sql_timing_stack")
        if stack:
            record = _current_timings.get()
            elapsed = time.perf_counter() - stack.pop()
            if record is not None:
                record.database_seconds += elapsed
                if elapsed >= _slow_sql_threshold_seconds:
                    logger.warning(
                        "SLOW_SQL elapsed_ms=%.2f executemany=%s statement=%s",
                        elapsed * 1000,
                        executemany,
                        _safe_sql_preview(statement),
                    )

    @event.listens_for(Engine, "handle_error")
    def _failed_sql(context) -> None:
        connection = context.connection
        if connection is None:
            return
        stack = connection.info.get("_bot_sql_timing_stack")
        if stack:
            elapsed = time.perf_counter() - stack.pop()
            record = _current_timings.get()
            if record is not None:
                record.database_seconds += elapsed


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

