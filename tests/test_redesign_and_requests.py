"""Comprehensive test suite for the UI Redesign, Movie Request System, and ReplyKeyboard-only architecture."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram import Dispatcher
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Chat, KeyboardButton, Message, ReplyKeyboardMarkup, Update, User

from app.core.constants import AdminPermission, AdminRole, MovieRequestStatus
from app.database.models import Admin, Category, MediaItem, Movie, MovieRequest
from app.handlers import setup_routers
from app.keyboards.admin_menu import get_admin_dashboard_keyboard
from app.keyboards.main_menu import get_main_menu_keyboard
from app.keyboards.movie_list import get_movie_list_keyboard
from app.keyboards.navigation import (
    BTN_GO_BACK,
    BTN_HOW_TO_DOWNLOAD,
    BTN_MAIN_MENU,
    BTN_MALAYALAM_DUBBED,
    BTN_MALAYALAM_LATEST,
    BTN_MOVIE_REQUEST,
    BTN_MOVIE_REQUESTS_ADMIN,
)
from app.keyboards.year_menu import get_year_keyboard
from app.services.catalogue_service import PaginationResult
from app.services.media_service import build_media_delivery_caption
from app.states.catalogue import CatalogueStates
from app.states.movie_request import MovieRequestStates
from tests.test_stage3_admin_approval import _detach_routers


def _make_msg(user_id: int, text: str, update_id: int = 1) -> Update:
    msg = Message(
        message_id=update_id,
        date=datetime.now(timezone.utc),
        chat=Chat(id=user_id, type="private"),
        from_user=User(id=user_id, is_bot=False, first_name="Tester", username="tester"),
        text=text,
    )
    return Update(update_id=update_id, message=msg)


class _DummySessionCtx:
    async def __aenter__(self):
        return MagicMock()

    async def __aexit__(self, exc_type, exc, tb):
        return False


def _setup_dp():
    dp = Dispatcher(storage=MemoryStorage())
    root = setup_routers()
    dp.include_router(root)
    sent: list[dict] = []

    async def fake_bot_call(method, *args, **kwargs):
        sent.append(
            {
                "method": type(method).__name__,
                "text": getattr(method, "text", None) or getattr(method, "caption", None),
                "reply_markup": getattr(method, "reply_markup", None),
            }
        )
        return SimpleNamespace(message_id=len(sent))

    bot = AsyncMock(side_effect=fake_bot_call)
    bot.send_message = AsyncMock(side_effect=lambda **kw: sent.append({"method": "SendMessage", **kw}))
    bot.send_photo = AsyncMock(side_effect=lambda **kw: sent.append({"method": "SendPhoto", **kw}))
    bot.send_video = AsyncMock(side_effect=lambda **kw: sent.append({"method": "SendVideo", **kw}))
    bot.send_document = AsyncMock(side_effect=lambda **kw: sent.append({"method": "SendDocument", **kw}))
    bot.send_audio = AsyncMock(side_effect=lambda **kw: sent.append({"method": "SendAudio", **kw}))
    bot.copy_message = AsyncMock()
    bot.session = MagicMock()
    bot.session.close = AsyncMock()
    return dp, root, bot, sent


# ==============================================================================
# 1. Main Menu Layout & Routing Tests
# ==============================================================================


def test_main_menu_keyboard_layout():
    """Main menu keyboard has 3 prominent user buttons and optional admin button."""
    kb_user = get_main_menu_keyboard(is_admin=False)
    assert isinstance(kb_user, ReplyKeyboardMarkup)
    assert kb_user.resize_keyboard is True
    assert kb_user.is_persistent is True

    rows = [[btn.text for btn in row] for row in kb_user.keyboard]
    assert rows[0] == [BTN_MALAYALAM_LATEST]
    assert rows[1] == [BTN_MALAYALAM_DUBBED]
    assert rows[2] == [BTN_MOVIE_REQUEST, BTN_HOW_TO_DOWNLOAD]

    # Admin version includes 🔐 Admin Panel
    kb_admin = get_main_menu_keyboard(is_admin=True)
    admin_rows = [[btn.text for btn in row] for row in kb_admin.keyboard]
    assert admin_rows[0] == [BTN_MALAYALAM_LATEST]
    assert admin_rows[1] == [BTN_MALAYALAM_DUBBED]
    assert admin_rows[2] == [BTN_MOVIE_REQUEST, BTN_HOW_TO_DOWNLOAD]
    assert admin_rows[3] == ["🔐 Admin Panel"]


@pytest.mark.asyncio
async def test_main_menu_start_and_routing():
    """User /start command displays the 3-button main menu."""
    dp, root, bot, sent = _setup_dp()
    try:
        with (
            patch("app.handlers.menu.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.menu.user_service.upsert_user", AsyncMock()),
            patch("app.handlers.menu.admin_service.is_admin", AsyncMock(return_value=False)),
        ):
            uid = 1001
            await dp.feed_update(bot, _make_msg(uid, "/start", 1))

            assert len(sent) >= 1
            last = sent[-1]
            assert isinstance(last["reply_markup"], ReplyKeyboardMarkup)
            btn_texts = [b.text for r in last["reply_markup"].keyboard for b in r]
            assert BTN_MALAYALAM_LATEST in btn_texts
            assert BTN_MALAYALAM_DUBBED in btn_texts
            assert BTN_MOVIE_REQUEST in btn_texts
    finally:
        _detach_routers(root)


# ==============================================================================
# 2. Year Selection & Standalone Back Buttons
# ==============================================================================


def test_year_keyboard_standalone_back_rows():
    """Year keyboard has [⬅️ Go Back, 🏠 Main Menu] on row 0 and row -1, and 3 columns of years."""
    years = [2024, 2023, 2022, 2021, 2020]
    kb = get_year_keyboard(years, category_slug="malayalam-movies", page=1, page_size=12)
    assert isinstance(kb, ReplyKeyboardMarkup)

    # First row has Go Back and Home (Main Menu)
    assert [b.text for b in kb.keyboard[0]] == [BTN_GO_BACK, BTN_MAIN_MENU]

    # Middle rows are 3 columns max
    for row in kb.keyboard[1:-1]:
        assert len(row) <= 3

    # Last row has Go Back and Home (Main Menu)
    assert [b.text for b in kb.keyboard[-1]] == [BTN_GO_BACK, BTN_MAIN_MENU]


@pytest.mark.asyncio
async def test_year_back_returns_to_main_menu():
    """Tapping ⬅️ Go Back from Year Selection returns directly to Main Menu."""
    dp, root, bot, sent = _setup_dp()
    try:
        with (
            patch("app.handlers.years.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.menu.admin_service.is_admin", AsyncMock(return_value=False)),
        ):
            uid = 1002
            ctx = dp.fsm.get_context(bot=bot, chat_id=uid, user_id=uid)
            await ctx.set_state(CatalogueStates.BROWSING_YEAR)
            await ctx.update_data(current_state="browsing_year", category_id=1, category_slug="malayalam-movies")

            await dp.feed_update(bot, _make_msg(uid, BTN_GO_BACK, 1))

            assert await ctx.get_state() == CatalogueStates.MAIN_MENU.state
            last = sent[-1]
            btn_texts = [b.text for r in last["reply_markup"].keyboard for b in r]
            assert BTN_MALAYALAM_LATEST in btn_texts
    finally:
        _detach_routers(root)


# ==============================================================================
# 3. Movie List Selection & Context-Aware Back
# ==============================================================================


def test_movie_list_keyboard_standalone_back_rows():
    """Movie list keyboard has [⬅️ Go Back, 🏠 Main Menu] on row 0 and row -1, and 2 columns of movies."""
    movies = [
        Movie(id=1, title="Movie A", release_year=2024, is_active=True),
        Movie(id=2, title="Movie B", release_year=2024, is_active=True),
    ]
    pag = PaginationResult(items=movies, total_count=2, page=1, page_size=10, total_pages=1)
    kb = get_movie_list_keyboard(pag, category_slug="malayalam-movies", year=2024, movies_per_row=2)

    assert isinstance(kb, ReplyKeyboardMarkup)
    assert [b.text for b in kb.keyboard[0]] == [BTN_GO_BACK, BTN_MAIN_MENU]

    # Movie row has 2 columns
    assert len(kb.keyboard[1]) == 2
    assert "🎬 Movie A (2024)" in kb.keyboard[1][0].text

    # Last row has Go Back and Home (Main Menu)
    assert [b.text for b in kb.keyboard[-1]] == [BTN_GO_BACK, BTN_MAIN_MENU]


@pytest.mark.asyncio
async def test_home_button_navigates_directly_to_main_menu_from_anywhere():
    """Tapping 🏠 Main Menu jumps straight to Main Menu from movies, years, guide, and request steps."""
    from app.keyboards.movie_request import (
        get_request_cancel_keyboard,
        get_request_details_keyboard,
        get_request_language_keyboard,
        get_request_year_keyboard,
    )
    from app.keyboards.navigation import get_back_keyboard, get_go_back_keyboard

    for kb in (
        get_go_back_keyboard(),
        get_back_keyboard(),
        get_request_cancel_keyboard(),
        get_request_year_keyboard(),
        get_request_language_keyboard(),
        get_request_details_keyboard(),
    ):
        assert BTN_MAIN_MENU in [b.text for row in kb.keyboard for b in row]

    dp, root, bot, sent = _setup_dp()
    try:
        with patch("app.handlers.menu.admin_service.is_admin", AsyncMock(return_value=False)):
            for idx, (state_obj, data) in enumerate(
                [
                    (CatalogueStates.BROWSING_MOVIES, {"category_id": 1, "year": 2024}),
                    (CatalogueStates.BROWSING_YEAR, {"category_id": 1}),
                    (CatalogueStates.HOW_TO_DOWNLOAD, {}),
                    (MovieRequestStates.waiting_for_language, {"req_title": "Test"}),
                ],
                start=1,
            ):
                uid = 3000 + idx
                ctx = dp.fsm.get_context(bot=bot, chat_id=uid, user_id=uid)
                await ctx.set_state(state_obj)
                await ctx.update_data(**data)

                await dp.feed_update(bot, _make_msg(uid, BTN_MAIN_MENU, idx))

                assert await ctx.get_state() == CatalogueStates.MAIN_MENU.state
                btn_texts = [b.text for r in sent[-1]["reply_markup"].keyboard for b in r]
                assert BTN_MALAYALAM_LATEST in btn_texts
    finally:
        _detach_routers(root)


@pytest.mark.asyncio
async def test_switching_between_latest_and_dubbed_from_any_catalogue_state():
    """Tapping Latest/Dubbed menu buttons works even while browsing years or movies."""
    dp, root, bot, sent = _setup_dp()
    try:
        cat_dubbed = Category(id=2, name="Malayalam Dubbed Movies", slug="malayalam-dubbed", is_active=True)
        cat_latest = Category(id=1, name="Malayalam Movies", slug="malayalam-movies", is_active=True)

        async def _fake_cat(_session, slug: str):
            return cat_dubbed if slug == "malayalam-dubbed" else cat_latest

        with (
            patch("app.handlers.menu.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.years.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.menu.catalogue_service.get_category_by_slug", side_effect=_fake_cat),
            patch("app.handlers.years.get_available_years", AsyncMock(return_value=[2026])),
        ):
            uid = 3100
            ctx = dp.fsm.get_context(bot=bot, chat_id=uid, user_id=uid)
            await ctx.set_state(CatalogueStates.BROWSING_MOVIES)
            await ctx.update_data(category_id=1, category_slug="malayalam-movies", year=2026)

            await dp.feed_update(bot, _make_msg(uid, BTN_MALAYALAM_DUBBED, 1))
            assert await ctx.get_state() == CatalogueStates.BROWSING_YEAR.state
            assert (await ctx.get_data())["category_slug"] == "malayalam-dubbed"
            assert "Malayalam Dubbed Movies" in sent[-1]["text"]

            await dp.feed_update(bot, _make_msg(uid, BTN_MALAYALAM_LATEST, 2))
            assert await ctx.get_state() == CatalogueStates.BROWSING_YEAR.state
            assert (await ctx.get_data())["category_slug"] == "malayalam-movies"
            assert "Malayalam Movies" in sent[-1]["text"]
    finally:
        _detach_routers(root)


@pytest.mark.asyncio
async def test_movie_back_returns_to_years():
    """Tapping ⬅️ Go Back from Movie List returns to Year Selection."""
    dp, root, bot, sent = _setup_dp()
    try:
        with (
            patch("app.handlers.years.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.years.get_available_years", AsyncMock(return_value=[2024, 2023])),
        ):
            uid = 1003
            ctx = dp.fsm.get_context(bot=bot, chat_id=uid, user_id=uid)
            await ctx.set_state(CatalogueStates.BROWSING_MOVIES)
            await ctx.update_data(
                current_state="browsing_movies",
                category_id=1,
                category_slug="malayalam-movies",
                category_name="Malayalam Movies",
                year=2024,
            )

            await dp.feed_update(bot, _make_msg(uid, BTN_GO_BACK, 1))

            assert await ctx.get_state() == CatalogueStates.BROWSING_YEAR.state
            last = sent[-1]
            btn_texts = [b.text for r in last["reply_markup"].keyboard for b in r]
            assert "📅 2024" in btn_texts
            assert BTN_GO_BACK in btn_texts
    finally:
        _detach_routers(root)


# ==============================================================================
# 4. Direct Movie Delivery & Custom Caption Formatting
# ==============================================================================


def test_build_media_delivery_caption_logic():
    """Test caption formatting, special character preservation, and max length rules."""
    # 1. Plain text with special characters is NOT HTML escaped
    orig = "Tom & Jerry <Special> > Edition"
    custom = "JOIN NOW : @MALLUGROUP"
    res = build_media_delivery_caption(orig, custom_caption=custom)
    assert res == f"{orig}\n\n{custom}"
    assert "&amp;" not in res
    assert "&lt;" not in res

    # 2. Avoid duplicate custom caption
    already_contains = f"{orig}\n\n{custom}"
    res2 = build_media_delivery_caption(already_contains, custom_caption=custom)
    assert res2 == already_contains

    # 3. Empty original fallback
    res3 = build_media_delivery_caption("", custom_caption=custom)
    assert res3 == custom

    # 4. Empty custom fallback
    res4 = build_media_delivery_caption(orig, custom_caption="")
    assert res4 == orig

    # 5. Respects 1024 limit while preserving custom caption
    long_orig = "A" * 1200
    res5 = build_media_delivery_caption(long_orig, custom_caption=custom, max_length=100)
    assert len(res5) <= 100
    assert res5.endswith(custom)


# ==============================================================================
# 5. Movie Request User Wizard FSM & Spam Protection
# ==============================================================================


@pytest.mark.asyncio
async def test_movie_request_flow_end_to_end():
    """User can submit a complete movie request with optional year/language/details."""
    dp, root, bot, sent = _setup_dp()
    try:
        mock_req = MovieRequest(
            id=42,
            user_telegram_id=2001,
            username="tester",
            movie_title="Manichitrathazhu",
            release_year=1993,
            language="Malayalam",
            additional_details="Classic original version",
            status=MovieRequestStatus.PENDING.value,
        )

        with (
            patch("app.handlers.movie_request.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.movie_request.movie_request_service.create_movie_request", AsyncMock(return_value=(True, "Success", mock_req))),
            patch("app.handlers.movie_request.movie_request_service.get_active_admin_telegram_ids", AsyncMock(return_value=[999001])),
            patch("app.handlers.menu.admin_service.is_admin", AsyncMock(return_value=False)),
        ):
            uid = 2001
            ctx = dp.fsm.get_context(bot=bot, chat_id=uid, user_id=uid)
            await ctx.set_state(CatalogueStates.MAIN_MENU)

            # 1. Tap 📩 Movie Request
            await dp.feed_update(bot, _make_msg(uid, BTN_MOVIE_REQUEST, 1))
            assert await ctx.get_state() == MovieRequestStates.waiting_for_title.state
            assert "Enter the movie name" in sent[-1]["text"]

            # 2. Enter Title
            await dp.feed_update(bot, _make_msg(uid, "Manichitrathazhu", 2))
            assert await ctx.get_state() == MovieRequestStates.waiting_for_year.state
            assert "release year" in sent[-1]["text"].lower()

            # 3. Enter Year
            await dp.feed_update(bot, _make_msg(uid, "1993", 3))
            assert await ctx.get_state() == MovieRequestStates.waiting_for_language.state
            assert "language" in sent[-1]["text"].lower()

            # 4. Enter Language
            await dp.feed_update(bot, _make_msg(uid, "Malayalam", 4))
            assert await ctx.get_state() == MovieRequestStates.waiting_for_details.state
            assert "additional details" in sent[-1]["text"].lower()

            # 5. Enter Details & Finish
            await dp.feed_update(bot, _make_msg(uid, "Classic original version", 5))
            assert await ctx.get_state() == CatalogueStates.MAIN_MENU.state
            assert "submitted successfully" in sent[-1]["text"].lower()

            # Admin was notified via bot.send_message
            admin_msg = next((m for m in sent if "New Movie Request" in (m.get("text") or "")), None)
            assert admin_msg is not None
    finally:
        _detach_routers(root)


@pytest.mark.asyncio
async def test_movie_request_duplicate_prevention_24h():
    """User cannot submit duplicate requests for the same movie within 24 hours."""
    dp, root, bot, sent = _setup_dp()
    try:
        with (
            patch("app.handlers.movie_request.get_session", side_effect=lambda: _DummySessionCtx()),
            patch(
                "app.handlers.movie_request.movie_request_service.create_movie_request",
                AsyncMock(return_value=(False, "You already requested this movie recently.", None)),
            ),
            patch("app.handlers.menu.admin_service.is_admin", AsyncMock(return_value=False)),
        ):
            uid = 2002
            ctx = dp.fsm.get_context(bot=bot, chat_id=uid, user_id=uid)
            await ctx.set_state(MovieRequestStates.waiting_for_details)
            await ctx.update_data(
                req_title="Aavesham",
                req_year=2024,
                req_language="Malayalam",
            )

            await dp.feed_update(bot, _make_msg(uid, "⏭ Skip & Submit", 1))

            assert await ctx.get_state() == CatalogueStates.MAIN_MENU.state
            assert any("already requested this movie" in (m.get("text") or "") for m in sent)
    finally:
        _detach_routers(root)


# ==============================================================================
# 6. Admin Panel: Add Admin Option Removal & Request Management
# ==============================================================================


def test_add_admin_option_completely_removed_from_admin_keyboards():
    """Admin dashboard keyboard contains NO ➕ Add Admin button."""
    owner = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    kb = get_admin_dashboard_keyboard(owner)
    assert isinstance(kb, ReplyKeyboardMarkup)
    btn_texts = [btn.text for row in kb.keyboard for btn in row]
    assert "➕ Add Admin" not in btn_texts
    assert "Add Admin" not in btn_texts
    assert BTN_MOVIE_REQUESTS_ADMIN in btn_texts


def test_admin_states_do_not_contain_admin_add_states():
    """AdminAddStates is completely absent from app.states.admin."""
    import app.states.admin as admin_states

    assert not hasattr(admin_states, "AdminAddStates")
    assert hasattr(admin_states, "AdminMgmtStates")


@pytest.mark.asyncio
async def test_admin_movie_request_listing_and_action():
    """Admin can open 📩 Movie Requests and view pending requests."""
    dp, root, bot, sent = _setup_dp()
    try:
        req = MovieRequest(
            id=10,
            user_telegram_id=5001,
            username="moviefan",
            movie_title="Premalu",
            release_year=2024,
            language="Malayalam",
            status=MovieRequestStatus.PENDING.value,
        )
        owner = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)

        with (
            patch("app.handlers.movie_request.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.movie_request.guard_admin", AsyncMock(return_value=owner)),
            patch("app.handlers.movie_request.movie_request_service.list_movie_requests", AsyncMock(return_value=([req], 1))),
        ):
            uid = 7412083181
            ctx = dp.fsm.get_context(bot=bot, chat_id=uid, user_id=uid)

            await dp.feed_update(bot, _make_msg(uid, BTN_MOVIE_REQUESTS_ADMIN, 1))

            assert any("Movie Requests" in (m.get("text") or "") for m in sent)
            last = sent[-1]
            btn_texts = [b.text for r in last["reply_markup"].keyboard for b in r]
            assert "📩 #10 Premalu (2024)" in btn_texts
    finally:
        _detach_routers(root)
