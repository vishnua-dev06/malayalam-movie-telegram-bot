"""User service — upsert users on interaction, track activity, block/unblock."""

from __future__ import annotations

from aiogram.types import User as TelegramUser
from sqlalchemy import select, update

from app.core.logging import get_logger
from app.database.base import utcnow
from app.database.connection import get_session_factory
from app.database.models import User

logger = get_logger(__name__)


async def upsert_user(telegram_user: TelegramUser) -> User:
    """Create or update the local user record for a Telegram user."""
    factory = get_session_factory()
    async with factory() as session:
        result = await session.execute(
            select(User).where(User.telegram_id == telegram_user.id)
        )
        user = result.scalar_one_or_none()

        if user is None:
            user = User(
                telegram_id=telegram_user.id,
                username=telegram_user.username,
                first_name=telegram_user.first_name,
                last_name=telegram_user.last_name,
                last_active_at=utcnow(),
            )
            session.add(user)
            logger.info("New user registered: telegram_id=%s", telegram_user.id)
        else:
            user.username = telegram_user.username
            user.first_name = telegram_user.first_name
            user.last_name = telegram_user.last_name
            user.last_active_at = utcnow()
            # A cutover marks prior users inactive for broadcast safety. A fresh
            # interaction on the currently active bot re-enables delivery.
            user.is_blocked = False

        # expire_on_commit is disabled and the only caller ignores the result,
        # so the extra SELECT from refresh() is unnecessary on every /start.
        await session.commit()
        return user


async def touch_known_user(telegram_user: TelegramUser) -> None:
    """Update a recently persisted user's fields without a preceding SELECT.

    Block state is never cached: every interaction still clears a persisted
    broadcast block, preserving the existing /start reactivation behavior.
    """
    factory = get_session_factory()
    async with factory() as session:
        result = await session.execute(
            update(User)
            .where(User.telegram_id == telegram_user.id)
            .values(
                username=telegram_user.username,
                first_name=telegram_user.first_name,
                last_name=telegram_user.last_name,
                last_active_at=utcnow(),
                is_blocked=False,
            )
            .execution_options(synchronize_session=False)
        )
        await session.commit()
        if result.rowcount == 0:
            await upsert_user(telegram_user)


async def is_blocked(telegram_id: int) -> bool:
    factory = get_session_factory()
    async with factory() as session:
        result = await session.execute(
            select(User.is_blocked).where(User.telegram_id == telegram_id)
        )
        return bool(result.scalar_one_or_none())
