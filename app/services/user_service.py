"""MongoDB user upserts and activity state."""

from __future__ import annotations

from aiogram.types import User as TelegramUser
from pymongo import ReturnDocument

from app.core.logging import get_logger
from app.database.base import utcnow
from app.database.connection import get_database
from app.database.models import User

logger = get_logger(__name__)


def _as_user(document: dict) -> User:
    values = dict(document)
    values.setdefault("id", values.get("_id"))
    values.pop("_id", None)
    return User(**values)


async def upsert_user(telegram_user: TelegramUser) -> User:
    """Atomically create or refresh a Telegram user record."""
    now = utcnow()
    result = await get_database().users.find_one_and_update(
        {"telegram_id": telegram_user.id},
        {
            "$set": {
                "username": telegram_user.username,
                "first_name": telegram_user.first_name,
                "last_name": telegram_user.last_name,
                "last_active_at": now,
                "is_blocked": False,
                "updated_at": now,
            },
            "$setOnInsert": {"telegram_id": telegram_user.id, "joined_at": now, "created_at": now},
        },
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    if result is None:
        raise RuntimeError("MongoDB user upsert returned no document")
    if result.get("joined_at") == now:
        logger.info("New user registered: telegram_id=%s", telegram_user.id)
    return _as_user(result)


async def touch_known_user(telegram_user: TelegramUser) -> None:
    """Refresh user fields with one atomic update, inserting when absent."""
    now = utcnow()
    await get_database().users.update_one(
        {"telegram_id": telegram_user.id},
        {
            "$set": {
                "username": telegram_user.username,
                "first_name": telegram_user.first_name,
                "last_name": telegram_user.last_name,
                "last_active_at": now,
                "is_blocked": False,
                "updated_at": now,
            },
            "$setOnInsert": {"telegram_id": telegram_user.id, "joined_at": now, "created_at": now},
        },
        upsert=True,
    )


async def is_blocked(telegram_id: int) -> bool:
    """Read only the block flag for a known Telegram user."""
    result = await get_database().users.find_one(
        {"telegram_id": telegram_id}, {"_id": 0, "is_blocked": 1}
    )
    return bool(result and result.get("is_blocked", False))
