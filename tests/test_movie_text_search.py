"""Regressions verifying user-facing text movie search has been removed."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.handlers import menu, movies


class FakeState:
    def __init__(self):
        self.data = {}
        self.state = None

    async def update_data(self, data):
        self.data.update(data)

    async def get_data(self):
        return dict(self.data)

    async def set_state(self, state):
        self.state = state


@pytest.mark.asyncio
async def test_user_movie_search_handler_removed():
    assert not hasattr(movies, "show_search_results")


@pytest.mark.asyncio
async def test_unrecognized_menu_text_prompts_menu_navigation_without_searching():
    message = SimpleNamespace(
        text="Premalu",
        from_user=SimpleNamespace(id=1001),
        bot=SimpleNamespace(_public_clone=True),
        answer=AsyncMock(),
    )
    state = FakeState()
    with patch.object(menu, "_is_user_admin", AsyncMock(return_value=False)):
        await menu.menu_unrecognized_input(message, state)

    message.answer.assert_awaited_once()
    reply_text = message.answer.await_args.args[0]
    assert "menu buttons" in reply_text.lower()
