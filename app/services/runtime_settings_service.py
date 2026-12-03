"""Database-backed mutable settings used by admin runtime commands."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models.settings import Setting

LOG_CHANNEL_KEY = "admin_log_channel_id"
DELIVERY_CAPTION_KEY = "delivery_caption"
END_CAPTION_KEY = "delivery_end_caption"


async def load_runtime_overrides(session: AsyncSession) -> dict[str, str]:
    rows = (await session.execute(
        select(Setting).where(
            Setting.key.in_((LOG_CHANNEL_KEY, DELIVERY_CAPTION_KEY, END_CAPTION_KEY))
        )
    )).scalars().all()
    return {row.key: row.value or "" for row in rows}


async def save_runtime_setting(
    session: AsyncSession,
    *,
    key: str,
    value: str,
    description: str,
    updated_by: int,
) -> None:
    row = (await session.execute(
        select(Setting).where(Setting.key == key).with_for_update()
    )).scalar_one_or_none()
    if row is None:
        session.add(Setting(
            key=key,
            value=value,
            description=description,
            updated_by=updated_by,
        ))
    else:
        row.value = value
        row.description = description
        row.updated_by = updated_by
