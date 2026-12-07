"""Regression tests for not repeating FSub after a join request was received."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.services import subscription_service
from app.services.subscription_service import FSubChannel


class RequestedChannelRows:
    def scalars(self):
        return self

    def all(self):
        return [-100111]


@pytest.mark.asyncio
async def test_saved_join_request_satisfies_that_channel_without_prompting_again():
    channels = [
        FSubChannel(1, -100111, "Requested", "https://t.me/requested"),
        FSubChannel(2, -100222, "Still required", "https://t.me/still_required"),
    ]
    session = AsyncMock()
    session.execute.return_value = RequestedChannelRows()
    bot = AsyncMock()
    bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="left"))

    with patch.object(
        subscription_service,
        "get_configured_channels",
        new=AsyncMock(return_value=channels),
    ):
        configured, result = await subscription_service.verify_user_access(
            session, bot, user_id=42
        )

    assert configured == channels
    assert result.is_subscribed is False
    assert result.missing_channels == [channels[1]]
    bot.get_chat_member.assert_awaited_once_with(chat_id=-100222, user_id=42)


@pytest.mark.asyncio
async def test_join_status_lookup_overlaps_telegram_membership_calls():
    channels = [FSubChannel(1, -100111, "Channel", "https://t.me/channel")]
    database_started = asyncio.Event()
    telegram_started = asyncio.Event()

    class EmptyRows:
        def scalars(self):
            return self

        def all(self):
            return []

    session = AsyncMock()

    async def execute(_statement):
        database_started.set()
        await asyncio.wait_for(telegram_started.wait(), timeout=1)
        return EmptyRows()

    session.execute.side_effect = execute
    bot = AsyncMock()

    async def get_member(**_kwargs):
        telegram_started.set()
        await asyncio.wait_for(database_started.wait(), timeout=1)
        return SimpleNamespace(status="member")

    bot.get_chat_member.side_effect = get_member
    with patch.object(
        subscription_service,
        "get_configured_channels",
        new=AsyncMock(return_value=channels),
    ):
        configured, result = await asyncio.wait_for(
            subscription_service.verify_user_access(session, bot, user_id=42),
            timeout=2,
        )

    assert configured == channels
    assert result.is_subscribed is True
