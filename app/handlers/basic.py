"""Basic handlers — /health only.

/start is handled by Phase 2 menu.py.
Main menu text handlers are in menu.py.
"""

from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from app.core.config import get_settings
from app.core.logging import get_logger
from app.services.health_service import get_health_report

logger = get_logger(__name__)
router = Router(name="basic")


@router.message(Command("health"))
async def cmd_health(message: Message) -> None:
    settings = get_settings()
    report = await get_health_report(environment=settings.ENVIRONMENT)
    status = "✅ healthy" if report.healthy else "❌ degraded"
    db = "connected" if report.database_ok else "UNREACHABLE"
    await message.answer(f"<b>Status:</b> {status}\n<b>Database:</b> {db}")
