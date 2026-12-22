"""Regression tests for not repeating FSub after a join request was received."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.database.connection import get_session
from app.services import subscription_service
from app.services.subscription_service import FSubChannel


@pytest.mark.asyncio
async def test_saved_join_request_satisfies_that_channel_without_prompting_again(mongomock_db):
    channels = [
        FSubChannel(1, -100111, "Requested", "https://t.me/requested"),
        FSubChannel(2, -100222, "Still required", "https://t.me/still_required"),
    ]
    await mongomock_db.user_fsub_status.insert_one(
        {
            "telegram_id": 42,
            "channel_id": -100111,
            "status": "CONFIRMED",
            "session_id": "s1",
            "updated_at": datetime.now(UTC),
        }
    )
    bot = AsyncMock()
    bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="left"))

    with patch.object(
        subscription_service,
        "get_configured_channels",
        new=AsyncMock(return_value=channels),
    ):
        async with get_session() as session:
            configured, result = await subscription_service.verify_user_access(
                session, bot, user_id=42
            )

    assert configured == channels
    assert result.is_subscribed is False
    assert result.missing_channels == [channels[1]]
    bot.get_chat_member.assert_any_await(chat_id=-100222, user_id=42)


@pytest.mark.asyncio
async def test_member_is_not_prompted_and_non_member_gets_prompt(mongomock_db):
    channels = [FSubChannel(1, -100111, "Channel", "https://t.me/channel")]
    bot = AsyncMock()
    bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="member"))

    with patch.object(
        subscription_service,
        "get_configured_channels",
        new=AsyncMock(return_value=channels),
    ):
        async with get_session() as session:
            _, member_result = await subscription_service.verify_user_access(
                session, bot, user_id=42
            )
    assert member_result.is_subscribed is True
    assert member_result.missing_channels == []

    bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="left"))
    with patch.object(
        subscription_service,
        "get_configured_channels",
        new=AsyncMock(return_value=channels),
    ):
        async with get_session() as session:
            _, non_member_result = await subscription_service.verify_user_access(
                session, bot, user_id=99
            )
    assert non_member_result.is_subscribed is False
    assert non_member_result.missing_channels == [channels[0]]


@pytest.mark.asyncio
async def test_join_status_lookup_overlaps_telegram_membership_calls(mongomock_db):
    channels = [FSubChannel(1, -100111, "Channel", "https://t.me/channel")]
    await mongomock_db.user_fsub_status.insert_one(
        {
            "telegram_id": 42,
            "channel_id": -100111,
            "status": "CONFIRMED",
            "session_id": "s1",
            "updated_at": datetime.now(UTC),
        }
    )
    bot = AsyncMock()
    bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="member"))

    with patch.object(
        subscription_service,
        "get_configured_channels",
        new=AsyncMock(return_value=channels),
    ):
        async with get_session() as session:
            configured, result = await asyncio.wait_for(
                subscription_service.verify_user_access(session, bot, user_id=42),
                timeout=2,
            )

    assert configured == channels
    assert result.is_subscribed is True
