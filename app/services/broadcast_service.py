"""Durable, restartable broadcast campaign operations."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import case, func, insert, literal, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.database.models.broadcast import BroadcastJob, BroadcastRecipient
from app.database.models.bot_instance import BotInstance
from app.database.models.user import User

BROADCAST_ACTIVE_SLOT = 1
BROADCAST_RECIPIENT_BATCH_SIZE = 5
BROADCAST_RECIPIENT_LEASE = timedelta(minutes=5)


async def create_broadcast_draft(
    session: AsyncSession,
    *,
    created_by: int,
    message_text: str,
    skip_count: int = 0,
    source_chat_id: int | None = None,
    source_message_id: int | None = None,
) -> str:
    job_id = str(uuid.uuid4())
    session.add(
        BroadcastJob(
            job_id=job_id,
            message_text=message_text,
            created_by=created_by,
            skip_count=max(0, skip_count),
            source_chat_id=source_chat_id,
            source_message_id=source_message_id,
            status="DRAFT",
        )
    )
    await session.flush()
    return job_id


async def confirm_broadcast(session: AsyncSession, job_id: str) -> tuple[bool, str, int]:
    job = (await session.execute(
        select(BroadcastJob).where(BroadcastJob.job_id == job_id).with_for_update()
    )).scalar_one_or_none()
    if job is None or job.status != "DRAFT":
        return False, "This broadcast preview has expired.", 0

    active = await session.scalar(
        select(BroadcastJob.job_id).where(
            BroadcastJob.active_slot == BROADCAST_ACTIVE_SLOT
        ).limit(1)
    )
    if active is not None:
        return False, "Another broadcast is already running or paused.", 0

    eligible_users = select(User.telegram_id).where(User.is_blocked.is_(False))
    active_clone_start = await session.scalar(
        select(BotInstance.last_started_at).where(
            BotInstance.is_main_bot.is_(False),
            BotInstance.is_active.is_(True),
        ).limit(1)
    )
    if active_clone_start is not None:
        eligible_users = eligible_users.where(User.last_active_at >= active_clone_start)
    elif get_settings().BOT_ROLE == "controller":
        return False, "Activate the public clone before starting a broadcast.", 0
    ranked_users = select(
        User.telegram_id.label("telegram_id"),
        func.row_number().over(order_by=User.telegram_id).label("position"),
    ).where(User.telegram_id.in_(eligible_users)).subquery()
    recipient_query = select(
        literal(job_id),
        ranked_users.c.telegram_id,
        case(
            (ranked_users.c.position <= max(0, job.skip_count), literal("SKIPPED")),
            else_=literal("PENDING"),
        ),
    ).order_by(ranked_users.c.telegram_id)
    await session.execute(
        insert(BroadcastRecipient).from_select(
            ["job_id", "telegram_id", "status"], recipient_query
        )
    )
    total = int(await session.scalar(
        select(func.count()).select_from(BroadcastRecipient).where(
            BroadcastRecipient.job_id == job_id
        )
    ) or 0)
    job.status = "RUNNING"
    job.active_slot = BROADCAST_ACTIVE_SLOT
    job.started_at = datetime.now(timezone.utc)
    await session.flush()
    return True, "Broadcast queued.", total


async def get_broadcast_source(
    session: AsyncSession, job_id: str
) -> tuple[int, int] | None:
    job = (await session.execute(
        select(BroadcastJob).where(BroadcastJob.job_id == job_id)
    )).scalar_one_or_none()
    if job is None or job.source_chat_id is None or job.source_message_id is None:
        return None
    return job.source_chat_id, job.source_message_id


async def cancel_broadcast_draft(session: AsyncSession, job_id: str) -> bool:
    job = (await session.execute(
        select(BroadcastJob).where(BroadcastJob.job_id == job_id).with_for_update()
    )).scalar_one_or_none()
    if job is None or job.status != "DRAFT":
        return False
    job.status = "CANCELLED"
    job.finished_at = datetime.now(timezone.utc)
    return True


async def set_broadcast_state(session: AsyncSession, target: str) -> tuple[bool, str, str | None]:
    job = (await session.execute(
        select(BroadcastJob)
        .where(BroadcastJob.active_slot == BROADCAST_ACTIVE_SLOT)
        .with_for_update()
    )).scalar_one_or_none()
    if job is None:
        return False, "There is no active broadcast.", None

    if target == "PAUSED":
        if job.status != "RUNNING":
            return False, "The broadcast is not running.", job.job_id
        job.status = "PAUSED"
        return True, "Broadcast paused.", job.job_id
    if target == "RUNNING":
        if job.status != "PAUSED":
            return False, "The broadcast is not paused.", job.job_id
        job.status = "RUNNING"
        return True, "Broadcast resumed.", job.job_id
    if target == "CANCELLED":
        if job.status not in {"RUNNING", "PAUSED"}:
            return False, "The broadcast cannot be cancelled in its current state.", job.job_id
        job.status = "CANCELLED"
        job.active_slot = None
        job.finished_at = datetime.now(timezone.utc)
        await session.execute(
            update(BroadcastRecipient)
            .where(
                BroadcastRecipient.job_id == job.job_id,
                BroadcastRecipient.status == "PENDING",
            )
            .values(status="SKIPPED")
        )
        return True, "Broadcast cancelled. Current in-flight sends may finish.", job.job_id
    return False, "Invalid broadcast state.", job.job_id


async def skip_pending_recipients(session: AsyncSession, count: int) -> tuple[bool, str, int]:
    if count < 1:
        return False, "Skip count must be at least 1.", 0
    if count > 100_000:
        return False, "Skip at most 100000 recipients per command.", 0
    job = (await session.execute(
        select(BroadcastJob)
        .where(
            BroadcastJob.active_slot == BROADCAST_ACTIVE_SLOT,
            BroadcastJob.status == "PAUSED",
        )
        .with_for_update()
    )).scalar_one_or_none()
    if job is None:
        return False, "Pause the active broadcast before skipping recipients.", 0

    recipients = (await session.execute(
        select(BroadcastRecipient.telegram_id)
        .where(
            BroadcastRecipient.job_id == job.job_id,
            BroadcastRecipient.status == "PENDING",
        )
        .order_by(BroadcastRecipient.telegram_id)
        .limit(count)
        .with_for_update(skip_locked=True)
    )).scalars().all()
    if recipients:
        await session.execute(
            update(BroadcastRecipient)
            .where(
                BroadcastRecipient.job_id == job.job_id,
                BroadcastRecipient.telegram_id.in_(recipients),
                BroadcastRecipient.status == "PENDING",
            )
            .values(status="SKIPPED")
        )
    return True, f"Skipped {len(recipients)} pending recipient(s).", len(recipients)


async def get_broadcast_status(session: AsyncSession) -> dict[str, Any] | None:
    job = await get_active_broadcast(session)
    if job is None:
        job = (await session.execute(
            select(BroadcastJob).order_by(BroadcastJob.created_at.desc()).limit(1)
        )).scalar_one_or_none()
    if job is None:
        return None
    rows = (await session.execute(
        select(BroadcastRecipient.status, func.count())
        .where(BroadcastRecipient.job_id == job.job_id)
        .group_by(BroadcastRecipient.status)
    )).all()
    counts = {str(state): int(count) for state, count in rows}
    return {
        "job_id": job.job_id,
        "status": job.status,
        "started_at": job.started_at,
        "total": sum(counts.values()),
        "sent": counts.get("SENT", 0),
        "pending": counts.get("PENDING", 0),
        "processing": counts.get("PROCESSING", 0),
        "blocked": counts.get("BLOCKED", 0),
        "failed": counts.get("FAILED", 0),
        "skipped": counts.get("SKIPPED", 0),
    }


async def recover_stale_broadcast_recipients(session: AsyncSession) -> int:
    cutoff = datetime.now(timezone.utc) - BROADCAST_RECIPIENT_LEASE
    result = await session.execute(
        update(BroadcastRecipient)
        .where(
            BroadcastRecipient.status == "PROCESSING",
            BroadcastRecipient.claimed_at <= cutoff,
            BroadcastRecipient.job_id.in_(
                select(BroadcastJob.job_id).where(
                    BroadcastJob.active_slot == BROADCAST_ACTIVE_SLOT,
                    BroadcastJob.status == "RUNNING",
                )
            ),
        )
        .values(status="PENDING", claimed_at=None)
    )
    return result.rowcount or 0


async def claim_broadcast_batch(
    session: AsyncSession, job_id: str, limit: int = BROADCAST_RECIPIENT_BATCH_SIZE
) -> list[int]:
    rows = (await session.execute(
        select(BroadcastRecipient)
        .join(BroadcastJob, BroadcastJob.job_id == BroadcastRecipient.job_id)
        .where(
            BroadcastRecipient.job_id == job_id,
            BroadcastRecipient.status == "PENDING",
            BroadcastJob.status == "RUNNING",
            BroadcastJob.active_slot == BROADCAST_ACTIVE_SLOT,
        )
        .order_by(BroadcastRecipient.telegram_id)
        .limit(max(1, limit))
        .with_for_update(skip_locked=True)
    )).scalars().all()
    now = datetime.now(timezone.utc)
    for recipient in rows:
        recipient.status = "PROCESSING"
        recipient.claimed_at = now
        recipient.attempts += 1
    return [row.telegram_id for row in rows]


async def get_active_broadcast(session: AsyncSession) -> BroadcastJob | None:
    return (await session.execute(
        select(BroadcastJob).where(BroadcastJob.active_slot == BROADCAST_ACTIVE_SLOT)
    )).scalar_one_or_none()


async def set_broadcast_recipient_result(
    session: AsyncSession,
    job_id: str,
    telegram_id: int,
    status: str,
    error: str | None = None,
) -> bool:
    values: dict[str, Any] = {
        "status": status,
        "claimed_at": None,
        "error": error[:1000] if error else None,
    }
    if status == "SENT":
        values["sent_at"] = datetime.now(timezone.utc)
    result = await session.execute(
        update(BroadcastRecipient)
        .where(
            BroadcastRecipient.job_id == job_id,
            BroadcastRecipient.telegram_id == telegram_id,
            BroadcastRecipient.status == "PROCESSING",
        )
        .values(**values)
    )
    return result.rowcount == 1


async def release_broadcast_recipients(
    session: AsyncSession, job_id: str, telegram_ids: list[int]
) -> int:
    if not telegram_ids:
        return 0
    result = await session.execute(
        update(BroadcastRecipient)
        .where(
            BroadcastRecipient.job_id == job_id,
            BroadcastRecipient.telegram_id.in_(telegram_ids),
            BroadcastRecipient.status == "PROCESSING",
        )
        .values(status="PENDING", claimed_at=None)
    )
    return result.rowcount or 0


async def finish_broadcast_if_drained(session: AsyncSession, job_id: str) -> bool:
    job = (await session.execute(
        select(BroadcastJob)
        .where(
            BroadcastJob.job_id == job_id,
            BroadcastJob.active_slot == BROADCAST_ACTIVE_SLOT,
            BroadcastJob.status == "RUNNING",
        )
        .with_for_update()
    )).scalar_one_or_none()
    if job is None:
        return False
    pending = await session.scalar(
        select(func.count()).select_from(BroadcastRecipient).where(
            BroadcastRecipient.job_id == job_id,
            BroadcastRecipient.status.in_(("PENDING", "PROCESSING")),
        )
    )
    if pending:
        return False
    job.status = "COMPLETED"
    job.active_slot = None
    job.finished_at = datetime.now(timezone.utc)
    return True
