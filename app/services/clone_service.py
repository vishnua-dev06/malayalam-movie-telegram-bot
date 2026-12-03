"""Persistence and safe cutover for managed public clone bots.

Only one public clone is active at a time. That keeps the existing user/job
tables single-tenant and prevents two bot processes from sending the same
continuation or broadcast. Clone traffic runs in a separate OS process.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models.bot_instance import BotInstance
from app.database.models.broadcast import BroadcastJob
from app.database.models.fsub import FSubContinuationJob, FSubPendingRequest, FSubOutbox
from app.utils.crypto import encrypt_token


async def register_clone_token(
    session: AsyncSession,
    *,
    bot_id: int,
    username: str | None,
    display_name: str | None,
    token: str,
    created_by_admin_id: int,
    encryption_key: str,
) -> tuple[BotInstance, bool]:
    """Encrypt and persist a clone token; never store plaintext."""
    row = (await session.execute(
        select(BotInstance).where(
            BotInstance.bot_id == bot_id,
            BotInstance.is_main_bot.is_(False),
        ).with_for_update()
    )).scalar_one_or_none()
    created = row is None
    if row is None:
        row = BotInstance(
            bot_token_encrypted=encrypt_token(token, encryption_key),
            bot_id=bot_id,
            bot_username=(username or "").lstrip("@") or None,
            display_name=display_name,
            is_main_bot=False,
            is_active=False,
            created_by=created_by_admin_id,
        )
        session.add(row)
    else:
        row.bot_token_encrypted = encrypt_token(token, encryption_key)
        row.bot_username = (username or "").lstrip("@") or None
        row.display_name = display_name
        row.is_active = False
    await session.flush()
    return row, created


async def list_clones(session: AsyncSession) -> list[BotInstance]:
    return list((await session.execute(
        select(BotInstance)
        .where(BotInstance.is_main_bot.is_(False))
        .order_by(BotInstance.id.asc())
    )).scalars().all())


async def find_clone_by_username(
    session: AsyncSession, username: str
) -> BotInstance | None:
    normalized = username.strip().lstrip("@").lower()
    if not normalized:
        return None
    rows = await list_clones(session)
    return next(
        (row for row in rows if (row.bot_username or "").lower() == normalized),
        None,
    )


async def activate_clone(session: AsyncSession, clone_id: int) -> tuple[bool, str]:
    """Switch the sole public slot and retire state tied to the previous bot.

    The supervisor stops the old process before starting the new one. Broadcast
    eligibility uses the activation timestamp instead of rewriting every user.
    """
    # Lock all clone records in a stable order so two concurrent activation
    # commands cannot race the one-active-clone database constraint.
    clones = list((await session.execute(
        select(BotInstance)
        .where(BotInstance.is_main_bot.is_(False))
        .order_by(BotInstance.id)
        .with_for_update()
    )).scalars().all())
    target = next((row for row in clones if row.id == clone_id), None)
    if target is None:
        return False, "Clone not found."
    if target.is_active:
        return True, f"@{target.bot_username or target.display_name} is already active."

    now = datetime.now(timezone.utc)
    # Stop an old campaign from being resumed by a different Telegram bot.
    jobs = (await session.execute(
        select(BroadcastJob).where(
            BroadcastJob.active_slot == 1,
            BroadcastJob.status.in_(("RUNNING", "PAUSED")),
        ).with_for_update()
    )).scalars().all()
    for job in jobs:
        # Marking the job cancelled makes its recipient snapshot inert without
        # rewriting a potentially large number of recipient rows.
        job.status = "CANCELLED"
        job.active_slot = None
        job.finished_at = now

    # A new bot identity must not resume old join prompts or queued replies.
    await session.execute(
        update(FSubContinuationJob)
        .where(FSubContinuationJob.state.in_(("READY", "PROCESSING")))
        .values(state="FAILED", claimed_at=None)
    )
    await session.execute(
        update(FSubOutbox)
        .where(FSubOutbox.state == "PENDING")
        .values(state="FAILED", success=False)
    )
    await session.execute(
        update(FSubPendingRequest)
        .where(FSubPendingRequest.completed_at.is_(None))
        .values(state="EXPIRED", completed_at=now)
    )

    # Deactivate first so the partial unique index cannot see two active clones.
    await session.execute(
        update(BotInstance)
        .where(BotInstance.is_main_bot.is_(False), BotInstance.is_active.is_(True))
        .values(is_active=False)
    )
    target.is_active = True
    target.last_started_at = now
    await session.flush()
    return True, f"@{target.bot_username or target.display_name} is active. Users should press Start on it."


async def deactivate_active_clone(session: AsyncSession) -> tuple[bool, str]:
    active = (await session.execute(
        select(BotInstance).where(
            BotInstance.is_main_bot.is_(False),
            BotInstance.is_active.is_(True),
        ).with_for_update()
    )).scalar_one_or_none()
    if active is None:
        return False, "There is no active public clone."
    active.is_active = False
    await session.flush()
    return True, f"@{active.bot_username or active.display_name} has been stopped."


def active_clone_dict(row: BotInstance) -> dict[str, Any]:
    return {
        "id": row.id,
        "bot_id": row.bot_id,
        "username": row.bot_username,
        "display_name": row.display_name,
        "token_encrypted": row.bot_token_encrypted,
        "active": row.is_active,
    }
