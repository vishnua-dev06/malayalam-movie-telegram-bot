"""End-to-end MongoDB tests for sequential FSub flow and admin movie search."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.database.connection import get_session
from app.database.models import Movie
from app.services import fsub_request_service, movie_admin_service, subscription_service
from app.services.subscription_service import FSubChannel


@pytest.mark.asyncio
async def test_fsub_sequential_ch1_to_ch2_resumes_once_and_member_not_prompted(mongomock_db):
    ch1 = FSubChannel(1, -100111, "Channel 1", "https://t.me/+ch1")
    ch2 = FSubChannel(2, -100222, "Channel 2", "https://t.me/+ch2")
    channels = [ch1, ch2]
    user_id = 4242
    session_id = "sess-seq-1"

    bot = AsyncMock()
    # Non-member: not subscribed to either channel -> prompted with Channel 1
    bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="left"))
    with patch.object(subscription_service, "get_configured_channels", new=AsyncMock(return_value=channels)):
        async with get_session() as session:
            _, res = await subscription_service.verify_user_access(session, bot, user_id)
    assert res.is_subscribed is False
    assert res.missing_channels == [ch1, ch2]

    # Store original request and both pending channel rows
    async with get_session() as session:
        await fsub_request_service.store_original_request(
            session, user_id, session_id, {"text": "🎬 Malayalam Latest Movies"}
        )
        await fsub_request_service.ensure_pending_request(
            session, bot, user_id, ch1.channel_id, {"fsub_request_message_id": 10}, session_id
        )
        await fsub_request_service.ensure_pending_request(
            session, bot, user_id, ch2.channel_id, {"fsub_request_message_id": 10}, session_id
        )

        # Join request on Channel 1 -> advances to Channel 2, no continuation job yet
        p1 = await fsub_request_service.register_join_request(
            session, user_id, ch1.channel_id, [ch1.channel_id, ch2.channel_id]
        )
        assert p1.action == "advance"
        assert p1.next_channel_id == ch2.channel_id
        assert p1.job_created is False

        # Join request on Channel 2 -> completes and creates continuation job ONCE
        p2 = await fsub_request_service.register_join_request(
            session, user_id, ch2.channel_id, [ch1.channel_id, ch2.channel_id]
        )
        assert p2.action == "complete"
        assert p2.job_created is True

        # Duplicate join request on Channel 2 does NOT create a second job
        p3 = await fsub_request_service.register_join_request(
            session, user_id, ch2.channel_id, [ch1.channel_id, ch2.channel_id]
        )
        assert p3.job_created is False

    job_count = await mongomock_db.fsub_continuation_jobs.count_documents(
        {"telegram_id": user_id, "session_id": session_id}
    )
    assert job_count == 1

    # Member is not prompted
    bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="member"))
    with patch.object(subscription_service, "get_configured_channels", new=AsyncMock(return_value=channels)):
        async with get_session() as session:
            _, member_res = await subscription_service.verify_user_access(session, bot, user_id=7777)
    assert member_res.is_subscribed is True
    assert member_res.missing_channels == []


@pytest.mark.asyncio
async def test_edit_and_delete_movie_search_returns_results(mongomock_db):
    now = datetime.now(UTC)
    await mongomock_db.movies.insert_many(
        [
            {
                "id": 1,
                "title": "Premalu",
                "release_year": 2024,
                "category_id": 1,
                "is_active": True,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": 2,
                "title": "Aavesham",
                "release_year": 2024,
                "category_id": 1,
                "is_active": True,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": 3,
                "title": "Premalu Deleted",
                "release_year": 2024,
                "category_id": 1,
                "is_active": False,
                "created_at": now,
                "updated_at": now,
            },
        ]
    )

    async with get_session() as session:
        result = await movie_admin_service.search_movies_for_admin(
            session=session, query="Premalu", page=1, page_size=6
        )

    assert result.total_count == 1
    assert len(result.items) == 1
    assert isinstance(result.items[0], Movie)
    assert result.items[0].title == "Premalu"
