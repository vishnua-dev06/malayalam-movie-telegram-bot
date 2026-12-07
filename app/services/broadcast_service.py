"""Durable broadcast campaigns backed by atomic MongoDB operations."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from pymongo import ReturnDocument, UpdateOne
from pymongo.errors import DuplicateKeyError

from app.core.config import get_settings
from app.database.connection import get_database
from app.database.models.broadcast import BroadcastJob

BROADCAST_ACTIVE_SLOT = 1
BROADCAST_RECIPIENT_BATCH_SIZE = 5
BROADCAST_RECIPIENT_LEASE = timedelta(minutes=5)
BROADCAST_PREPARING_LEASE = timedelta(minutes=2)


def _job(document: dict | None) -> BroadcastJob | None:
    if document is None:
        return None
    data = dict(document)
    data.setdefault("job_id", data.pop("_id", None))
    data.pop("_id", None)
    return BroadcastJob(**data)


async def create_broadcast_draft(session=None, *, created_by: int, message_text: str,
                                 skip_count: int = 0, source_chat_id: int | None = None,
                                 source_message_id: int | None = None) -> str:
    job_id = str(uuid.uuid4())
    now = datetime.now(UTC)
    await get_database().broadcast_jobs.insert_one({
        "job_id": job_id, "message_text": message_text, "created_by": created_by,
        "skip_count": max(0, skip_count), "source_chat_id": source_chat_id,
        "source_message_id": source_message_id, "status": "DRAFT",
        "created_at": now, "started_at": None, "finished_at": None,
    })
    return job_id


async def confirm_broadcast(session, job_id: str) -> tuple[bool, str, int]:
    db = get_database()
    try:
        job = await db.broadcast_jobs.find_one_and_update(
            {"job_id": job_id, "status": "DRAFT", "active_slot": {"$exists": False}},
            {"$set": {"active_slot": BROADCAST_ACTIVE_SLOT, "status": "PREPARING",
                      "preparing_at": datetime.now(UTC)}},
            return_document=ReturnDocument.AFTER,
        )
    except DuplicateKeyError:
        return False, "Another broadcast is already running or paused.", 0
    if not job:
        return False, "This broadcast preview has expired.", 0
    try:
        clone = await db.bot_instances.find_one(
            {"is_main_bot": False, "is_active": True}, {"_id": 0, "last_started_at": 1}
        )
        if not clone and get_settings().BOT_ROLE == "controller":
            await db.broadcast_jobs.update_one({"job_id": job_id, "status": "PREPARING"},
                                               {"$set": {"status": "DRAFT"}, "$unset": {"active_slot": ""}})
            return False, "Activate the public clone before starting a broadcast.", 0

        user_filter: dict[str, Any] = {"is_blocked": {"$ne": True}}
        if clone and clone.get("last_started_at"):
            user_filter["last_active_at"] = {"$gte": clone["last_started_at"]}
        cursor = db.users.find(user_filter, {"_id": 0, "telegram_id": 1}).sort("telegram_id", 1)
        skip = max(0, int(job.get("skip_count", 0)))
        operations = []
        total = 0
        async for user in cursor:
            tid = int(user["telegram_id"])
            total += 1
            operations.append(UpdateOne(
                {"job_id": job_id, "telegram_id": tid},
                {"$setOnInsert": {"job_id": job_id, "telegram_id": tid,
                                   "status": "SKIPPED" if total <= skip else "PENDING",
                                   "attempts": 0, "claimed_at": None, "sent_at": None,
                                   "error": None}}, upsert=True,
            ))
            if len(operations) >= 1000:
                await db.broadcast_recipients.bulk_write(operations, ordered=False)
                operations.clear()
        if operations:
            await db.broadcast_recipients.bulk_write(operations, ordered=False)
        await db.broadcast_jobs.update_one(
            {"job_id": job_id, "status": "PREPARING", "active_slot": BROADCAST_ACTIVE_SLOT},
            {"$set": {"status": "RUNNING", "started_at": datetime.now(UTC)},
             "$unset": {"preparing_at": ""}},
        )
        return True, "Broadcast queued.", total
    except Exception:
        await db.broadcast_jobs.update_one(
            {"job_id": job_id, "status": "PREPARING"},
            {"$set": {"status": "DRAFT"}, "$unset": {"active_slot": ""}},
        )
        raise


async def get_broadcast_source(session, job_id: str) -> tuple[int, int] | None:
    row = await get_database().broadcast_jobs.find_one(
        {"job_id": job_id}, {"_id": 0, "source_chat_id": 1, "source_message_id": 1}
    )
    if not row or row.get("source_chat_id") is None or row.get("source_message_id") is None:
        return None
    return int(row["source_chat_id"]), int(row["source_message_id"])


async def cancel_broadcast_draft(session, job_id: str) -> bool:
    now = datetime.now(UTC)
    result = await get_database().broadcast_jobs.update_one(
        {"job_id": job_id, "status": "DRAFT"},
        {"$set": {"status": "CANCELLED", "finished_at": now}},
    )
    return result.modified_count == 1


async def set_broadcast_state(session, target: str) -> tuple[bool, str, str | None]:
    db = get_database()
    job = await db.broadcast_jobs.find_one({"active_slot": BROADCAST_ACTIVE_SLOT})
    if not job:
        return False, "There is no active broadcast.", None
    job_id = job["job_id"]
    if target == "PAUSED" and job["status"] == "RUNNING":
        status, detail, values = "RUNNING", "Broadcast paused.", {"status": "PAUSED"}
    elif target == "RUNNING" and job["status"] == "PAUSED":
        status, detail, values = "PAUSED", "Broadcast resumed.", {"status": "RUNNING"}
    elif target == "CANCELLED" and job["status"] in {"RUNNING", "PAUSED"}:
        status, detail, values = job["status"], "Broadcast cancelled. Current in-flight sends may finish.", {
            "status": "CANCELLED", "finished_at": datetime.now(UTC)
        }
        await db.broadcast_recipients.update_many(
            {"job_id": job_id, "status": "PENDING"}, {"$set": {"status": "SKIPPED"}}
        )
    else:
        return False, "The broadcast cannot be changed in its current state.", job_id
    result = await db.broadcast_jobs.update_one(
        {"job_id": job_id, "status": status, "active_slot": BROADCAST_ACTIVE_SLOT},
        {"$set": values, **({"$unset": {"active_slot": ""}} if target == "CANCELLED" else {})},
    )
    if not result.modified_count:
        return False, "Broadcast state changed; retry the command.", job_id
    return True, detail, job_id


async def skip_pending_recipients(session, count: int) -> tuple[bool, str, int]:
    if count < 1:
        return False, "Skip count must be at least 1.", 0
    if count > 100_000:
        return False, "Skip at most 100000 recipients per command.", 0
    db = get_database()
    job = await db.broadcast_jobs.find_one({"active_slot": BROADCAST_ACTIVE_SLOT, "status": "PAUSED"})
    if not job:
        return False, "Pause the active broadcast before skipping recipients.", 0
    cursor = db.broadcast_recipients.find(
        {"job_id": job["job_id"], "status": "PENDING"}, {"_id": 0, "telegram_id": 1}
    ).sort("telegram_id", 1).limit(count)
    ids = [int(row["telegram_id"]) async for row in cursor]
    if ids:
        result = await db.broadcast_recipients.update_many(
            {"job_id": job["job_id"], "telegram_id": {"$in": ids}, "status": "PENDING"},
            {"$set": {"status": "SKIPPED"}},
        )
        skipped = result.modified_count
    else:
        skipped = 0
    return True, f"Skipped {skipped} pending recipient(s).", skipped


async def get_broadcast_status(session) -> dict[str, Any] | None:
    db = get_database()
    job = await db.broadcast_jobs.find_one({"active_slot": BROADCAST_ACTIVE_SLOT})
    if job is None:
        job = await db.broadcast_jobs.find_one(sort=[("created_at", -1)])
    if job is None:
        return None
    rows = await db.broadcast_recipients.aggregate([
        {"$match": {"job_id": job["job_id"]}},
        {"$group": {"_id": "$status", "count": {"$sum": 1}}},
    ]).to_list(length=None)
    counts = {str(row["_id"]): int(row["count"]) for row in rows}
    return {"job_id": job["job_id"], "status": job["status"],
            "started_at": job.get("started_at"), "total": sum(counts.values()),
            "sent": counts.get("SENT", 0), "pending": counts.get("PENDING", 0),
            "processing": counts.get("PROCESSING", 0), "blocked": counts.get("BLOCKED", 0),
            "failed": counts.get("FAILED", 0), "skipped": counts.get("SKIPPED", 0)}


async def recover_stale_broadcast_recipients(session) -> int:
    db = get_database()
    now = datetime.now(UTC)
    stale_preparing = await db.broadcast_jobs.find(
        {"$or": [
            {"status": "PREPARING", "preparing_at": {"$lte": now - BROADCAST_PREPARING_LEASE}},
            {"status": "RECOVERING", "recovery_claimed_at": {"$lte": now - BROADCAST_PREPARING_LEASE}},
        ]},
        {"_id": 0, "job_id": 1},
    ).to_list(length=None)
    recovered_preparing = 0
    for job in stale_preparing:
        job_id = job["job_id"]
        claimed = await db.broadcast_jobs.find_one_and_update(
            {"job_id": job_id, "$or": [
                {"status": "PREPARING", "preparing_at": {"$lte": now - BROADCAST_PREPARING_LEASE}},
                {"status": "RECOVERING", "recovery_claimed_at": {
                    "$lte": now - BROADCAST_PREPARING_LEASE}},
            ]},
            {"$set": {"status": "RECOVERING", "recovery_claimed_at": now}},
            return_document=ReturnDocument.AFTER,
        )
        if claimed is None:
            continue
        # A worker can die while creating the recipient snapshot. Drop the
        # partial snapshot before releasing the slot so a later confirmation
        # can take a fresh, complete audience snapshot.
        await db.broadcast_recipients.delete_many({"job_id": job_id})
        result = await db.broadcast_jobs.update_one(
            {"job_id": job_id, "status": "RECOVERING"},
            {"$set": {"status": "DRAFT"},
             "$unset": {"active_slot": "", "preparing_at": "", "recovery_claimed_at": ""}},
        )
        recovered_preparing += result.modified_count
    active = await db.broadcast_jobs.find({"active_slot": BROADCAST_ACTIVE_SLOT,
                                           "status": "RUNNING"}, {"_id": 0, "job_id": 1}).to_list(None)
    if not active:
        return recovered_preparing
    result = await db.broadcast_recipients.update_many(
        {"job_id": {"$in": [row["job_id"] for row in active]}, "status": "PROCESSING",
         "claimed_at": {"$lte": datetime.now(UTC) - BROADCAST_RECIPIENT_LEASE}},
        {"$set": {"status": "PENDING", "claimed_at": None}},
    )
    return recovered_preparing + result.modified_count


async def claim_broadcast_batch(session, job_id: str,
                                limit: int = BROADCAST_RECIPIENT_BATCH_SIZE) -> list[int]:
    db = get_database()
    job = await db.broadcast_jobs.find_one({"job_id": job_id, "status": "RUNNING",
                                            "active_slot": BROADCAST_ACTIVE_SLOT})
    if not job:
        return []
    cursor = db.broadcast_recipients.find(
        {"job_id": job_id, "status": "PENDING"}, {"_id": 0, "telegram_id": 1}
    ).sort("telegram_id", 1).limit(max(1, limit))
    ids = [int(row["telegram_id"]) async for row in cursor]
    if not ids:
        return []
    now = datetime.now(UTC)
    operations = [UpdateOne(
        {"job_id": job_id, "telegram_id": tid, "status": "PENDING"},
        {"$set": {"status": "PROCESSING", "claimed_at": now}, "$inc": {"attempts": 1}},
    ) for tid in ids]
    await db.broadcast_recipients.bulk_write(operations, ordered=False)
    claimed = await db.broadcast_recipients.find(
        {"job_id": job_id, "telegram_id": {"$in": ids}, "status": "PROCESSING", "claimed_at": now},
        {"_id": 0, "telegram_id": 1},
    ).to_list(length=None)
    return [int(row["telegram_id"]) for row in claimed]


async def get_active_broadcast(session) -> BroadcastJob | None:
    return _job(await get_database().broadcast_jobs.find_one({"active_slot": BROADCAST_ACTIVE_SLOT}))


async def set_broadcast_recipient_result(session, job_id: str, telegram_id: int,
                                         status: str, error: str | None = None) -> bool:
    values: dict[str, Any] = {"status": status, "claimed_at": None,
                              "error": error[:1000] if error else None}
    if status == "SENT":
        values["sent_at"] = datetime.now(UTC)
    result = await get_database().broadcast_recipients.update_one(
        {"job_id": job_id, "telegram_id": telegram_id, "status": "PROCESSING"},
        {"$set": values},
    )
    return result.modified_count == 1


async def release_broadcast_recipients(session, job_id: str, telegram_ids: list[int]) -> int:
    if not telegram_ids:
        return 0
    result = await get_database().broadcast_recipients.update_many(
        {"job_id": job_id, "telegram_id": {"$in": telegram_ids}, "status": "PROCESSING"},
        {"$set": {"status": "PENDING", "claimed_at": None}},
    )
    return result.modified_count


async def finish_broadcast_if_drained(session, job_id: str) -> bool:
    db = get_database()
    pending = await db.broadcast_recipients.count_documents(
        {"job_id": job_id, "status": {"$in": ["PENDING", "PROCESSING"]}}
    )
    if pending:
        return False
    result = await db.broadcast_jobs.update_one(
        {"job_id": job_id, "active_slot": BROADCAST_ACTIVE_SLOT, "status": "RUNNING"},
        {"$set": {"status": "COMPLETED", "finished_at": datetime.now(UTC)},
         "$unset": {"active_slot": ""}},
    )
    return result.modified_count == 1
