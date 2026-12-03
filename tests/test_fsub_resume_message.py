"""Ensure replayed FSub messages are mounted to the bot for replies."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from aiogram.fsm.storage.memory import MemoryStorage

from app.handlers.subscription import _resume_user_request
from app.keyboards.navigation import BTN_MALAYALAM_LATEST


@pytest.mark.asyncio
async def test_replayed_message_can_reply_through_bot():
    storage = MemoryStorage()
    methods = []

    async def execute_method(method, *args, **kwargs):
        methods.append(method)
        return True

    bot = AsyncMock(side_effect=execute_method)
    bot.id = 12345
    bot._fsub_storage = storage

    async def reply_from_resumed_handler(message, state):
        await message.answer("Resumed category action")

    try:
        with patch(
            "app.handlers.menu.menu_malayalam_latest",
            new=AsyncMock(side_effect=reply_from_resumed_handler),
        ) as latest:
            await _resume_user_request(
                bot,
                42,
                {"text": BTN_MALAYALAM_LATEST, "message_id": 10},
            )

        latest.assert_awaited_once()
        assert len(methods) == 1
        assert methods[0].text == "Resumed category action"
    finally:
        await storage.close()
