"""Basic handlers — health and database-free latency commands.

/start is handled by Phase 2 menu.py.
Main menu text handlers are in menu.py.
"""

from __future__ import annotations

import time
from collections import OrderedDict

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from app.core.config import get_settings
from app.core.logging import get_logger
from app.services.health_service import get_health_report

logger = get_logger(__name__)
router = Router(name="basic")
ping_router = Router(name="ping")
_PROCESS_STARTED_AT = time.monotonic()
_PING_COOLDOWN_SECONDS = 3.0
_PING_COOLDOWN_MAX_USERS = 4096
_PING_COOLDOWNS: OrderedDict[int, float] = OrderedDict()


@router.message(Command("health"))
async def cmd_health(message: Message) -> None:
    settings = get_settings()
    report = await get_health_report(environment=settings.ENVIRONMENT)
    status = "✅ healthy" if report.healthy else "❌ degraded"
    db = "connected" if report.database_ok else "UNREACHABLE"
    await message.answer(f"<b>Status:</b> {status}\n<b>Database:</b> {db}")


def _format_uptime(seconds: float) -> str:
    total = max(0, int(seconds))
    days, remainder = divmod(total, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, secs = divmod(remainder, 60)
    if days:
        return f"{days}d {hours}h {minutes}m"
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


@ping_router.message(Command("ping"))
async def cmd_ping(message: Message) -> None:
    """Show bot-server Telegram send latency without touching the database."""
    handler_started = time.perf_counter()
    user = message.from_user
    if user is None:
        return
    now = time.monotonic()
    last_ping = _PING_COOLDOWNS.get(user.id)
    if last_ping is not None and now - last_ping < _PING_COOLDOWN_SECONDS:
        return

    cutoff = now - 60.0
    for cached_user, cached_time in tuple(_PING_COOLDOWNS.items()):
        if cached_time <= cutoff:
            _PING_COOLDOWNS.pop(cached_user, None)
    if user.id not in _PING_COOLDOWNS and len(_PING_COOLDOWNS) >= _PING_COOLDOWN_MAX_USERS:
        _PING_COOLDOWNS.popitem(last=False)
    _PING_COOLDOWNS[user.id] = now
    _PING_COOLDOWNS.move_to_end(user.id)

    bot_side_ms = (time.perf_counter() - handler_started) * 1000
    send_started = time.perf_counter()
    sent = await message.answer("Pinging…")
    telegram_send_ms = (time.perf_counter() - send_started) * 1000
    is_clone = bool(getattr(getattr(message, "bot", None), "_public_clone", False))
    role = "public clone" if is_clone else get_settings().BOT_ROLE
    report = (
        "🏓 <b>Pong</b>\n"
        f"Telegram send round trip (bot server): <b>{telegram_send_ms:.1f} ms</b>\n"
        f"Bot-side handling before send: <b>{bot_side_ms:.1f} ms</b>\n"
        f"Process uptime: <b>{_format_uptime(time.monotonic() - _PROCESS_STARTED_AT)}</b>\n"
        f"Answered by: <b>{role}</b>\n\n"
        "This is the bot server’s round trip to Telegram, not your own connection ping."
    )
    try:
        await sent.edit_text(report)
    except Exception as exc:
        logger.debug("Could not edit /ping response (%s)", type(exc).__name__)
