"""Persistent MongoDB request-to-join sessions and continuation outbox."""
from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.core.logging import get_logger
from app.database.connection import get_database
from app.database.documents import next_id

logger = get_logger(__name__)
PENDING_REQUEST_EXPIRY_MINUTES = 15


def utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class FSubRequestState:
    telegram_id: int
    requested_channels: set[int]
    pending_message_ids: dict[int, int] | None = None


@dataclass(frozen=True)
class JoinProgress:
    action: str
    next_channel_id: int | None = None
    message_ids: tuple[int, ...] = ()
    job_created: bool = False


async def _upsert_user_fsub_status(session, telegram_id: int, channel_id: int,
                                   session_id: str, status: str, now: datetime) -> None:
    await get_database().user_fsub_status.update_one(
        {"telegram_id": telegram_id, "channel_id": channel_id},
        {"$set": {"session_id": session_id, "status": status, "updated_at": now},
         "$setOnInsert": {"telegram_id": telegram_id, "channel_id": channel_id}},
        upsert=True,
    )


async def store_original_request(session, telegram_id: int, session_id: str,
                                 request_data: dict[str, Any], *, commit: bool = True) -> bool:
    now = utcnow()
    await get_database().fsub_pending_requests.update_one(
        {"telegram_id": telegram_id, "channel_id": 0, "session_id": session_id},
        {"$set": {"state": "PENDING", "pending_at": now,
                  "original_request": json.dumps(request_data, ensure_ascii=False),
                  "expires_at": now + timedelta(minutes=PENDING_REQUEST_EXPIRY_MINUTES),
                  "completed_at": None},
         "$setOnInsert": {"id": await next_id("fsub_pending_requests"),
                           "telegram_id": telegram_id, "channel_id": 0, "session_id": session_id}},
        upsert=True,
    )
    return True


async def ensure_pending_request(session, bot: Bot | None, telegram_id: int, channel_id: int,
                                 state_data: dict[str, Any], session_id: str, *, commit: bool = True) -> bool:
    now = utcnow()
    key = {"telegram_id": telegram_id, "channel_id": channel_id, "session_id": session_id}
    current = await get_database().fsub_pending_requests.find_one(key, {"_id": 0, "state": 1})
    if current and current.get("state") == "CONFIRMED":
        return True
    values = {"state": "PENDING", "pending_at": now,
              "expires_at": now + timedelta(minutes=PENDING_REQUEST_EXPIRY_MINUTES)}
    if state_data.get("fsub_request_message_id") is not None:
        values["request_message_id"] = state_data["fsub_request_message_id"]
    await get_database().fsub_pending_requests.update_one(
        key,
        {"$set": values, "$setOnInsert": {"id": await next_id("fsub_pending_requests"),
            "telegram_id": telegram_id, "channel_id": channel_id, "session_id": session_id,
            "completed_at": None}}, upsert=True,
    )
    await _upsert_user_fsub_status(session, telegram_id, channel_id, session_id, "PENDING", now)
    return True


async def confirm_join_request(session, telegram_id: int, channel_id: int,
                               state_data: dict[str, Any], session_id: str, *, commit: bool = True) -> bool:
    now = utcnow()
    result = await get_database().fsub_pending_requests.update_one(
        {"telegram_id": telegram_id, "channel_id": channel_id, "session_id": session_id,
         "state": "PENDING", "completed_at": None, "expires_at": {"$gt": now}},
        {"$set": {"state": "CONFIRMED", "pending_at": now}},
    )
    if result.modified_count:
        await _upsert_user_fsub_status(session, telegram_id, channel_id, session_id, "CONFIRMED", now)
        return True
    return False


async def get_user_fsub_state(session, telegram_id: int, session_id: str) -> FSubRequestState:
    rows = await get_database().fsub_pending_requests.find(
        {"telegram_id": telegram_id, "session_id": session_id,
         "channel_id": {"$ne": 0}, "state": "CONFIRMED"},
        {"_id": 0, "channel_id": 1, "request_message_id": 1},
    ).to_list(None)
    return FSubRequestState(telegram_id, {int(row["channel_id"]) for row in rows},
        {int(row["channel_id"]): int(row["request_message_id"]) for row in rows
         if row.get("request_message_id")})


async def cleanup_expired_requests(session) -> int:
    result = await get_database().fsub_pending_requests.delete_many(
        {"expires_at": {"$ne": None, "$lte": utcnow()}, "completed_at": None}
    )
    return result.deleted_count


async def get_all_fsub_message_ids(session, telegram_id: int, session_id: str) -> list[int]:
    rows = await get_database().fsub_pending_requests.find(
        {"telegram_id": telegram_id, "session_id": session_id,
         "request_message_id": {"$ne": None}}, {"_id": 0, "request_message_id": 1}
    ).to_list(None)
    return list(dict.fromkeys(int(row["request_message_id"]) for row in rows
                              if row.get("request_message_id") is not None))


async def delete_pending_prompts(bot: Bot, telegram_id: int, message_ids: list[int]) -> list[int]:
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


async def get_active_session(session, telegram_id: int) -> str | None:
    row = await get_database().fsub_pending_requests.find_one(
        {"telegram_id": telegram_id, "channel_id": 0, "completed_at": None,
         "expires_at": {"$gt": utcnow()}}, {"_id": 0, "session_id": 1},
        sort=[("pending_at", -1)],
    )
    return row.get("session_id") if row else None


async def _mark_status_confirmed(session, telegram_id: int, channel_id: int, session_id: str) -> None:
    await _upsert_user_fsub_status(session, telegram_id, channel_id, session_id, "CONFIRMED", utcnow())


async def create_fsub_session(session, telegram_id: int, session_id: str,
                              request_data: dict[str, Any], channel_ids: list[int]) -> list[int]:
    db = get_database()
    old_rows = await db.fsub_pending_requests.find(
        {"telegram_id": telegram_id, "session_id": {"$ne": session_id},
         "completed_at": None, "request_message_id": {"$ne": None}},
        {"_id": 0, "request_message_id": 1},
    ).to_list(None)
    await db.fsub_pending_requests.update_many(
        {"telegram_id": telegram_id, "session_id": {"$ne": session_id}, "completed_at": None},
        {"$set": {"completed_at": utcnow()}},
    )
    await store_original_request(session, telegram_id, session_id, request_data, commit=False)
    for channel_id in channel_ids:
        await ensure_pending_request(session, None, telegram_id, channel_id, {}, session_id, commit=False)
    return list(dict.fromkeys(int(row["request_message_id"]) for row in old_rows
                              if row.get("request_message_id") is not None))


async def set_session_message_id(session, telegram_id: int, session_id: str, message_id: int) -> None:
    await get_database().fsub_pending_requests.update_many(
        {"telegram_id": telegram_id, "session_id": session_id, "channel_id": {"$ne": 0}},
        {"$set": {"request_message_id": message_id}},
    )


async def reconcile_session(session, telegram_id: int, session_id: str,
                            ordered_channel_ids: list[int]) -> JoinProgress:
    db = get_database()
    sentinel = await db.fsub_pending_requests.find_one(
        {"telegram_id": telegram_id, "session_id": session_id, "channel_id": 0,
         "completed_at": None},
    )
    if sentinel is None:
        return JoinProgress("none")
    rows = await db.fsub_pending_requests.find(
        {"telegram_id": telegram_id, "session_id": session_id, "channel_id": {"$ne": 0},
         "completed_at": None}
    ).to_list(None)
    if not rows:
        return JoinProgress("none")
    message_ids = tuple(dict.fromkeys(int(row["request_message_id"]) for row in rows
                                      if row.get("request_message_id") is not None))
    configured = set(ordered_channel_ids)
    pending = {int(row["channel_id"]) for row in rows if row.get("state") != "CONFIRMED"
               and (not configured or int(row["channel_id"]) in configured)}
    if pending:
        order = {cid: index for index, cid in enumerate(ordered_channel_ids)}
        return JoinProgress("advance", min(pending, key=lambda cid: order.get(cid, len(order))), message_ids)
    existing = await db.fsub_continuation_jobs.find_one(
        {"telegram_id": telegram_id, "session_id": session_id}, {"_id": 1}
    )
    if existing:
        return JoinProgress("complete", message_ids=message_ids)
    try:
        request = json.loads(sentinel.get("original_request") or "null")
    except (TypeError, json.JSONDecodeError):
        request = None
    if not isinstance(request, dict) or not request:
        return JoinProgress("complete", message_ids=message_ids)
    await create_continuation_job(session, telegram_id, session_id, request,
                                  {int(row["channel_id"]) for row in rows}, commit=False)
    return JoinProgress("complete", message_ids=message_ids, job_created=True)


async def register_join_request(session, telegram_id: int, channel_id: int,
                                ordered_channel_ids: list[int], *,
                                on_confirmed: Callable[[Any], Awaitable[None]] | None = None) -> JoinProgress:
    session_id = await get_active_session(session, telegram_id)
    if session_id is None:
        await _mark_status_confirmed(session, telegram_id, channel_id, "direct")
        return JoinProgress("none")
    changed = await confirm_join_request(session, telegram_id, channel_id, {}, session_id, commit=False)
    await _mark_status_confirmed(session, telegram_id, channel_id, session_id)
    if changed and on_confirmed is not None:
        await on_confirmed(session)
    return await reconcile_session(session, telegram_id, session_id, ordered_channel_ids)


async def create_continuation_job(session, telegram_id: int, session_id: str,
                                  original_request: dict[str, Any], channel_ids: set[int],
                                  *, commit: bool = True) -> str:
    job_id, now = str(uuid.uuid4()), utcnow()
    try:
        row = await get_database().fsub_continuation_jobs.find_one_and_update(
            {"telegram_id": telegram_id, "session_id": session_id},
            {"$setOnInsert": {"job_id": job_id, "telegram_id": telegram_id, "session_id": session_id,
                "original_request": json.dumps(original_request), "channel_ids": json.dumps(sorted(channel_ids)),
                "state": "READY", "created_at": now, "claimed_at": None, "completed_at": None,
                "attempts": 0, "max_attempts": 3}}, upsert=True, return_document=ReturnDocument.AFTER,
        )
    except DuplicateKeyError:
        row = await get_database().fsub_continuation_jobs.find_one(
            {"telegram_id": telegram_id, "session_id": session_id}, {"_id": 0, "job_id": 1}
        )
    return row["job_id"] if row else job_id


async def get_ready_continuation_jobs(session, limit: int = 100,
                                      bot_id: int | None = None) -> list[dict[str, Any]]:
    query: dict[str, Any] = {"state": "READY", "claimed_at": None}
    if bot_id is not None:
        prefix = f"fb{int(bot_id)}_"
        query["$or"] = [{"session_id": {"$regex": f"^{prefix}"}},
                        {"session_id": {"$not": {"$regex": "^fb"}}}]
    rows = await get_database().fsub_continuation_jobs.find(query).sort(
        [("created_at", 1), ("job_id", 1)]
    ).limit(max(1, limit)).to_list(None)
    jobs = []
    for row in rows:
        try:
            channels = set(json.loads(row.get("channel_ids") or "[]"))
        except (TypeError, json.JSONDecodeError):
            channels = set()
        jobs.append({"job_id": row["job_id"], "telegram_id": row["telegram_id"],
            "session_id": row["session_id"], "original_request": _json_object(row.get("original_request")),
            "channel_ids": channels, "created_at": row.get("created_at"), "attempts": row.get("attempts", 0)})
    return jobs


def _json_object(value: str | None) -> dict[str, Any]:
    try:
        parsed = json.loads(value) if value else {}
        return parsed if isinstance(parsed, dict) else {}
    except (json.JSONDecodeError, TypeError):
        return {}


async def claim_continuation_job(session, job_id: str) -> dict[str, Any] | None:
    now = utcnow()
    row = await get_database().fsub_continuation_jobs.find_one_and_update(
        {"job_id": job_id, "state": "READY", "claimed_at": None},
        {"$set": {"state": "PROCESSING", "claimed_at": now}, "$inc": {"attempts": 1}},
        return_document=ReturnDocument.AFTER,
    )
    if not row:
        return None
    try:
        channels = set(json.loads(row.get("channel_ids") or "[]"))
    except (json.JSONDecodeError, TypeError):
        channels = set()
    return {"job_id": row["job_id"], "telegram_id": row["telegram_id"],
            "session_id": row["session_id"], "original_request": _json_object(row.get("original_request")),
            "channel_ids": channels}


async def recover_abandoned_continuation_jobs(session, *,
                                               lease: timedelta = timedelta(minutes=5)) -> int:
    cutoff = utcnow() - lease
    rows = await get_database().fsub_continuation_jobs.find(
        {"state": "PROCESSING", "claimed_at": {"$lte": cutoff}},
        {"_id": 0, "job_id": 1, "attempts": 1, "max_attempts": 1},
    ).to_list(None)
    changed = 0
    for row in rows:
        next_state = "FAILED" if row.get("attempts", 0) >= row.get("max_attempts", 3) else "READY"
        result = await get_database().fsub_continuation_jobs.update_one(
            {"job_id": row["job_id"], "state": "PROCESSING", "claimed_at": {"$lte": cutoff}},
            {"$set": {"state": next_state, "claimed_at": None}},
        )
        changed += result.modified_count
    return changed


async def mark_continuation_completed(session, job_id: str) -> bool:
    db, now = get_database(), utcnow()
    job = await db.fsub_continuation_jobs.find_one_and_update(
        {"job_id": job_id, "state": "PROCESSING"},
        {"$set": {"state": "COMPLETED", "completed_at": now}},
        return_document=ReturnDocument.BEFORE,
    )
    if not job:
        return False
    await db.fsub_pending_requests.update_many(
        {"telegram_id": job["telegram_id"], "session_id": job["session_id"], "completed_at": None},
        {"$set": {"state": "COMPLETED", "completed_at": now}},
    )
    return True


async def mark_continuation_failed(session, job_id: str, retry: bool = True) -> bool:
    db = get_database()
    row = await db.fsub_continuation_jobs.find_one({"job_id": job_id, "state": "PROCESSING"})
    if not row:
        return False
    state = "FAILED" if not retry or row.get("attempts", 0) >= row.get("max_attempts", 3) else "READY"
    result = await db.fsub_continuation_jobs.update_one(
        {"job_id": job_id, "state": "PROCESSING"}, {"$set": {"state": state, "claimed_at": None}}
    )
    return result.modified_count == 1


async def get_continuation_queue_status(session) -> dict[str, int | None]:
    db = get_database()
    counts_rows = await db.fsub_continuation_jobs.aggregate([
        {"$group": {"_id": "$state", "count": {"$sum": 1}}}
    ]).to_list(None)
    counts = {str(row["_id"]).upper(): int(row["count"]) for row in counts_rows}
    oldest = await db.fsub_continuation_jobs.find_one({"state": "READY"},
        {"_id": 0, "created_at": 1}, sort=[("created_at", 1)])
    oldest_dt = oldest.get("created_at") if oldest else None
    if oldest_dt is not None and oldest_dt.tzinfo is None:
        oldest_dt = oldest_dt.replace(tzinfo=UTC)
    age = max(0, int((utcnow() - oldest_dt).total_seconds())) if oldest_dt is not None else None
    return {"READY": counts.get("READY", 0), "PROCESSING": counts.get("PROCESSING", 0),
            "COMPLETED": counts.get("COMPLETED", 0), "FAILED": counts.get("FAILED", 0),
            "oldest_ready_age_seconds": age}


async def create_outbox_item(session, telegram_id: int, session_id: str,
                             original_request: dict[str, Any], channel_ids: set[int],
                             *, commit: bool = True) -> str:
    outbox_id, now = str(uuid.uuid4()), utcnow()
    await get_database().fsub_outbox.insert_one({"outbox_id": outbox_id,
        "telegram_id": telegram_id, "session_id": session_id,
        "original_request": json.dumps(original_request), "channel_ids": json.dumps(sorted(channel_ids)),
        "state": "PENDING", "created_at": now, "processed_at": None, "success": False})
    return outbox_id


async def mark_outbox_processed(session, outbox_id: str) -> bool:
    result = await get_database().fsub_outbox.update_one(
        {"outbox_id": outbox_id, "state": "PENDING"},
        {"$set": {"state": "PROCESSED", "processed_at": utcnow(), "success": True}},
    )
    return result.modified_count == 1
