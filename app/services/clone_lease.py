"""Atomic MongoDB lease preventing two processes polling the same clone."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.core.logging import get_logger
from app.database.connection import get_database

logger = get_logger(__name__)
LEASE_TTL_SECONDS = 45
LEASE_RENEW_SECONDS = 15
LEASE_KEY_PREFIX = "clone_poller_lease_"


def new_owner_id() -> str:
    return uuid.uuid4().hex


def _key(bot_id: int) -> str:
    return f"{LEASE_KEY_PREFIX}{int(bot_id)}"


async def try_acquire(bot_id: int, owner: str, *, ttl: int = LEASE_TTL_SECONDS,
                      now: Callable[[], float] = time.time) -> bool:
    """Acquire or renew only when the lease is absent, expired, or ours."""
    current_time = now()
    try:
        result = await get_database().settings.find_one_and_update(
            {"key": _key(bot_id), "$or": [
                {"lease_expires_at": {"$lte": current_time}},
                {"lease_expires_at": {"$exists": False}},
                {"lease_owner": owner},
            ]},
            {"$set": {"lease_owner": owner, "lease_expires_at": current_time + ttl,
                      "value": f"{owner}|{int(current_time + ttl)}",
                      "updated_at": datetime.now(UTC)},
             "$setOnInsert": {"key": _key(bot_id), "description": "Clone poller lease (managed automatically)"}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return bool(result and result.get("lease_owner") == owner)
    except DuplicateKeyError:
        # A different live lease exists; the unique key arbitrated an upsert race.
        return False


async def renew(bot_id: int, owner: str, *, ttl: int = LEASE_TTL_SECONDS,
                now: Callable[[], float] = time.time) -> bool:
    current_time = now()
    result = await get_database().settings.update_one(
        {"key": _key(bot_id), "lease_owner": owner,
         "lease_expires_at": {"$gt": current_time}},
        {"$set": {"lease_expires_at": current_time + ttl,
                  "value": f"{owner}|{int(current_time + ttl)}",
                  "updated_at": datetime.now(UTC)}},
    )
    return result.modified_count == 1


async def release(bot_id: int, owner: str) -> None:
    await get_database().settings.update_one(
        {"key": _key(bot_id), "lease_owner": owner},
        {"$set": {"lease_expires_at": 0, "value": f"{owner}|0",
                  "updated_at": datetime.now(UTC)}},
    )


async def acquire_with_wait(bot_id: int, owner: str, *,
                            max_wait: float = LEASE_TTL_SECONDS + 15,
                            retry_every: float = 3.0) -> bool:
    deadline = time.monotonic() + max_wait
    while True:
        try:
            if await try_acquire(bot_id, owner):
                return True
        except Exception as exc:
            logger.warning("Clone lease check failed (%s); retrying", type(exc).__name__)
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(retry_every)


async def hold_lease(bot_id: int, owner: str, on_lost: Callable[[], object],
                     stop: asyncio.Event) -> None:
    last_ok = time.monotonic()
    while True:
        try:
            await asyncio.wait_for(stop.wait(), timeout=LEASE_RENEW_SECONDS)
            return
        except TimeoutError:
            pass
        try:
            if await renew(bot_id, owner):
                last_ok = time.monotonic()
                continue
            logger.error("Clone poller lease lost to another process; stopping this poller")
        except Exception as exc:
            if time.monotonic() - last_ok < LEASE_TTL_SECONDS:
                logger.warning("Clone lease renewal failed (%s); will retry", type(exc).__name__)
                continue
            logger.error("Clone lease could not be renewed before expiry; stopping this poller")
        result = on_lost()
        if asyncio.iscoroutine(result):
            await result
        return
