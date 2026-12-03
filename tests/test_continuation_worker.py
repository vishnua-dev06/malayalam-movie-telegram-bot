"""Regression coverage for durable FSub continuation jobs."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.dialects import postgresql

from app.database.models.fsub import FSubContinuationJob, FSubOutbox
from app.services.fsub_request_service import (
    claim_continuation_job,
    create_continuation_job,
    mark_continuation_failed,
    recover_abandoned_continuation_jobs,
)
from app.services.fsub_worker import wake_continuation_worker


class _Rows:
    def __init__(self, row=None, rowcount=1):
        self.row = row
        self.rowcount = rowcount

    def mappings(self):
        return self

    def first(self):
        return self.row


def test_join_request_can_wake_worker_without_waiting_for_poll_interval():
    event = asyncio.Event()
    bot = SimpleNamespace(_fsub_continuation_wakeup=event)

    assert wake_continuation_worker(bot)
    assert event.is_set()


def test_orm_models_match_migration_015_columns_and_indexes():
    job = FSubContinuationJob.__table__
    outbox = FSubOutbox.__table__

    assert list(job.columns.keys()) == [
        "job_id", "telegram_id", "session_id", "original_request", "channel_ids",
        "state", "created_at", "claimed_at", "completed_at", "attempts", "max_attempts",
    ]
    assert list(outbox.columns.keys()) == [
        "outbox_id", "telegram_id", "session_id", "original_request", "channel_ids",
        "state", "created_at", "processed_at", "success",
    ]
    assert "ix_fsub_continuation_jobs_state_created" in {i.name for i in job.indexes}
    assert "ix_fsub_outbox_state_created" in {i.name for i in outbox.indexes}
    assert job.c.job_id.type.length == 36
    assert job.c.telegram_id.type.python_type is int


@pytest.mark.asyncio
async def test_job_creation_starts_ready_and_can_join_callers_transaction():
    session = AsyncMock()
    session.add = lambda job: setattr(session, "added_job", job)

    job_id = await create_continuation_job(
        session, 42, "session-1", {"text": "Premalu"}, {-100123}, commit=False
    )

    assert session.added_job.job_id == job_id
    assert session.added_job.state == "READY"
    assert not session.commit.await_count


@pytest.mark.asyncio
async def test_claim_is_a_single_conditional_ready_to_processing_update():
    result = _Rows({
        "job_id": "job-1", "telegram_id": 42, "session_id": "session-1",
        "original_request": '{"text":"Premalu"}', "channel_ids": "[-100123]",
    })
    session = AsyncMock()
    session.execute.return_value = result

    claimed = await claim_continuation_job(session, "job-1")

    sql = str(session.execute.await_args.args[0].compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
    ))
    compact_sql = sql.replace(" ", "")
    assert "UPDATE fsub_continuation_jobs" in sql
    assert "state='READY'" in compact_sql
    assert "claimed_atISNULL" in compact_sql
    assert "state='PROCESSING'" in compact_sql
    assert claimed["original_request"] == {"text": "Premalu"}
    assert claimed["channel_ids"] == {-100123}
    assert session.commit.await_count == 1


@pytest.mark.asyncio
async def test_failed_jobs_return_to_ready_until_attempt_limit():
    session = AsyncMock()
    session.execute.return_value = _Rows(rowcount=1)

    assert await mark_continuation_failed(session, "job-1", retry=True)
    sql = str(session.execute.await_args.args[0].compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
    ))
    assert "state = 'PROCESSING'" in sql
    assert "max_attempts" in sql
    assert "READY" in sql and "FAILED" in sql
    assert "claimed_at=NULL" in sql.replace(" ", "")


@pytest.mark.asyncio
async def test_outbox_item_matches_pending_migration_lifecycle():
    from app.services.fsub_request_service import create_outbox_item, mark_outbox_processed

    session = AsyncMock()
    session.add = lambda item: setattr(session, "added_item", item)
    item_id = await create_outbox_item(
        session, 42, "session-1", {"text": "Premalu"}, {-100123}, commit=False
    )
    assert session.added_item.outbox_id == item_id
    assert session.added_item.state == "PENDING"
    assert session.added_item.original_request == '{"text": "Premalu"}'

    session.execute.return_value = _Rows(rowcount=1)
    assert await mark_outbox_processed(session, item_id)
    sql = str(session.execute.await_args.args[0].compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
    ))
    assert "PROCESSED" in sql and "success=true" in sql.replace(" ", "").lower()


@pytest.mark.asyncio
async def test_expired_processing_lease_is_released_for_retry():
    session = AsyncMock()
    session.execute.return_value = _Rows(rowcount=1)

    count = await recover_abandoned_continuation_jobs(session, lease=timedelta(seconds=30))

    sql = str(session.execute.await_args.args[0].compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
    ))
    assert count == 1
    assert "state = 'PROCESSING'" in sql
    assert "claimed_at <=" in sql
    assert "READY" in sql and "FAILED" in sql
    assert session.commit.await_count == 1


@pytest.mark.asyncio
async def test_plain_movie_query_is_routed_to_existing_search_handler():
    from aiogram import Bot
    from aiogram.fsm.storage.memory import MemoryStorage

    from app.handlers import subscription

    bot = Bot(token="123456789:AAE_example_bot_token_value_0123456789")
    bot.send_message = AsyncMock()
    bot._fsub_storage = MemoryStorage()

    with pytest.MonkeyPatch.context() as mp:
        resume_search = AsyncMock()
        mp.setattr(subscription, "_handle_text_movie_search", resume_search)
        await subscription._resume_user_request(bot, 42, {"text": "Premalu", "message_id": 17})

    assert resume_search.await_count == 1
    resumed_message, resumed_fsm, query = resume_search.await_args.args
    assert resumed_message.text == "Premalu"
    assert query == "Premalu"
    await bot.session.close()
