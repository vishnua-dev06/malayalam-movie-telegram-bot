"""Startup notifications for bot operators."""

from __future__ import annotations

from aiogram import Bot

from app.core.logging import get_logger
from app.database.connection import get_session
from app.services import admin_service

logger = get_logger(__name__)


async def notify_admins_bot_restarted(bot: Bot) -> None:
    """Notify each active admin after the bot has authenticated and DB is ready."""
    try:
        async with get_session() as session:
            admins = await admin_service.list_admins(session, include_inactive=False)
    except Exception:
        logger.exception("Could not load active admins for startup notification")
        return

    for admin in admins:
        try:
            await bot.send_message(
                chat_id=admin.telegram_id,
                text="✅ <b>Bot restarted</b>\nThe bot is back online.",
            )
        except Exception as exc:
            logger.warning(
                "Could not send startup notification to an admin: %s", type(exc).__name__
            )
