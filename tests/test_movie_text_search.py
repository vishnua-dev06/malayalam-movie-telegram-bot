"""Regressions for typed movie search and its reply-keyboard pagination."""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.handlers import movies
from app.keyboards.movie_list import get_movie_list_keyboard
from app.services.catalogue_service import PaginationResult
from app.states.catalogue import NavigationContext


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
async def test_typed_search_uses_pagination_result_and_saves_query():
    movie = SimpleNamespace(id=42, title="Premalu", release_year=2024)
    result = PaginationResult(
        items=[movie], total_count=1, page=1, page_size=20, total_pages=1
    )

    @asynccontextmanager
    async def fake_session():
        yield object()

    message = SimpleNamespace(answer=AsyncMock())
    state = FakeState()
    with (
        patch.object(movies, "get_session", fake_session),
        patch.object(movies.subscription_service, "get_auto_filter_enabled", AsyncMock(return_value=True)),
        patch.object(movies, "get_catalogue_display_settings", AsyncMock(return_value=(20, 2))),
        patch.object(movies, "search_movies", AsyncMock(return_value=result)),
    ):
        await movies.show_search_results(message, state, "  Premalu  ")

    nav = NavigationContext.from_dict(state.data)
    assert nav.search_query == "Premalu"
    assert nav.displayed_movies == {"🎬 Premalu (2024)": 42}
    assert state.state == movies.CatalogueStates.BROWSING_MOVIES
    markup = message.answer.await_args.kwargs["reply_markup"]
    assert markup == get_movie_list_keyboard(result, "search", 0, 2)


@pytest.mark.asyncio
async def test_search_pagination_reuses_saved_query():
    message = SimpleNamespace(answer=AsyncMock())
    state = FakeState()
    await state.update_data(
        NavigationContext(category_slug="search", category_id=0, search_query="Premalu").to_dict()
    )
    with patch.object(movies, "show_search_results", new=AsyncMock()) as search:
        await movies.show_movies(message, state, page=2)
    search.assert_awaited_once_with(message, state, "Premalu", page=2)
