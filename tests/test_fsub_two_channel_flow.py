"""Two-channel FSub: second join request must close the prompt and continue."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio

pytest.importorskip("aiosqlite")
pytestmark = pytest.mark.asyncio

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.database.base import Base
from app.database.models.fsub import FSubContinuationJob, FSubPendingRequest, UserFSubStatus
from app.handlers import subscription as sub_handlers
from app.services import fsub_request_service as svc
from app.services.subscription_service import FSubChannel

CH1 = FSubChannel(slot=1, channel_id=-100111, title="One", invite_url="https://t.me/one")
CH2 = FSubChannel(slot=2, channel_id=-100222, title="Two", invite_url="https://t.me/two")
UID = 4242
BOT_ID = 777


@pytest_asyncio.fixture
async def factory():
    engine = create_async_engine(
        "sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    yield maker
    await engine.dispose()


def _bot():
    bot = MagicMock()
    bot.id = BOT_ID
    bot.delete_message = AsyncMock()
    bot.edit_message_text = AsyncMock()
    return bot


def _event(bot, channel_id):
    return SimpleNamespace(
        from_user=SimpleNamespace(id=UID), chat=SimpleNamespace(id=channel_id), bot=bot
    )


def _patches(maker, channels):
    @asynccontextmanager
    async def _get_session():
        async with maker() as session:
            yield session
            await session.commit()

    return (
        patch.object(sub_handlers, "get_session", _get_session),
        patch.object(sub_handlers.subscription_service, "get_configured_channels", AsyncMock(return_value=channels)),
        patch.object(sub_handlers.subscription_service, "maybe_rotate_fsub_channel", AsyncMock(return_value=False)),
    )


async def _make_session(maker, session_id=f"fb{BOT_ID}_{UID}_1", message_id=55, text="Premalu"):
    async with maker() as session:
        await svc.create_fsub_session(
            session, UID, session_id,
            {"type": "menu_action", "text": text, "message_id": 1, "session_id": session_id},
            [CH1.channel_id, CH2.channel_id],
        )
        await svc.set_session_message_id(session, UID, session_id, message_id)
        await session.commit()
    return session_id


async def _jobs(maker):
    async with maker() as session:
        return (await session.execute(select(FSubContinuationJob))).scalars().all()


async def test_second_join_request_closes_prompt_and_queues_continuation(factory):
    sid = await _make_session(factory)
    bot = _bot()
    p1, p2, p3 = _patches(factory, [CH1, CH2])
    with p1, p2, p3:
        await sub_handlers.handle_chat_join_request(_event(bot, CH1.channel_id), None)
        # first request: prompt moves to channel 2, nothing is finished yet
        assert bot.edit_message_text.await_count == 1
        assert bot.delete_message.await_count == 0
        assert await _jobs(factory) == []

        await sub_handlers.handle_chat_join_request(_event(bot, CH2.channel_id), None)
    bot.delete_message.assert_awaited_once_with(chat_id=UID, message_id=55)
    jobs = await _jobs(factory)
    assert len(jobs) == 1 and jobs[0].session_id == sid and jobs[0].state == "READY"


async def test_requests_in_reverse_order_and_duplicates_create_one_job(factory):
    await _make_session(factory)
    bot = _bot()
    p1, p2, p3 = _patches(factory, [CH1, CH2])
    with p1, p2, p3:
        await sub_handlers.handle_chat_join_request(_event(bot, CH2.channel_id), None)
        await sub_handlers.handle_chat_join_request(_event(bot, CH1.channel_id), None)
        await sub_handlers.handle_chat_join_request(_event(bot, CH1.channel_id), None)
    assert len(await _jobs(factory)) == 1


async def test_second_request_is_not_blocked_by_first_requests_telegram_call(factory):
    """The first request's confirmation is committed before its slow prompt edit.

    This is the old failure: the confirmation sat in an open transaction while
    Telegram was called, so a second request saw channel 1 as still missing and
    nobody queued the continuation.
    """
    await _make_session(factory)
    bot = _bot()
    edit_started, release_edit = asyncio.Event(), asyncio.Event()

    async def _slow_edit(**_kwargs):
        edit_started.set()
        await release_edit.wait()

    bot.edit_message_text = AsyncMock(side_effect=_slow_edit)
    p1, p2, p3 = _patches(factory, [CH1, CH2])
    with p1, p2, p3:
        first = asyncio.create_task(
            sub_handlers.handle_chat_join_request(_event(bot, CH1.channel_id), None)
        )
        await asyncio.wait_for(edit_started.wait(), timeout=5)
        await sub_handlers.handle_chat_join_request(_event(bot, CH2.channel_id), None)
        # second request finished while the first one's Telegram call is still pending
        assert not first.done()
        assert len(await _jobs(factory)) == 1
        bot.delete_message.assert_awaited_once_with(chat_id=UID, message_id=55)
        release_edit.set()
        await first
    assert len(await _jobs(factory)) == 1


async def test_join_request_without_live_prompt_is_recorded_for_verification(factory):
    bot = _bot()
    p1, p2, p3 = _patches(factory, [CH1, CH2])
    with p1, p2, p3:
        await sub_handlers.handle_chat_join_request(_event(bot, CH2.channel_id), None)
    async with factory() as session:
        row = (await session.execute(select(UserFSubStatus))).scalars().one()
    assert (row.telegram_id, row.channel_id, row.status) == (UID, CH2.channel_id, "CONFIRMED")
    assert await _jobs(factory) == []


async def test_new_session_supersedes_old_prompt(factory):
    await _make_session(factory, session_id=f"fb{BOT_ID}_{UID}_1", message_id=55)
    async with factory() as session:
        old = await svc.create_fsub_session(
            session, UID, f"fb{BOT_ID}_{UID}_2", {"text": "x"}, [CH1.channel_id]
        )
    assert old == [55]
    async with factory() as session:
        active = await svc.get_active_session(session, UID)
        stale = (await session.execute(select(FSubPendingRequest).where(
            FSubPendingRequest.session_id == f"fb{BOT_ID}_{UID}_1",
            FSubPendingRequest.completed_at.is_(None),
        ))).scalars().all()
    assert active == f"fb{BOT_ID}_{UID}_2"
    assert stale == []


async def test_ready_jobs_are_only_claimed_by_the_bot_that_made_them(factory):
    now = datetime.now(timezone.utc)
    async with factory() as session:
        for sid in ("fb777_1_1", "fb888_2_1", "fsub_3_1"):
            session.add(FSubContinuationJob(
                job_id=sid, telegram_id=1, session_id=sid, original_request="{}",
                channel_ids="[]", state="READY", created_at=now,
            ))
        await session.commit()
        mine = await svc.get_ready_continuation_jobs(session, limit=10, bot_id=777)
        everything = await svc.get_ready_continuation_jobs(session, limit=10)
    assert sorted(j["session_id"] for j in mine) == ["fb777_1_1", "fsub_3_1"]
    assert len(everything) == 3
