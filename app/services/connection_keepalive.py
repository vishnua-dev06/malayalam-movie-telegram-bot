"""Bounded periodic Bot API and PostgreSQL keep-alives."""

from __future__ import annotations

import asyncio

from aiogram import Bot
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.logging import get_logger

logger = get_logger(__name__)


async def _telegram_ping(bot: Bot) -> None:
    try:
        await asyncio.wait_for(bot.get_me(), timeout=10.0)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug("Telegram keep-alive failed (%s)", type(exc).__name__)


async def _database_ping(engine: AsyncEngine) -> None:
    async def _execute() -> None:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))

    try:
        await asyncio.wait_for(_execute(), timeout=10.0)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug("Database keep-alive failed (%s)", type(exc).__name__)


async def run_connection_keepalive(
    bot: Bot,
    engine: AsyncEngine,
    stop: asyncio.Event,
    *,
    telegram_interval: float = 30.0,
    database_interval: float = 45.0,
) -> None:
    """Keep one pooled connection and the existing HTTPS session warm.

    The single loop owns no child tasks and exits promptly when ``stop`` is set.
    Each ping has a finite timeout and failures do not stop later keep-alives.
    """
    loop = asyncio.get_running_loop()
    next_telegram = loop.time() + telegram_interval
    next_database = loop.time() + database_interval
    while not stop.is_set():
        timeout = max(0.0, min(next_telegram, next_database) - loop.time())
        try:
            await asyncio.wait_for(stop.wait(), timeout=timeout)
            return
        except TimeoutError:
            pass

        now = loop.time()
        due_telegram = now >= next_telegram
        due_database = now >= next_database
        checks = []
        if due_telegram:
            checks.append(_telegram_ping(bot))
        if due_database:
            checks.append(_database_ping(engine))
        if checks:
            # At most two bounded pings are active; gather them so shutdown is
            # not delayed by their individual timeout windows in sequence.
            await asyncio.gather(*checks)
        if due_telegram:
            next_telegram = loop.time() + telegram_interval
        if due_database:
            next_database = loop.time() + database_interval

