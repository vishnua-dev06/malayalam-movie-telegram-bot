"""Regression tests for catalogue navigation, FSM routing, and admin button isolation."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Chat, Message, Update, User

from app.core.constants import AdminRole
from app.database.models import Admin, Category, Movie
from app.handlers import setup_routers
from app.keyboards.navigation import (
    BTN_GO_BACK,
    BTN_MAIN_MENU,
    BTN_MALAYALAM_DUBBED,
    BTN_MALAYALAM_LATEST,
    BTN_NEXT_PAGE,
    BTN_PREV_PAGE,
)
from app.middlewares.subscription import _ADMIN_STATES, _EXEMPT
from app.services.catalogue_service import PaginationResult
from app.states.admin import AdminMgmtStates
from app.states.catalogue import CatalogueStates, NavigationContext
from app.states.movie import MovieAddStates, MovieDeleteStates
from tests.test_stage3_admin_approval import _detach_routers


class _DummySessionCtx:
    async def __aenter__(self):
        return SimpleNamespace(commit=AsyncMock(), rollback=AsyncMock(), flush=AsyncMock())

    async def __aexit__(self, *_args):
        return False


def _setup_dp():
    sent: list[dict] = []

    class _FakeSession:
        async def __call__(self, _bot, method, timeout=None):
            sent.append({
                "method": type(method).__name__,
                "text": getattr(method, "text", None),
                "reply_markup": getattr(method, "reply_markup", None),
            })
            return Message(
                message_id=len(sent),
                date=datetime.now(timezone.utc),
                chat=Chat(id=getattr(method, "chat_id", 1), type="private"),
                text=getattr(method, "text", "ok"),
            )

        async def close(self):
            return None

    bot = Bot(
        token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
        session=_FakeSession(),  # type: ignore[arg-type]
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=MemoryStorage())
    root = setup_routers()
    dp.include_router(root)
    return dp, root, bot, sent


def _msg(uid: int, text: str, update_id: int) -> Update:
    return Update(
        update_id=update_id,
        message=Message(
            message_id=update_id,
            date=datetime.now(timezone.utc),
            chat=Chat(id=uid, type="private"),
            from_user=User(id=uid, is_bot=False, first_name="Test"),
            text=text,
        ),
    )


def test_middleware_admin_states_and_exempt_commands_match_real_groups():
    for prefix in ("MovieAddStates:", "MovieEditStates:", "MovieDeleteStates:", "CloneRegistration:", "AdminMgmtStates:", "PendingApprovalStates:"):
        assert prefix in _ADMIN_STATES
    for cmd in ("/addmovie", "/editmovie", "/deletemovie", "/cancel", "/admin", "/start", "/menu"):
        assert cmd in _EXEMPT


def test_navigation_context_sanitizes_corrupted_values():
    nav = NavigationContext.from_dict({
        "category_id": "2",
        "year": "bad",
        "page": -5,
        "displayed_years": {"📅 2026": "2026", "bad": "nope"},
        "displayed_movies": "not-a-dict",
    })
    assert nav.category_id == 2
    assert nav.year is None
    assert nav.page == 1
    assert nav.displayed_years == {"📅 2026": 2026}
    assert nav.displayed_movies == {}


@pytest.mark.asyncio
async def test_category_year_movie_list_pagination_and_back_preserve_context():
    dp, root, bot, sent = _setup_dp()
    cat = Category(id=1, name="Malayalam Movies", slug="malayalam-movies", is_active=True)
    m1 = Movie(id=10, title="Movie One", release_year=2026, is_active=True)
    m2 = Movie(id=11, title="Movie Two", release_year=2026, is_active=True)
    pag_p1 = PaginationResult(items=[m1], total_count=2, page=1, page_size=1, total_pages=2)
    pag_p2 = PaginationResult(items=[m2], total_count=2, page=2, page_size=1, total_pages=2)

    async def _fake_movies(_session, cat_id, year, page, _page_size):
        assert cat_id == 1
        assert year == 2026
        return pag_p2 if page == 2 else pag_p1

    try:
        with (
            patch("app.handlers.menu.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.years.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.movies.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.menu.catalogue_service.get_category_by_slug", AsyncMock(return_value=cat)),
            patch("app.handlers.years.get_available_years", AsyncMock(return_value=[2026, 2025])),
            patch("app.handlers.movies.get_catalogue_display_settings", AsyncMock(return_value=(1, 2))),
            patch("app.handlers.movies.get_movies_by_category_and_year", side_effect=_fake_movies),
        ):
            uid = 4100
            ctx = dp.fsm.get_context(bot=bot, chat_id=uid, user_id=uid)
            await ctx.set_state(CatalogueStates.MAIN_MENU)

            await dp.feed_update(bot, _msg(uid, BTN_MALAYALAM_LATEST, 1))
            assert await ctx.get_state() == CatalogueStates.BROWSING_YEAR.state
            assert (await ctx.get_data())["category_id"] == 1

            await dp.feed_update(bot, _msg(uid, "📅 2026", 2))
            assert await ctx.get_state() == CatalogueStates.BROWSING_MOVIES.state
            assert (await ctx.get_data())["page"] == 1
            assert "🎬 Movie One (2026)" in (await ctx.get_data())["displayed_movies"]

            await dp.feed_update(bot, _msg(uid, BTN_NEXT_PAGE, 3))
            assert (await ctx.get_data())["page"] == 2
            assert (await ctx.get_data())["category_id"] == 1
            assert (await ctx.get_data())["year"] == 2026

            await dp.feed_update(bot, _msg(uid, BTN_PREV_PAGE, 4))
            assert (await ctx.get_data())["page"] == 1

            await dp.feed_update(bot, _msg(uid, BTN_GO_BACK, 5))
            assert await ctx.get_state() == CatalogueStates.BROWSING_YEAR.state
            assert (await ctx.get_data())["category_id"] == 1
    finally:
        _detach_routers(root)


@pytest.mark.asyncio
async def test_year_selection_handles_missing_context_invalid_and_unicode_digit():
    dp, root, bot, sent = _setup_dp()
    try:
        with (
            patch("app.handlers.menu.admin_service.is_admin_for_menu", AsyncMock(return_value=False)),
            patch("app.handlers.years.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.years.get_available_years", AsyncMock(return_value=[2026])),
        ):
            uid = 4200
            ctx = dp.fsm.get_context(bot=bot, chat_id=uid, user_id=uid)

            # Missing category_id -> single clean session expired message back to Main Menu
            await ctx.set_state(CatalogueStates.BROWSING_YEAR)
            await ctx.set_data({"category_id": None, "displayed_years": {}})
            await dp.feed_update(bot, _msg(uid, "📅 2026", 1))
            assert await ctx.get_state() == CatalogueStates.MAIN_MENU.state
            assert "Session expired" in sent[-1]["text"]

            # Unicode superscript digit '²' must not crash with ValueError
            await ctx.set_state(CatalogueStates.BROWSING_YEAR)
            await ctx.set_data({"category_id": 1, "category_slug": "malayalam-movies", "displayed_years": {"📅 2026": 2026}})
            await dp.feed_update(bot, _msg(uid, "²", 2))
            assert await ctx.get_state() == CatalogueStates.BROWSING_YEAR.state
            assert any("valid year" in (m["text"] or "").lower() for m in sent[-2:])
    finally:
        _detach_routers(root)


@pytest.mark.asyncio
async def test_add_movie_works_from_browsing_states_and_never_opens_public_year_menu():
    dp, root, bot, sent = _setup_dp()
    owner = Admin(id=1, telegram_id=9001, role=AdminRole.OWNER.value, is_active=True)
    try:
        with (
            patch("app.handlers.admin_movie.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.admin_movie.guard_admin", AsyncMock(return_value=owner)),
            patch("app.handlers.admin_movie.audit_service.log_audit_event", AsyncMock()),
        ):
            for idx, start_state in enumerate(
                (None, CatalogueStates.MAIN_MENU, CatalogueStates.BROWSING_YEAR, CatalogueStates.BROWSING_MOVIES, AdminMgmtStates.menu),
                start=1,
            ):
                uid = 9001
                ctx = dp.fsm.get_context(bot=bot, chat_id=uid, user_id=uid)
                await ctx.set_state(start_state)
                await ctx.set_data({"category_id": 1, "year": 2026})
                await dp.feed_update(bot, _msg(uid, "🎬 Add Movie", idx))
                assert await ctx.get_state() == MovieAddStates.waiting_for_title.state
                assert "Step 1/6: Title" in sent[-1]["text"]
    finally:
        _detach_routers(root)


@pytest.mark.asyncio
async def test_non_admin_blocked_from_add_movie_and_confirm_delete_ignored_outside_state():
    dp, root, bot, sent = _setup_dp()
    try:
        with (
            patch("app.handlers.admin_movie.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.admin_movie.guard_admin", AsyncMock(return_value=None)),
            patch("app.handlers.menu.admin_service.is_admin_for_menu", AsyncMock(return_value=False)),
        ):
            uid = 4300
            ctx = dp.fsm.get_context(bot=bot, chat_id=uid, user_id=uid)
            await ctx.set_state(CatalogueStates.MAIN_MENU)
            await dp.feed_update(bot, _msg(uid, "/addmovie", 1))
            assert await ctx.get_state() == CatalogueStates.MAIN_MENU.state

            # Outside MovieDeleteStates.confirming, BTN_CONFIRM_DELETE must NOT trigger delete handler
            sent.clear()
            await dp.feed_update(bot, _msg(uid, "🗑 CONFIRM DELETE", 2))
            assert not any("No movie is currently selected for deletion" in (m["text"] or "") for m in sent)
    finally:
        _detach_routers(root)


@pytest.mark.asyncio
async def test_empty_catalogue_and_db_failure_keep_working_navigation():
    dp, root, bot, sent = _setup_dp()
    cat = Category(id=2, name="Malayalam Dubbed Movies", slug="malayalam-dubbed", is_active=True)
    try:
        with (
            patch("app.handlers.menu.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.years.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.movies.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.menu.catalogue_service.get_category_by_slug", AsyncMock(return_value=cat)),
            patch("app.handlers.years.get_available_years", AsyncMock(return_value=[])),
            patch("app.handlers.movies.get_catalogue_display_settings", AsyncMock(side_effect=RuntimeError("db down"))),
        ):
            uid = 4400
            ctx = dp.fsm.get_context(bot=bot, chat_id=uid, user_id=uid)
            await ctx.set_state(CatalogueStates.MAIN_MENU)

            # Empty dubbed category keeps Go Back + Main Menu keyboard
            await dp.feed_update(bot, _msg(uid, BTN_MALAYALAM_DUBBED, 1))
            assert await ctx.get_state() == CatalogueStates.BROWSING_YEAR.state
            assert "No movies are currently available" in sent[-1]["text"]
            btns = [b.text for row in sent[-1]["reply_markup"].keyboard for b in row]
            assert BTN_GO_BACK in btns and BTN_MAIN_MENU in btns

            # Movie DB failure also provides working Go Back + Main Menu keyboard
            await ctx.set_state(CatalogueStates.BROWSING_MOVIES)
            await ctx.set_data({"category_id": 2, "year": 2026})
            await dp.feed_update(bot, _msg(uid, BTN_NEXT_PAGE, 2))
            assert "Unable to load movies" in sent[-1]["text"]
            btns = [b.text for row in sent[-1]["reply_markup"].keyboard for b in row]
            assert BTN_GO_BACK in btns and BTN_MAIN_MENU in btns
    finally:
        _detach_routers(root)


@pytest.mark.asyncio
async def test_add_movie_full_fsm_progression_through_confirmation():
    dp, root, bot, sent = _setup_dp()
    owner = Admin(id=1, telegram_id=9002, role=AdminRole.OWNER.value, is_active=True)
    cat = Category(id=1, name="Malayalam Movies", slug="malayalam-movies", is_active=True)
    saved_movie = Movie(id=55, title="Premalu", release_year=2024, category_id=1, is_active=True)

    class _FakeSession:
        async def get(self, model, ident):
            return cat if model is Category and ident == 1 else None

        async def commit(self):
            return None

        async def rollback(self):
            return None

        async def flush(self):
            return None

    class _SessionCtx:
        async def __aenter__(self):
            return _FakeSession()

        async def __aexit__(self, *_args):
            return False

    try:
        with (
            patch("app.handlers.admin_movie.get_session", side_effect=lambda: _SessionCtx()),
            patch("app.handlers.admin_movie.guard_admin", AsyncMock(return_value=owner)),
            patch("app.handlers.admin_movie.audit_service.log_audit_event", AsyncMock()),
            patch("app.handlers.admin_movie.catalogue_service.get_active_categories", AsyncMock(return_value=[cat])),
            patch("app.handlers.admin_movie.movie_admin_service.create_movie", AsyncMock(return_value=(True, "ok", saved_movie))) as mock_create,
        ):
            uid = 9002
            ctx = dp.fsm.get_context(bot=bot, chat_id=uid, user_id=uid)

            await dp.feed_update(bot, _msg(uid, "/addmovie", 1))
            assert await ctx.get_state() == MovieAddStates.waiting_for_title.state

            await dp.feed_update(bot, _msg(uid, "Premalu", 2))
            assert await ctx.get_state() == MovieAddStates.waiting_for_description.state

            await dp.feed_update(bot, _msg(uid, "⏭ Skip Description", 3))
            assert await ctx.get_state() == MovieAddStates.waiting_for_year.state

            await dp.feed_update(bot, _msg(uid, "2024", 4))
            assert await ctx.get_state() == MovieAddStates.waiting_for_category.state

            await dp.feed_update(bot, _msg(uid, "📁 Malayalam Movies", 5))
            assert await ctx.get_state() == MovieAddStates.waiting_for_poster.state

            await dp.feed_update(bot, _msg(uid, "⏭ Skip Poster", 6))
            assert await ctx.get_state() == MovieAddStates.waiting_for_upload_choice.state

            await dp.feed_update(bot, _msg(uid, "⏭ Skip Files", 7))
            assert await ctx.get_state() == MovieAddStates.waiting_for_confirmation.state

            await dp.feed_update(bot, _msg(uid, "✅ Confirm & Save", 8))
            assert await ctx.get_state() is None
            mock_create.assert_awaited_once()
            passed_data = mock_create.await_args.kwargs["data"]
            assert passed_data["title"] == "Premalu"
            assert passed_data["release_year"] == 2024
            assert passed_data["category_id"] == 1
    finally:
        _detach_routers(root)


def test_pending_approval_matchers_require_exact_emoji_labels():
    from app.handlers.admin_pending_approval import (
        _is_add_movie_action,
        _is_confirm_existing_action,
        _is_reject_upload_action,
        _is_review_movie_action,
        _is_select_existing_action,
    )

    assert _is_add_movie_action("Add Movie") is False
    assert _is_add_movie_action("✅ Add Movie") is True
    assert _is_confirm_existing_action("Confirm Existing Movie") is False
    assert _is_confirm_existing_action("✅ Confirm Existing Movie") is True
    assert _is_review_movie_action("Review Movie") is False
    assert _is_review_movie_action("🔍 Review Movie") is True
    assert _is_select_existing_action("Select Existing Movie") is False
    assert _is_select_existing_action("🔍 Select Existing Movie") is True
    assert _is_reject_upload_action("Reject Upload") is False
    assert _is_reject_upload_action("❌ Reject Upload") is True


@pytest.mark.asyncio
async def test_edit_and_delete_pagination_recover_from_empty_search_query():
    from app.states.movie import MovieEditStates

    dp, root, bot, sent = _setup_dp()
    try:
        uid = 9003
        ctx = dp.fsm.get_context(bot=bot, chat_id=uid, user_id=uid)

        await ctx.set_state(MovieEditStates.selecting_movie)
        await ctx.set_data({"search_query": "", "current_page": 2})
        await dp.feed_update(bot, _msg(uid, "➡️ Next", 1))
        assert await ctx.get_state() == MovieEditStates.waiting_for_search_query.state
        assert "expired" in sent[-1]["text"].lower()

        await ctx.set_state(MovieDeleteStates.selecting_movie)
        await ctx.set_data({"search_query": "", "search_page": 2})
        await dp.feed_update(bot, _msg(uid, "⬅️ PREVIOUS", 2))
        assert await ctx.get_state() == MovieDeleteStates.waiting_for_search_query.state
        assert "expired" in sent[-1]["text"].lower()
    finally:
        _detach_routers(root)
