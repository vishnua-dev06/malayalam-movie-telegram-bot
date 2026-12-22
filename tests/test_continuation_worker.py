"""Regression coverage for durable MongoDB FSub continuation jobs and outbox."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.database.connection import get_session
from app.services.fsub_request_service import (
    claim_continuation_job,
    create_continuation_job,
    create_outbox_item,
    mark_continuation_failed,
    mark_outbox_processed,
    recover_abandoned_continuation_jobs,
)
from app.services.fsub_worker import wake_continuation_worker


def test_join_request_can_wake_worker_without_waiting_for_poll_interval():
    event = asyncio.Event()
    bot = SimpleNamespace(_fsub_continuation_wakeup=event)

    assert wake_continuation_worker(bot)
    assert event.is_set()


@pytest.mark.asyncio
async def test_job_creation_starts_ready_and_is_idempotent(mongomock_db):
    async with get_session() as session:
        job_id = await create_continuation_job(
            session, 42, "session-1", {"text": "Premalu"}, {-100123}, commit=False
        )
        # Calling again for the same (telegram_id, session_id) returns same job_id
        same_job_id = await create_continuation_job(
            session, 42, "session-1", {"text": "Premalu"}, {-100123}, commit=False
        )

    assert same_job_id == job_id
    doc = await mongomock_db.fsub_continuation_jobs.find_one({"job_id": job_id})
    assert doc is not None
    assert doc["state"] == "READY"
    assert doc["claimed_at"] is None
    assert doc["attempts"] == 0


@pytest.mark.asyncio
async def test_claim_is_atomic_ready_to_processing(mongomock_db):
    async with get_session() as session:
        job_id = await create_continuation_job(
            session, 42, "session-claim", {"text": "Premalu"}, {-100123}
        )
        claimed = await claim_continuation_job(session, job_id)
        second_claim = await claim_continuation_job(session, job_id)

    assert claimed is not None
    assert claimed["job_id"] == job_id
    assert claimed["original_request"] == {"text": "Premalu"}
    assert claimed["channel_ids"] == {-100123}
    # Second claim cannot steal an already-PROCESSING job
    assert second_claim is None

    doc = await mongomock_db.fsub_continuation_jobs.find_one({"job_id": job_id})
    assert doc["state"] == "PROCESSING"
    assert doc["claimed_at"] is not None
    assert doc["attempts"] == 1


@pytest.mark.asyncio
async def test_failed_jobs_return_to_ready_until_attempt_limit(mongomock_db):
    async with get_session() as session:
        job_id = await create_continuation_job(
            session, 42, "session-retry", {"text": "Premalu"}, {-100123}
        )
        # Attempt 1 -> fail with retry -> returns to READY
        assert await claim_continuation_job(session, job_id) is not None
        assert await mark_continuation_failed(session, job_id, retry=True)
        doc = await mongomock_db.fsub_continuation_jobs.find_one({"job_id": job_id})
        assert doc["state"] == "READY"
        assert doc["claimed_at"] is None

        # Burn remaining attempts up to max_attempts (3)
        assert await claim_continuation_job(session, job_id) is not None
        assert await mark_continuation_failed(session, job_id, retry=True)
        assert await claim_continuation_job(session, job_id) is not None
        assert await mark_continuation_failed(session, job_id, retry=True)

    doc = await mongomock_db.fsub_continuation_jobs.find_one({"job_id": job_id})
    assert doc["state"] == "FAILED"
    assert doc["attempts"] == 3


@pytest.mark.asyncio
async def test_outbox_item_lifecycle_in_mongodb(mongomock_db):
    async with get_session() as session:
        item_id = await create_outbox_item(
            session, 42, "session-outbox", {"text": "Premalu"}, {-100123}, commit=False
        )
        doc = await mongomock_db.fsub_outbox.find_one({"outbox_id": item_id})
        assert doc is not None
        assert doc["state"] == "PENDING"
        assert doc["original_request"] == '{"text": "Premalu"}'

        assert await mark_outbox_processed(session, item_id)

    doc = await mongomock_db.fsub_outbox.find_one({"outbox_id": item_id})
    assert doc["state"] == "PROCESSED"
    assert doc["success"] is True


@pytest.mark.asyncio
async def test_expired_processing_lease_is_released_for_retry(mongomock_db):
    async with get_session() as session:
        job_id = await create_continuation_job(
            session, 42, "session-lease", {"text": "Premalu"}, {-100123}
        )
        await claim_continuation_job(session, job_id)
        # Age claimed_at past the 30s lease
        expired_time = datetime.now(UTC) - timedelta(seconds=60)
        await mongomock_db.fsub_continuation_jobs.update_one(
            {"job_id": job_id}, {"$set": {"claimed_at": expired_time}}
        )
        recovered = await recover_abandoned_continuation_jobs(
            session, lease=timedelta(seconds=30)
        )

    assert recovered == 1
    doc = await mongomock_db.fsub_continuation_jobs.find_one({"job_id": job_id})
    assert doc["state"] == "READY"
    assert doc["claimed_at"] is None


@pytest.mark.asyncio
async def test_plain_movie_query_routes_to_menu_unrecognized_input(mongomock_db):
    """Replacement for removed _handle_text_movie_search: free-text resumes to menu_unrecognized_input."""
    from aiogram import Bot
    from aiogram.fsm.storage.memory import MemoryStorage

    from app.handlers import menu, subscription

    bot = Bot(token="123456789:AAE_example_bot_token_value_0123456789")
    bot.send_message = AsyncMock()
    bot._fsub_storage = MemoryStorage()

    with pytest.MonkeyPatch.context() as mp:
        unrecognized = AsyncMock()
        mp.setattr(menu, "menu_unrecognized_input", unrecognized)
        await subscription._resume_user_request(
            bot, 42, {"text": "Premalu", "message_id": 17}
        )

    assert unrecognized.await_count == 1
    resumed_message, _resumed_fsm = unrecognized.await_args.args
    assert resumed_message.text == "Premalu"
    await bot.session.close()
