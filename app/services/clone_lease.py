"""Cross-process lease that stops two processes polling the same clone token.

Telegram allows one ``getUpdates`` consumer per bot token. Overlapping
deployments or a stray second supervisor would otherwise start a second poller
and both would fight over updates (409 Conflict), which looks like a clone that
randomly ignores ``/start``.

The lease lives in the existing ``settings`` table (no schema change) and uses
compare-and-swap updates, so it also works behind a transaction-mode pooler
where session-level advisory locks are unreliable. It holds no token material.
Liveness is judged with wall-clock timestamps, so a few seconds of clock skew
between hosts is harmless against the 45 second TTL.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Callable

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.core.logging import get_logger
from app.database.connection import get_session
from app.database.models.settings import Setting

logger = get_logger(__name__)

LEASE_TTL_SECONDS = 45
LEASE_RENEW_SECONDS = 15
LEASE_KEY_PREFIX = "clone_poller_lease_"


def new_owner_id() -> str:
    """Random per-process owner id; carries no secret."""
    return uuid.uuid4().hex


def _key(bot_id: int) -> str:
    return f"{LEASE_KEY_PREFIX}{int(bot_id)}"


def _encode(owner: str, expires_at: float) -> str:
    return f"{owner}|{int(expires_at)}"


def _decode(value: str | None) -> tuple[str, float]:
    if not value or "|" not in value:
        return "", 0.0
    owner, _, expires = value.partition("|")
    try:
        return owner, float(expires)
    except ValueError:
        return owner, 0.0


async def try_acquire(
    bot_id: int,
    owner: str,
    *,
    ttl: int = LEASE_TTL_SECONDS,
    now: Callable[[], float] = time.time,
) -> bool:
    """Take (or refresh) the lease; False while a different live owner holds it."""
    current_time = now()
    new_value = _encode(owner, current_time + ttl)
    async with get_session() as session:
        row = (await session.execute(
            select(Setting.id, Setting.value).where(Setting.key == _key(bot_id))
        )).first()
        if row is None:
            try:
                async with session.begin_nested():
                    session.add(Setting(
                        key=_key(bot_id),
                        value=new_value,
                        description="Clone poller lease (managed automatically)",
                    ))
                    await session.flush()
                return True
            except IntegrityError:
                # Another process inserted first; the unique key arbitrated.
                return False
        current = row[1]
        holder, expires_at = _decode(current)
        if holder and holder != owner and expires_at > current_time:
            return False
        result = await session.execute(
            update(Setting)
            .where(Setting.key == _key(bot_id), Setting.value == current)
            .values(value=new_value)
        )
        return result.rowcount == 1


async def renew(
    bot_id: int,
    owner: str,
    *,
    ttl: int = LEASE_TTL_SECONDS,
    now: Callable[[], float] = time.time,
) -> bool:
    """Extend the lease. False means it was lost to another owner."""
    current_time = now()
    async with get_session() as session:
        current = await session.scalar(
            select(Setting.value).where(Setting.key == _key(bot_id))
        )
        holder, _expires = _decode(current)
        if holder != owner:
            return False
        result = await session.execute(
            update(Setting)
            .where(Setting.key == _key(bot_id), Setting.value == current)
            .values(value=_encode(owner, current_time + ttl))
        )
        return result.rowcount == 1


async def release(bot_id: int, owner: str) -> None:
    """Expire the lease immediately if this owner still holds it."""
    async with get_session() as session:
        current = await session.scalar(
            select(Setting.value).where(Setting.key == _key(bot_id))
        )
        holder, _expires = _decode(current)
        if holder != owner:
            return
        await session.execute(
            update(Setting)
            .where(Setting.key == _key(bot_id), Setting.value == current)
            .values(value=_encode(owner, 0))
        )


async def acquire_with_wait(
    bot_id: int,
    owner: str,
    *,
    max_wait: float = LEASE_TTL_SECONDS + 15,
    retry_every: float = 3.0,
) -> bool:
    """Retry briefly so an exiting old poller's lease can expire or be released."""
    deadline = time.monotonic() + max_wait
    while True:
        try:
            if await try_acquire(bot_id, owner):
                return True
        except Exception as exc:  # noqa: BLE001 - DB hiccup must not crash startup
            logger.warning("Clone lease check failed (%s); retrying", type(exc).__name__)
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(retry_every)


async def hold_lease(
    bot_id: int,
    owner: str,
    on_lost: Callable[[], object],
    stop: asyncio.Event,
) -> None:
    """Renew until stopped; call ``on_lost`` once if another poller took over."""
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
        except Exception as exc:  # noqa: BLE001
            if time.monotonic() - last_ok < LEASE_TTL_SECONDS:
                logger.warning("Clone lease renewal failed (%s); will retry", type(exc).__name__)
                continue
            logger.error("Clone lease could not be renewed before expiry; stopping this poller")
        result = on_lost()
        if asyncio.iscoroutine(result):
            await result
        return
