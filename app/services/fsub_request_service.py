"""Persistent request-to-join FSub session tracking."""
from __future__ import annotations
import asyncio
import json
import uuid
from dataclasses import dataclass
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Any
from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from sqlalchemy import case, delete, func, not_, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.logging import get_logger
from app.database.models.fsub import FSubContinuationJob, FSubOutbox, FSubPendingRequest, UserFSubStatus

logger = get_logger(__name__)
PENDING_REQUEST_EXPIRY_MINUTES = 15

def utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def _upsert_user_fsub_status(
    session: AsyncSession,
    telegram_id: int,
    channel_id: int,
    session_id: str,
    status: str,
    now: datetime,
) -> None:
    """Write per-user/channel status safely when bot processes race."""
    values = {
        "telegram_id": telegram_id,
        "channel_id": channel_id,
        "session_id": session_id,
        "status": status,
        "updated_at": now,
    }
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        statement = pg_insert(UserFSubStatus).values(**values)
    elif dialect == "sqlite":
        statement = sqlite_insert(UserFSubStatus).values(**values)
    else:
        raise RuntimeError(f"Unsupported database dialect for FSub status upsert: {dialect}")
    statement = statement.on_conflict_do_update(
        index_elements=[UserFSubStatus.telegram_id, UserFSubStatus.channel_id],
        set_={
            "session_id": statement.excluded.session_id,
            "status": statement.excluded.status,
            "updated_at": statement.excluded.updated_at,
        },
    )
    await session.execute(statement)


@dataclass(frozen=True)
class FSubRequestState:
    telegram_id: int
    requested_channels: set[int]
    pending_message_ids: dict[int, int] | None = None

async def store_original_request(session: AsyncSession, telegram_id: int, session_id: str, request_data: dict[str, Any],
                                 *, commit: bool = True) -> bool:
    """Persist session metadata in the channel_id=0 sentinel row."""
    now = utcnow()
    cutoff = now + timedelta(minutes=PENDING_REQUEST_EXPIRY_MINUTES)
    payload = json.dumps(request_data, ensure_ascii=False)
    row = (await session.execute(select(FSubPendingRequest).where(
        FSubPendingRequest.telegram_id == telegram_id,
        FSubPendingRequest.channel_id == 0,
        FSubPendingRequest.session_id == session_id,
    ))).scalar_one_or_none()
    if row is None:
        session.add(FSubPendingRequest(telegram_id=telegram_id, channel_id=0, session_id=session_id,
            state="PENDING", pending_at=now, original_request=payload, expires_at=cutoff))
    else:
        row.original_request = payload
        row.pending_at = now
        row.expires_at = cutoff
        row.completed_at = None
        row.state = "PENDING"
    if commit:
        await session.commit()
    return True

async def ensure_pending_request(session: AsyncSession, bot: Bot, telegram_id: int, channel_id: int,
                                state_data: dict[str, Any], session_id: str, *, commit: bool = True) -> bool:
    """Create/update a channel requirement and persist its prompt message ID."""
    now = utcnow()
    req_msg_id = state_data.get("fsub_request_message_id")
    res = await session.execute(select(FSubPendingRequest).where(
        FSubPendingRequest.telegram_id == telegram_id,
        FSubPendingRequest.channel_id == channel_id,
        FSubPendingRequest.session_id == session_id,
    ))
    row = res.scalar_one_or_none()
    if row is None:
        row = FSubPendingRequest(telegram_id=telegram_id, channel_id=channel_id,
            session_id=session_id, state="PENDING", pending_at=now,
            request_message_id=req_msg_id, expires_at=now + timedelta(minutes=PENDING_REQUEST_EXPIRY_MINUTES))
        session.add(row)
    else:
        if row.state != "CONFIRMED":
            row.state = "PENDING"
        row.pending_at = now
        if req_msg_id is not None:
            row.request_message_id = req_msg_id
        row.expires_at = now + timedelta(minutes=PENDING_REQUEST_EXPIRY_MINUTES)
    # The status table is legacy keyed by user/channel; upsert atomically so
    # simultaneous prompts from separate bot processes cannot violate its PK.
    await _upsert_user_fsub_status(
        session, telegram_id, channel_id, session_id, "PENDING", now
    )
    if commit:
        await session.commit()
    return True

async def confirm_join_request(session: AsyncSession, telegram_id: int, channel_id: int,
                              state_data: dict[str, Any], session_id: str, *, commit: bool = True) -> bool:
    """Idempotently confirm a matching unexpired requirement."""
    now = utcnow()
    stmt = update(FSubPendingRequest).where(
        FSubPendingRequest.telegram_id == telegram_id,
        FSubPendingRequest.channel_id == channel_id,
        FSubPendingRequest.session_id == session_id,
        FSubPendingRequest.state == "PENDING",
        FSubPendingRequest.completed_at.is_(None),
        FSubPendingRequest.expires_at > now,
    ).values(state="CONFIRMED", pending_at=now).returning(FSubPendingRequest.id)
    result = await session.execute(stmt)
    changed = result.scalar_one_or_none() is not None
    if changed:
        await _upsert_user_fsub_status(
            session, telegram_id, channel_id, session_id, "CONFIRMED", now
        )
        if commit:
            await session.commit()
    else:
        await session.rollback()
    return changed

async def get_user_fsub_state(session: AsyncSession, telegram_id: int, session_id: str) -> FSubRequestState:
    rows = (await session.execute(select(FSubPendingRequest).where(
        FSubPendingRequest.telegram_id == telegram_id,
        FSubPendingRequest.session_id == session_id,
        FSubPendingRequest.channel_id != 0,
        FSubPendingRequest.state == "CONFIRMED",
    ))).scalars().all()
    return FSubRequestState(telegram_id, {r.channel_id for r in rows},
        {r.channel_id: r.request_message_id for r in rows if r.request_message_id})

async def cleanup_expired_requests(session: AsyncSession) -> int:
    cutoff = utcnow()
    result = await session.execute(delete(FSubPendingRequest).where(
        FSubPendingRequest.expires_at.is_not(None), FSubPendingRequest.expires_at <= cutoff,
        FSubPendingRequest.completed_at.is_(None)))
    await session.commit()
    return result.rowcount or 0

async def get_all_fsub_message_ids(session: AsyncSession, telegram_id: int, session_id: str) -> list[int]:
    rows = (await session.execute(select(FSubPendingRequest.request_message_id).where(
        FSubPendingRequest.telegram_id == telegram_id, FSubPendingRequest.session_id == session_id,
        FSubPendingRequest.request_message_id.is_not(None)))).all()
    return list(dict.fromkeys(int(r[0]) for r in rows if r[0] is not None))

async def delete_pending_prompts(bot: Bot, telegram_id: int, message_ids: list[int]) -> list[int]:
    """Delete prompt messages concurrently; return the ids that could not be deleted."""
    async def _delete(mid: int) -> bool:
        try:
            await bot.delete_message(chat_id=telegram_id, message_id=mid)
            return True
        except TelegramAPIError:
            logger.debug("Unable to delete FSub prompt %s for %s", mid, telegram_id)
            return False

    results = await asyncio.gather(*(_delete(mid) for mid in message_ids))
    return [mid for mid, ok in zip(message_ids, results) if not ok]

async def edit_pending_prompts(bot: Bot, telegram_id: int, message_ids: list[int], text: str) -> None:
    for mid in message_ids:
        try:
            await bot.edit_message_text(chat_id=telegram_id, message_id=mid, text=text, reply_markup=None)
        except TelegramAPIError:
            pass

async def get_active_session(session: AsyncSession, telegram_id: int) -> str | None:
    """Get the latest active session for a user. Only returns the most recent session_id to prevent
    old pending join requests from satisfying newer sessions when Telegram does not provide
    a session identifier to distinguish overlapping sessions for the same user/channel.

    Returns only the most recent session (by pending_at); if multiple sessions exist,
    older ones are ignored so that only the newest session's requirements can be fulfilled.
    """
    now = utcnow()
    rows = (await session.execute(select(FSubPendingRequest).where(
        FSubPendingRequest.telegram_id == telegram_id,
        FSubPendingRequest.channel_id == 0,
        FSubPendingRequest.completed_at.is_(None),
        FSubPendingRequest.expires_at > now,
    ).order_by(FSubPendingRequest.pending_at.desc()).limit(2))).scalars().all()
    if not rows:
        return None
    # Return only the most recent session; ignore older ones to prevent
    # old join requests from satisfying newer sessions.
    return rows[0].session_id


@dataclass(frozen=True)
class JoinProgress:
    """What to do after a join request or prompt was recorded for a session."""

    action: str  # "none" | "advance" | "complete"
    next_channel_id: int | None = None
    message_ids: tuple[int, ...] = ()
    job_created: bool = False


async def _mark_status_confirmed(session: AsyncSession, telegram_id: int, channel_id: int, session_id: str) -> None:
    """Record a join request for later access checks (kept per user and channel)."""
    now = utcnow()
    await _upsert_user_fsub_status(
        session, telegram_id, channel_id, session_id, "CONFIRMED", now
    )


async def create_fsub_session(session: AsyncSession, telegram_id: int, session_id: str,
                              request_data: dict[str, Any], channel_ids: list[int]) -> list[int]:
    """Persist a whole prompt session in ONE transaction.

    Older unfinished sessions of the same user are closed so only the newest
    prompt stays live. Their prompt message ids are returned so the caller can
    remove the stale buttons. Confirmed counts used by channel rotation are not
    touched: only ``completed_at`` is set on the superseded rows.
    """
    old_ids = [int(r[0]) for r in (await session.execute(select(FSubPendingRequest.request_message_id).where(
        FSubPendingRequest.telegram_id == telegram_id,
        FSubPendingRequest.session_id != session_id,
        FSubPendingRequest.completed_at.is_(None),
        FSubPendingRequest.request_message_id.is_not(None),
    ))).all() if r[0] is not None]
    await session.execute(update(FSubPendingRequest).where(
        FSubPendingRequest.telegram_id == telegram_id,
        FSubPendingRequest.session_id != session_id,
        FSubPendingRequest.completed_at.is_(None),
    ).values(completed_at=utcnow()))
    await store_original_request(session, telegram_id, session_id, request_data, commit=False)
    for channel_id in channel_ids:
        await ensure_pending_request(session, None, telegram_id, channel_id, {}, session_id, commit=False)  # type: ignore[arg-type]
    await session.commit()
    return list(dict.fromkeys(old_ids))


async def set_session_message_id(session: AsyncSession, telegram_id: int, session_id: str, message_id: int) -> None:
    """Remember which chat message carries this session's request button."""
    await session.execute(update(FSubPendingRequest).where(
        FSubPendingRequest.telegram_id == telegram_id,
        FSubPendingRequest.session_id == session_id,
        FSubPendingRequest.channel_id != 0,
    ).values(request_message_id=message_id))


async def reconcile_session(session: AsyncSession, telegram_id: int, session_id: str,
                            ordered_channel_ids: list[int]) -> JoinProgress:
    """Decide the next step for one session. Callers commit afterwards.

    The session's sentinel row is locked, so two join requests that arrive at
    nearly the same time are evaluated one after the other. Each sees the
    other's already-committed confirmation, and exactly one creates the job.
    """
    sentinel = (await session.execute(select(FSubPendingRequest).where(
        FSubPendingRequest.telegram_id == telegram_id, FSubPendingRequest.session_id == session_id,
        FSubPendingRequest.channel_id == 0, FSubPendingRequest.completed_at.is_(None),
    ).with_for_update())).scalar_one_or_none()
    if sentinel is None:
        return JoinProgress("none")
    rows = (await session.execute(select(FSubPendingRequest).where(
        FSubPendingRequest.telegram_id == telegram_id, FSubPendingRequest.session_id == session_id,
        FSubPendingRequest.channel_id != 0, FSubPendingRequest.completed_at.is_(None),
    ))).scalars().all()
    if not rows:
        return JoinProgress("none")
    message_ids = tuple(dict.fromkeys(int(r.request_message_id) for r in rows if r.request_message_id is not None))
    configured = set(ordered_channel_ids)
    # A channel that was removed or rotated out of the configuration is no longer required.
    pending = {r.channel_id for r in rows if r.state != "CONFIRMED" and (not configured or r.channel_id in configured)}
    if pending:
        order = {cid: i for i, cid in enumerate(ordered_channel_ids)}
        next_id = min(pending, key=lambda cid: order.get(cid, len(order)))
        return JoinProgress("advance", next_id, message_ids)
    existing = await session.scalar(select(FSubContinuationJob.job_id).where(
        FSubContinuationJob.telegram_id == telegram_id, FSubContinuationJob.session_id == session_id,
    ).limit(1))
    if existing is not None:
        return JoinProgress("complete", message_ids=message_ids)
    try:
        original_request = json.loads(sentinel.original_request) if sentinel.original_request else None
    except (TypeError, json.JSONDecodeError):
        original_request = None
    if not original_request:
        return JoinProgress("complete", message_ids=message_ids)
    await create_continuation_job(session, telegram_id, session_id, original_request,
                                  {r.channel_id for r in rows}, commit=False)
    return JoinProgress("complete", message_ids=message_ids, job_created=True)


async def register_join_request(
    session: AsyncSession, telegram_id: int, channel_id: int, ordered_channel_ids: list[int],
    *, on_confirmed: Callable[[AsyncSession], Awaitable[None]] | None = None,
) -> JoinProgress:
    """Record one join request and work out what happens next, without any network I/O.

    Phase 1 commits the confirmation, so it is visible to every other handler
    right away. Phase 2 re-reads the whole session under a row lock. Keeping
    Telegram calls out of both phases is what stops a quick second request
    from being evaluated before the first one is committed.
    """
    session_id = await get_active_session(session, telegram_id)
    if session_id is None:
        # No live prompt (expired, or the request beat its own prompt): keep
        # the request so the user's next message passes verification.
        await _mark_status_confirmed(session, telegram_id, channel_id, "direct")
        await session.commit()
        return JoinProgress("none")
    changed = await confirm_join_request(session, telegram_id, channel_id, {}, session_id, commit=False)
    await _mark_status_confirmed(session, telegram_id, channel_id, session_id)
    if changed and on_confirmed is not None:
        await on_confirmed(session)
    await session.commit()
    progress = await reconcile_session(session, telegram_id, session_id, ordered_channel_ids)
    await session.commit()
    return progress


async def create_continuation_job(session: AsyncSession, telegram_id: int, session_id: str,
                                 original_request: dict[str, Any], channel_ids: set[int],
                                 *, commit: bool = True) -> str:
    """Create a continuation job in the outbox for crash recovery.

    The transition to READY and creation of the continuation job must happen
    in the same database transaction. This atomically creates a job that can
    be claimed by a worker for processing the original request.
    """
    job_id = str(uuid.uuid4())
    channel_json = json.dumps(sorted(channel_ids))
    session.add(FSubContinuationJob(
        job_id=job_id,
        telegram_id=telegram_id,
        session_id=session_id,
        original_request=json.dumps(original_request),
        channel_ids=channel_json,
        state="READY",
    ))
    if commit:
        await session.commit()
    return job_id


async def get_ready_continuation_jobs(
    session: AsyncSession, limit: int = 100, bot_id: int | None = None
) -> list[dict[str, Any]]:
    """Find READY continuation jobs awaiting worker claim.

    Jobs in READY state have been confirmed (all channels satisfied) and are
    waiting for a worker to claim and process them.
    """
    stmt = select(FSubContinuationJob).where(
        FSubContinuationJob.state == "READY",
        FSubContinuationJob.claimed_at.is_(None),
    )
    if bot_id is not None:
        # Sessions are tagged "fb<bot_id>_..." so the controller and the clone
        # never resume each other's users. Older untagged sessions stay open to both.
        stmt = stmt.where(or_(
            FSubContinuationJob.session_id.startswith(f"fb{int(bot_id)}_", autoescape=True),
            not_(FSubContinuationJob.session_id.startswith("fb")),
        ))
    result = await session.execute(stmt.order_by(FSubContinuationJob.created_at, FSubContinuationJob.job_id).limit(max(1, limit)))
    rows = result.scalars().all()
    jobs = []
    for row in rows:
        try:
            channel_ids = set(json.loads(row.channel_ids))
        except (json.JSONDecodeError, TypeError):
            channel_ids = set()
        jobs.append({
            "job_id": row.job_id,
            "telegram_id": row.telegram_id,
            "session_id": row.session_id,
            "original_request": _json_object(row.original_request),
            "channel_ids": channel_ids,
            "created_at": row.created_at,
            "attempts": row.attempts,
        })
    return jobs


def _json_object(value: str | None) -> dict[str, Any]:
    try:
        data = json.loads(value) if value else {}
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, TypeError):
        return {}


async def claim_continuation_job(session: AsyncSession, job_id: str) -> dict[str, Any] | None:
    """Atomically claim a continuation job.

    Returns the job data if successfully claimed (state changed from READY to PROCESSING),
    or None if the job was already claimed by another worker.
    """
    now = utcnow()
    result = await session.execute(update(FSubContinuationJob).where(
        FSubContinuationJob.job_id == job_id,
        FSubContinuationJob.state == "READY",
        FSubContinuationJob.claimed_at.is_(None),
    ).values(
        state="PROCESSING",
        claimed_at=now,
        attempts=FSubContinuationJob.attempts + 1,
    ).returning(
        FSubContinuationJob.job_id,
        FSubContinuationJob.telegram_id,
        FSubContinuationJob.session_id,
        FSubContinuationJob.original_request,
        FSubContinuationJob.channel_ids,
    ))
    row = result.mappings().first()
    if row is None:
        return None
    await session.commit()
    try:
        channel_ids = set(json.loads(row["channel_ids"]))
    except (json.JSONDecodeError, TypeError):
        channel_ids = set()
    return {
        "job_id": row["job_id"],
        "telegram_id": row["telegram_id"],
        "session_id": row["session_id"],
        "original_request": _json_object(row["original_request"]),
        "channel_ids": channel_ids,
    }


async def recover_abandoned_continuation_jobs(
    session: AsyncSession, *, lease: timedelta = timedelta(minutes=5)
) -> int:
    """Release jobs whose worker lease expired, or exhaust jobs at their retry limit."""
    cutoff = utcnow() - lease
    result = await session.execute(
        update(FSubContinuationJob)
        .where(FSubContinuationJob.state == "PROCESSING", FSubContinuationJob.claimed_at <= cutoff)
        .values(
            state=case(
                (FSubContinuationJob.attempts >= FSubContinuationJob.max_attempts, "FAILED"),
                else_="READY",
            ),
            claimed_at=None,
        )
    )
    changed = result.rowcount or 0
    await session.commit()
    return changed


async def mark_continuation_completed(session: AsyncSession, job_id: str) -> bool:
    """Mark a continuation job as completed.

    Should be called after the original request has been successfully processed.
    """
    now = utcnow()
    result = await session.execute(update(FSubContinuationJob).where(
        FSubContinuationJob.job_id == job_id,
        FSubContinuationJob.state == "PROCESSING",
    ).values(
        state="COMPLETED",
        completed_at=now,
    ))
    changed = result.rowcount > 0
    if changed:
        job = await session.get(FSubContinuationJob, job_id)
        if job is not None:
            now = utcnow()
            await session.execute(update(FSubPendingRequest).where(
                FSubPendingRequest.telegram_id == job.telegram_id,
                FSubPendingRequest.session_id == job.session_id,
                FSubPendingRequest.completed_at.is_(None),
            ).values(state="COMPLETED", completed_at=now))
    await session.commit()
    return changed


async def mark_continuation_failed(session: AsyncSession, job_id: str, retry: bool = True) -> bool:
    """Mark a continuation job as failed.

    If retry is True, the job remains in a retryable state; otherwise it moves to FAILED.
    """
    if retry:
        result = await session.execute(update(FSubContinuationJob).where(
            FSubContinuationJob.job_id == job_id,
            FSubContinuationJob.state == "PROCESSING",
        ).values(
            state=case(
                (FSubContinuationJob.attempts >= FSubContinuationJob.max_attempts, "FAILED"),
                else_="READY",
            ),
            claimed_at=None,
        ))
    else:
        result = await session.execute(update(FSubContinuationJob).where(
            FSubContinuationJob.job_id == job_id,
            FSubContinuationJob.state == "PROCESSING",
        ).values(
            state="FAILED",
            claimed_at=None,
        ))
    changed = result.rowcount > 0
    await session.commit()
    return changed


async def get_continuation_queue_status(session: AsyncSession) -> dict[str, int | None]:
    """Return continuation-job counts and age of the oldest ready job."""
    rows = (await session.execute(
        select(FSubContinuationJob.state, func.count()).group_by(FSubContinuationJob.state)
    )).all()
    counts = {str(state).upper(): int(count) for state, count in rows}
    oldest_ready = await session.scalar(
        select(func.min(FSubContinuationJob.created_at)).where(
            FSubContinuationJob.state == "READY"
        )
    )
    age_seconds = None
    if oldest_ready is not None:
        if oldest_ready.tzinfo is None:
            oldest_ready = oldest_ready.replace(tzinfo=timezone.utc)
        age_seconds = max(0, int((utcnow() - oldest_ready).total_seconds()))
    return {
        "READY": counts.get("READY", 0),
        "PROCESSING": counts.get("PROCESSING", 0),
        "COMPLETED": counts.get("COMPLETED", 0),
        "FAILED": counts.get("FAILED", 0),
        "oldest_ready_age_seconds": age_seconds,
    }


async def create_outbox_item(session: AsyncSession, telegram_id: int, session_id: str,
                             original_request: dict[str, Any], channel_ids: set[int],
                             *, commit: bool = True) -> str:
    """Create an outbox item for crash recovery.

    This persists the original request so it can be recovered after a crash.
    """
    outbox_id = str(uuid.uuid4())
    channel_json = json.dumps(sorted(channel_ids))
    session.add(FSubOutbox(
        outbox_id=outbox_id,
        telegram_id=telegram_id,
        session_id=session_id,
        original_request=json.dumps(original_request),
        channel_ids=channel_json,
        state="PENDING",
    ))
    if commit:
        await session.commit()
    return outbox_id


async def mark_outbox_processed(session: AsyncSession, outbox_id: str) -> bool:
    """Mark an outbox item as processed.

    Should be called after the original request has been successfully processed
    to prevent duplicate processing on recovery.
    """
    now = utcnow()
    result = await session.execute(update(FSubOutbox).where(
        FSubOutbox.outbox_id == outbox_id,
        FSubOutbox.state == "PENDING",
    ).values(
        state="PROCESSED",
        processed_at=now,
        success=True,
    ))
    changed = result.rowcount > 0
    await session.commit()
    return changed

