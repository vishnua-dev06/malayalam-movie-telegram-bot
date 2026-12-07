"""Bounded periodic Bot API and MongoDB keep-alives."""

from __future__ import annotations

import asyncio

from aiogram import Bot

from app.core.logging import get_logger
from app.database.connection import get_client

logger = get_logger(__name__)


async def _telegram_ping(bot: Bot) -> None:
    try:
        await asyncio.wait_for(bot.get_me(), timeout=10.0)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug("Telegram keep-alive failed (%s)", type(exc).__name__)


async def _database_ping() -> None:
    try:
        await asyncio.wait_for(get_client().admin.command("ping"), timeout=10.0)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug("MongoDB keep-alive failed (%s)", type(exc).__name__)


async def run_connection_keepalive(
    bot: Bot,
    engine=None,
    stop: asyncio.Event | None = None,
    *,
    telegram_interval: float = 30.0,
    database_interval: float = 45.0,
) -> None:
    """Keep the Telegram session and shared MongoDB client responsive."""
    stop = stop or asyncio.Event()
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
            checks.append(_database_ping())
        if checks:
            await asyncio.gather(*checks)
        if due_telegram:
            next_telegram = loop.time() + telegram_interval
        if due_database:
            next_database = loop.time() + database_interval
