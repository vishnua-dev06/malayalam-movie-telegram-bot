"""Phase 4B.3 test suite — Delete Movie Feature (ReplyKeyboardMarkup Migration & Selection Safety).

Comprehensive tests covering:
1. ReplyKeyboardMarkup migration:
   - ReplyKeyboardMarkup is used in every Delete Movie workflow screen.
   - No InlineKeyboardMarkup is used by Delete Movie.
   - Unambiguous button labels (title, year, database ID).
2. Access Control (OWNER, ADMIN, CONTENT_ADMIN allowed; unauthorized & inactive rejected).
3. Service Layer soft delete (is_active=False, deleted_at=utcnow(), link deactivation, record retention, rollback).
4. Public catalogue exclusion (search, category, year, latest, featured, detail, poster, media info).
5. Reply keyboard FSM workflow & navigation:
   - Search query processing.
   - Reply keyboard selection matching exact button text.
   - Stale movie selection button rejected.
   - Movie ID outside displayed results rejected.
   - Pagination (PREVIOUS, NEXT) updating displayed_movie_ids.
   - Back preserving search query and page.
   - New Search resetting selection and pagination.
   - Cancel clearing FSM and returning admin dashboard.
6. Confirmation security & validation:
   - Missing selected_movie_id rejected.
   - Inactive / deleted movie rejected.
   - Duplicate confirmation blocked during deleting state.
   - Authoritative selection using FSM-stored selected_movie_id.
   - Failure recovery restoring confirming state.
7. Audit logging (movie.delete_started, movie.delete_cancelled, movie.delete_failed, movie.deleted).
8. Preview formatting & HTML safety (HTML escaping, length constraints, safe truncation).
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from datetime import datetime, timezone
import html
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    User as TelegramUser,
)

from app.core.constants import AdminPermission, AdminRole, role_has_permission
from app.core.guards import UNAUTHORIZED_MESSAGE, guard_admin
from app.database.models import Category, Movie, MovieLink
from app.database.models.admin import Admin
from app.keyboards.admin_menu import (
    get_admin_dashboard_keyboard,
    get_movie_delete_button_label,
    get_movie_delete_confirm_keyboard,
    get_movie_delete_search_keyboard,
    get_movie_delete_search_results_keyboard,
    get_movie_delete_success_keyboard,
    get_movie_management_keyboard,
)
from app.services import audit_service, catalogue_service, movie_admin_service
from app.services.catalogue_service import PaginationResult
from app.states.movie import MovieAddStates, MovieDeleteStates, MovieEditStates


@pytest.fixture
def memory_fsm_context() -> FSMContext:
    """Provide a real FSMContext backed by in-memory storage."""
    storage = MemoryStorage()
    key = StorageKey(bot_id=123456, chat_id=1001, user_id=1001)
    return FSMContext(storage=storage, key=key)


# ==============================================================================
# 1. REPLY KEYBOARD MIGRATION & ENTRY-POINT CLEANUP
# ==============================================================================


def test_delete_movie_router_has_no_callback_query_handlers():
    """Verify Delete Movie router contains no CallbackQuery handlers."""
    from app.handlers import admin_movie_delete

    handlers = admin_movie_delete.router.callback_query.handlers
    assert len(handlers) == 0, f"Expected 0 CallbackQuery handlers, found {len(handlers)}: {handlers}"


def test_no_delete_movie_callback_button_in_dashboard_keyboards():
    """Verify admin dashboard is a ReplyKeyboardMarkup and has Reply button 🗑 Delete Movie."""
    for role in (AdminRole.OWNER.value, AdminRole.ADMIN.value, AdminRole.CONTENT_ADMIN.value):
        kb = get_admin_dashboard_keyboard(role)
        assert isinstance(kb, ReplyKeyboardMarkup)
        assert not hasattr(kb, "inline_keyboard")
        button_texts = [btn.text for row in kb.keyboard for btn in row]
        assert "🗑 Delete Movie" in button_texts


def test_no_delete_movie_callback_button_in_movie_management_keyboard():
    """Verify movie management is a ReplyKeyboardMarkup and has Reply button 🗑 Delete Movie."""
    kb = get_movie_management_keyboard()
    assert isinstance(kb, ReplyKeyboardMarkup)
    assert not hasattr(kb, "inline_keyboard")
    button_texts = [btn.text for row in kb.keyboard for btn in row]
    assert "🗑 Delete Movie" in button_texts


def test_movie_delete_search_keyboard_is_reply_keyboard():
    """Delete Movie search screen uses ReplyKeyboardMarkup with CANCEL button."""
    kb = get_movie_delete_search_keyboard()
    assert isinstance(kb, ReplyKeyboardMarkup)
    assert not isinstance(kb, InlineKeyboardMarkup)
    assert kb.resize_keyboard is True

    button_texts = [btn.text for row in kb.keyboard for btn in row]
    assert button_texts == ["❌ CANCEL"]


def test_movie_delete_button_label_unambiguous():
    """Button label includes title, year, and database ID to avoid ambiguity."""
    movie = Movie(id=42, title="Drishyam", release_year=2013, is_active=True)
    label = get_movie_delete_button_label(movie)
    assert "Drishyam" in label
    assert "2013" in label
    assert "#42" in label


def test_movie_delete_search_results_keyboard_is_reply_keyboard():
    """Search results screen uses ReplyKeyboardMarkup with at most 6 movie buttons."""
    movies = [
        Movie(id=1, title="Drishyam", release_year=2013, is_active=True),
        Movie(id=2, title="Lucifer", release_year=2019, is_active=True),
    ]
    kb = get_movie_delete_search_results_keyboard(movies=movies, page=1, total_pages=1)
    assert isinstance(kb, ReplyKeyboardMarkup)
    assert not isinstance(kb, InlineKeyboardMarkup)

    button_texts = [btn.text for row in kb.keyboard for btn in row]
    assert get_movie_delete_button_label(movies[0]) in button_texts
    assert get_movie_delete_button_label(movies[1]) in button_texts
    assert "🔍 NEW SEARCH" in button_texts
    assert "❌ CANCEL" in button_texts
    # Single page has no PREVIOUS / NEXT buttons
    assert "⬅️ PREVIOUS" not in button_texts
    assert "➡️ NEXT" not in button_texts


def test_movie_delete_search_results_keyboard_multi_page_navigation():
    """Multi-page search results include PREVIOUS and NEXT reply buttons."""
    movies = [Movie(id=3, title="Manichitrathazhu", release_year=1993, is_active=True)]
    kb = get_movie_delete_search_results_keyboard(movies=movies, page=2, total_pages=3)
    assert isinstance(kb, ReplyKeyboardMarkup)

    button_texts = [btn.text for row in kb.keyboard for btn in row]
    assert "⬅️ PREVIOUS" in button_texts
    assert "➡️ NEXT" in button_texts
    assert "🔍 NEW SEARCH" in button_texts
    assert "❌ CANCEL" in button_texts


def test_movie_delete_confirm_keyboard_is_reply_keyboard():
    """Confirmation screen uses ReplyKeyboardMarkup with CONFIRM DELETE, Go Back, CANCEL."""
    kb = get_movie_delete_confirm_keyboard()
    assert isinstance(kb, ReplyKeyboardMarkup)
    assert not isinstance(kb, InlineKeyboardMarkup)

    button_texts = [btn.text for row in kb.keyboard for btn in row]
    assert button_texts == ["🗑 CONFIRM DELETE", "⬅️ Go Back", "❌ CANCEL"]


def test_movie_delete_success_keyboard_is_reply_keyboard():
    """Post-deletion screen uses ReplyKeyboardMarkup with DELETE ANOTHER and Admin Dashboard."""
    kb = get_movie_delete_success_keyboard()
    assert isinstance(kb, ReplyKeyboardMarkup)
    assert not isinstance(kb, InlineKeyboardMarkup)

    button_texts = [btn.text for row in kb.keyboard for btn in row]
    assert button_texts == ["🗑 DELETE ANOTHER MOVIE", "🏠 Admin Dashboard"]


# ==============================================================================
# 2. ACCESS CONTROL & PERMISSION ENFORCEMENT
# ==============================================================================


@pytest.mark.asyncio
async def test_unauthorized_user_cannot_start_delete_movie():
    """Non-admin user triggering /deletemovie is rejected with UNAUTHORIZED_MESSAGE."""
    from app.handlers.admin_movie_delete import start_delete_movie

    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    res_none = MagicMock()
    res_none.scalar_one_or_none.return_value = None
    mock_session.execute.return_value = res_none

    msg = AsyncMock(spec=Message)
    msg.text = "/deletemovie"
    msg.from_user = TelegramUser(id=999999, is_bot=False, first_name="Intruder")
    msg.answer = AsyncMock()

    mock_state = AsyncMock(spec=FSMContext)

    with patch("app.handlers.admin_movie_delete.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await start_delete_movie(msg, mock_state)

        msg.answer.assert_called_once_with(UNAUTHORIZED_MESSAGE)
        assert mock_session.add.called
        assert mock_session.commit.called
        mock_state.set_state.assert_not_called()


@pytest.mark.asyncio
async def test_inactive_admin_cannot_access_delete_movie():
    """Deactivated administrator is rejected when attempting to start Delete Movie."""
    from app.handlers.admin_movie_delete import start_delete_movie

    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    res_none = MagicMock()
    res_none.scalar_one_or_none.return_value = None
    mock_session.execute.return_value = res_none

    msg = AsyncMock(spec=Message)
    msg.text = "/deletemovie"
    msg.from_user = TelegramUser(id=888888, is_bot=False, first_name="InactiveAdmin")
    msg.answer = AsyncMock()
    mock_state = AsyncMock(spec=FSMContext)

    with patch("app.handlers.admin_movie_delete.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await start_delete_movie(msg, mock_state)
        msg.answer.assert_called_once_with(UNAUTHORIZED_MESSAGE)


# ==============================================================================
# 3. SERVICE LAYER (soft_delete_movie)
# ==============================================================================


@pytest.mark.asyncio
async def test_soft_delete_movie_success():
    """soft_delete_movie sets is_active=False, deleted_at=utcnow(), deactivates links, preserves record."""
    mock_session = AsyncMock()
    mock_session.commit = AsyncMock()

    mock_admin = Admin(id=1, telegram_id=1001, role=AdminRole.ADMIN.value, is_active=True)
    movie = Movie(id=10, title="Premam", release_year=2015, is_active=True, deleted_at=None)
    link1 = MovieLink(id=101, movie_id=10, link_type="WATCH", label="Hotstar", url="https://example.com/w", is_active=True)
    link2 = MovieLink(id=102, movie_id=10, link_type="DOWNLOAD", label="GDrive", url="https://example.com/d", is_active=True)

    with (
        patch("app.services.admin_service.get_admin", new_callable=AsyncMock) as mock_get_admin,
        patch("app.services.audit_service.log_audit_event", new_callable=AsyncMock) as mock_audit,
    ):
        mock_get_admin.return_value = mock_admin
        mock_session.get.return_value = movie

        res_links = MagicMock()
        res_links.scalars.return_value.all.return_value = [link1, link2]
        mock_session.execute.return_value = res_links

        success, msg, deleted_movie = await movie_admin_service.soft_delete_movie(
            session=mock_session,
            actor_telegram_id=1001,
            movie_id=10,
        )

        assert success is True
        assert "Premam" in msg
        assert deleted_movie is movie
        assert movie.is_active is False
        assert movie.deleted_at is not None
        assert link1.is_active is False
        assert link2.is_active is False

        # Audit event recorded
        mock_audit.assert_called_once()
        assert mock_audit.call_args.kwargs["action"] == "movie.deleted"
        assert mock_audit.call_args.kwargs["success"] is True

        # Never permanently deletes record
        assert not mock_session.delete.called
        mock_session.commit.assert_called_once()


@pytest.mark.asyncio
async def test_soft_delete_movie_nonexistent_returns_false():
    """Attempting to soft delete nonexistent movie returns error."""
    mock_session = AsyncMock()
    mock_admin = Admin(id=1, telegram_id=1001, role=AdminRole.ADMIN.value, is_active=True)

    with patch("app.services.admin_service.get_admin", new_callable=AsyncMock) as mock_get_admin:
        mock_get_admin.return_value = mock_admin
        mock_session.get.return_value = None

        success, msg, deleted_movie = await movie_admin_service.soft_delete_movie(
            session=mock_session,
            actor_telegram_id=1001,
            movie_id=999,
        )

        assert success is False
        assert "does not exist" in msg
        assert deleted_movie is None
        mock_session.commit.assert_not_called()


@pytest.mark.asyncio
async def test_soft_delete_movie_already_inactive_returns_false():
    """Attempting to delete already inactive movie is rejected gracefully."""
    mock_session = AsyncMock()
    mock_admin = Admin(id=1, telegram_id=1001, role=AdminRole.ADMIN.value, is_active=True)
    inactive_movie = Movie(id=20, title="Spadikam", is_active=False, deleted_at=datetime.now(timezone.utc))

    with patch("app.services.admin_service.get_admin", new_callable=AsyncMock) as mock_get_admin:
        mock_get_admin.return_value = mock_admin
        mock_session.get.return_value = inactive_movie

        success, msg, deleted_movie = await movie_admin_service.soft_delete_movie(
            session=mock_session,
            actor_telegram_id=1001,
            movie_id=20,
        )

        assert success is False
        assert "already inactive/deleted" in msg
        mock_session.commit.assert_not_called()


@pytest.mark.asyncio
async def test_soft_delete_movie_exception_rolls_back_and_logs_failure():
    """Database exception rolls back and records movie.delete_failed without false success."""
    mock_session = AsyncMock()
    mock_session.rollback = AsyncMock()
    mock_session.commit = AsyncMock()
    mock_admin = Admin(id=1, telegram_id=1001, role=AdminRole.ADMIN.value, is_active=True)
    movie = Movie(id=10, title="Lucifer", is_active=True)

    with (
        patch("app.services.admin_service.get_admin", new_callable=AsyncMock) as mock_get_admin,
        patch("app.services.audit_service.log_audit_event", new_callable=AsyncMock) as mock_audit,
    ):
        mock_get_admin.return_value = mock_admin
        mock_session.get.return_value = movie
        mock_session.execute.side_effect = RuntimeError("DB connection failure")

        success, msg, deleted_movie = await movie_admin_service.soft_delete_movie(
            session=mock_session,
            actor_telegram_id=1001,
            movie_id=10,
        )

        assert success is False
        assert "error occurred" in msg
        assert deleted_movie is None
        mock_session.rollback.assert_called_once()

        mock_audit.assert_called_once()
        assert mock_audit.call_args.kwargs["action"] == "movie.delete_failed"
        assert mock_audit.call_args.kwargs["success"] is False


# ==============================================================================
# 4. PUBLIC CATALOGUE EXCLUSION TESTS
# ==============================================================================


@pytest.mark.asyncio
async def test_catalogue_poster_url_excludes_inactive_movie():
    """get_movie_poster_url returns None for soft-deleted movie."""
    mock_session = AsyncMock()
    res = MagicMock()
    res.first.return_value = None
    mock_session.execute.return_value = res

    poster = await catalogue_service.get_movie_poster_url(mock_session, movie_id=99)
    assert poster is None
    stmt = mock_session.execute.call_args[0][0]
    assert "is_active" in str(stmt).lower()


@pytest.mark.asyncio
async def test_catalogue_media_info_excludes_inactive_movie():
    """get_movie_media_info returns None for soft-deleted movie."""
    mock_session = AsyncMock()
    res = MagicMock()
    res.first.return_value = None
    mock_session.execute.return_value = res

    media = await catalogue_service.get_movie_media_info(mock_session, movie_id=99)
    assert media is None
    stmt = mock_session.execute.call_args[0][0]
    assert "is_active" in str(stmt).lower()


@pytest.mark.asyncio
async def test_catalogue_search_movies_excludes_inactive_movies():
    """search_movies filters by is_active == True."""
    mock_session = AsyncMock()
    res_count = MagicMock()
    res_count.scalar.return_value = 0
    res_items = MagicMock()
    res_items.scalars.return_value.all.return_value = []
    mock_session.execute.side_effect = [res_count, res_items]

    result = await catalogue_service.search_movies(mock_session, query="Drishyam")
    assert result.total_count == 0
    assert result.items == []
    for call in mock_session.execute.call_args_list:
        stmt = call[0][0]
        assert "is_active" in str(stmt).lower()


@pytest.mark.asyncio
async def test_catalogue_get_movie_by_id_excludes_inactive():
    """get_movie_by_id returns None when movie is inactive."""
    mock_session = AsyncMock()
    res = MagicMock()
    res.scalar_one_or_none.return_value = None
    mock_session.execute.return_value = res

    movie = await catalogue_service.get_movie_by_id(mock_session, movie_id=12)
    assert movie is None
    stmt = mock_session.execute.call_args[0][0]
    assert "is_active" in str(stmt).lower()


# ==============================================================================
# 5. REPLY KEYBOARD WORKFLOW & FSM SELECTION SAFETY
# ==============================================================================


@pytest.mark.asyncio
async def test_start_delete_movie_flow_uses_reply_keyboard(memory_fsm_context: FSMContext):
    """Admin starts delete movie: receives ReplyKeyboardMarkup with CANCEL button."""
    from app.handlers.admin_movie_delete import start_delete_movie

    mock_session = AsyncMock()
    mock_session.commit = AsyncMock()
    mock_admin = Admin(telegram_id=1001, role=AdminRole.ADMIN.value, is_active=True)

    msg = AsyncMock(spec=Message)
    msg.text = "/deletemovie"
    msg.from_user = TelegramUser(id=1001, is_bot=False, first_name="Admin")
    msg.answer = AsyncMock()

    with (
        patch("app.handlers.admin_movie_delete.get_session") as mock_get_session,
        patch("app.handlers.admin_movie_delete.guard_admin", new_callable=AsyncMock) as mock_guard,
        patch("app.services.audit_service.log_audit_event", new_callable=AsyncMock) as mock_audit,
    ):
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session
        mock_guard.return_value = mock_admin

        await start_delete_movie(msg, memory_fsm_context)

        state = await memory_fsm_context.get_state()
        assert state == MovieDeleteStates.waiting_for_search_query.state

        mock_audit.assert_called_once()
        assert mock_audit.call_args.kwargs["action"] == "movie.delete_started"

        msg.answer.assert_called_once()
        reply_markup = msg.answer.call_args.kwargs["reply_markup"]
        assert isinstance(reply_markup, ReplyKeyboardMarkup)
        assert not isinstance(reply_markup, InlineKeyboardMarkup)


@pytest.mark.asyncio
async def test_start_delete_movie_via_text_button(memory_fsm_context: FSMContext):
    """Text trigger '🗑 Delete Movie' starts workflow with ReplyKeyboardMarkup."""
    from app.handlers.admin_movie_delete import start_delete_movie

    mock_session = AsyncMock()
    mock_session.commit = AsyncMock()
    mock_admin = Admin(telegram_id=1001, role=AdminRole.ADMIN.value, is_active=True)

    msg = AsyncMock(spec=Message)
    msg.text = "🗑 Delete Movie"
    msg.from_user = TelegramUser(id=1001, is_bot=False, first_name="Admin")
    msg.answer = AsyncMock()

    with (
        patch("app.handlers.admin_movie_delete.get_session") as mock_get_session,
        patch("app.handlers.admin_movie_delete.guard_admin", new_callable=AsyncMock) as mock_guard,
        patch("app.services.audit_service.log_audit_event", new_callable=AsyncMock) as mock_audit,
    ):
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session
        mock_guard.return_value = mock_admin

        await start_delete_movie(msg, memory_fsm_context)

        state = await memory_fsm_context.get_state()
        assert state == MovieDeleteStates.waiting_for_search_query.state
        reply_markup = msg.answer.call_args.kwargs["reply_markup"]
        assert isinstance(reply_markup, ReplyKeyboardMarkup)
        assert not isinstance(reply_markup, InlineKeyboardMarkup)


@pytest.mark.asyncio
async def test_search_results_stores_displayed_movie_ids_in_fsm(memory_fsm_context: FSMContext):
    """Search results store displayed_movie_ids and button mapping in FSM."""
    from app.handlers.admin_movie_delete import process_delete_search_query

    await memory_fsm_context.set_state(MovieDeleteStates.waiting_for_search_query)
    mock_session = AsyncMock()
    mock_admin = Admin(telegram_id=1001, role=AdminRole.ADMIN.value, is_active=True)

    msg = AsyncMock(spec=Message)
    msg.text = "Drishyam"
    msg.answer = AsyncMock()

    movies = [
        Movie(id=1, title="Drishyam", release_year=2013, is_active=True),
        Movie(id=2, title="Drishyam 2", release_year=2021, is_active=True),
    ]
    pag = PaginationResult(items=movies, total_count=2, page=1, page_size=6, total_pages=1)

    with (
        patch("app.handlers.admin_movie_delete.get_session") as mock_get_session,
        patch("app.handlers.admin_movie_delete.guard_admin", new_callable=AsyncMock) as mock_guard,
        patch("app.services.movie_admin_service.search_movies_for_admin", new_callable=AsyncMock) as mock_search,
    ):
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session
        mock_guard.return_value = mock_admin
        mock_search.return_value = pag

        await process_delete_search_query(msg, memory_fsm_context)

        state = await memory_fsm_context.get_state()
        assert state == MovieDeleteStates.selecting_movie.state

        data = await memory_fsm_context.get_data()
        assert data["search_query"] == "Drishyam"
        assert data["search_page"] == 1
        assert data["displayed_movie_ids"] == [1, 2]
        assert len(data["displayed_movie_buttons"]) == 2

        reply_markup = msg.answer.call_args.kwargs["reply_markup"]
        assert isinstance(reply_markup, ReplyKeyboardMarkup)


@pytest.mark.asyncio
async def test_search_result_selection_works_using_reply_keyboard_text(memory_fsm_context: FSMContext):
    """Valid Reply Keyboard button text matches FSM and transitions to confirming state."""
    from app.handlers.admin_movie_delete import process_delete_movie_selection

    movie = Movie(id=1, title="Drishyam", release_year=2013, is_active=True)
    btn_label = get_movie_delete_button_label(movie)

    await memory_fsm_context.set_state(MovieDeleteStates.selecting_movie)
    await memory_fsm_context.update_data(
        search_query="Drishyam",
        search_page=1,
        displayed_movie_ids=[1, 2],
        displayed_movie_buttons={btn_label: 1},
    )

    mock_session = AsyncMock()
    mock_admin = Admin(telegram_id=1001, role=AdminRole.ADMIN.value, is_active=True)

    msg = AsyncMock(spec=Message)
    msg.text = btn_label
    msg.answer = AsyncMock()

    with (
        patch("app.handlers.admin_movie_delete.get_session") as mock_get_session,
        patch("app.handlers.admin_movie_delete.guard_admin", new_callable=AsyncMock) as mock_guard,
    ):
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session
        mock_guard.return_value = mock_admin
        mock_session.get.return_value = movie

        res_count = MagicMock()
        res_count.scalar.return_value = 0
        mock_session.execute.return_value = res_count

        await process_delete_movie_selection(msg, memory_fsm_context)

        state = await memory_fsm_context.get_state()
        assert state == MovieDeleteStates.confirming.state
        data = await memory_fsm_context.get_data()
        assert data["selected_movie_id"] == 1
        assert data["movie_title"] == "Drishyam"

        reply_markup = msg.answer.call_args.kwargs["reply_markup"]
        assert isinstance(reply_markup, ReplyKeyboardMarkup)
        btn_texts = [btn.text for row in reply_markup.keyboard for btn in row]
        assert "🗑 CONFIRM DELETE" in btn_texts


@pytest.mark.asyncio
async def test_stale_movie_selection_button_is_rejected(memory_fsm_context: FSMContext):
    """Button text not in current page's displayed_movie_buttons is rejected."""
    from app.handlers.admin_movie_delete import process_delete_movie_selection

    await memory_fsm_context.set_state(MovieDeleteStates.selecting_movie)
    await memory_fsm_context.update_data(
        search_query="Drishyam",
        search_page=1,
        displayed_movie_ids=[1],
        displayed_movie_buttons={"🎬 Drishyam (2013) [#1]": 1},
    )

    msg = AsyncMock(spec=Message)
    msg.text = "🎬 Old Stale Movie (2010) [#99]"
    msg.answer = AsyncMock()

    await process_delete_movie_selection(msg, memory_fsm_context)

    state = await memory_fsm_context.get_state()
    assert state == MovieDeleteStates.selecting_movie.state
    assert "Unrecognized or stale" in msg.answer.call_args[0][0]


@pytest.mark.asyncio
async def test_movie_id_outside_displayed_results_is_rejected(memory_fsm_context: FSMContext):
    """Button mapped to ID not in displayed_movie_ids is rejected."""
    from app.handlers.admin_movie_delete import process_delete_movie_selection

    await memory_fsm_context.set_state(MovieDeleteStates.selecting_movie)
    await memory_fsm_context.update_data(
        search_query="Test",
        search_page=1,
        displayed_movie_ids=[10, 20],  # ID 30 is NOT here
        displayed_movie_buttons={"🎬 Out of bounds [#30]": 30},
    )

    msg = AsyncMock(spec=Message)
    msg.text = "🎬 Out of bounds [#30]"
    msg.answer = AsyncMock()

    await process_delete_movie_selection(msg, memory_fsm_context)

    state = await memory_fsm_context.get_state()
    assert state == MovieDeleteStates.selecting_movie.state
    assert "Unrecognized or stale" in msg.answer.call_args[0][0]


@pytest.mark.asyncio
async def test_pagination_updates_displayed_movie_ids(memory_fsm_context: FSMContext):
    """Pagination to next page updates search_page and replaces displayed_movie_ids."""
    from app.handlers.admin_movie_delete import process_delete_page_next

    await memory_fsm_context.set_state(MovieDeleteStates.selecting_movie)
    await memory_fsm_context.update_data(
        search_query="Test",
        search_page=1,
        displayed_movie_ids=[1, 2, 3],
    )

    mock_session = AsyncMock()
    mock_admin = Admin(telegram_id=1001, role=AdminRole.ADMIN.value, is_active=True)

    msg = AsyncMock(spec=Message)
    msg.text = "➡️ NEXT"
    msg.answer = AsyncMock()

    page2_movies = [Movie(id=4, title="Test 4", release_year=2024, is_active=True)]
    pag = PaginationResult(items=page2_movies, total_count=4, page=2, page_size=6, total_pages=2)

    with (
        patch("app.handlers.admin_movie_delete.get_session") as mock_get_session,
        patch("app.handlers.admin_movie_delete.guard_admin", new_callable=AsyncMock) as mock_guard,
        patch("app.services.movie_admin_service.search_movies_for_admin", new_callable=AsyncMock) as mock_search,
    ):
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session
        mock_guard.return_value = mock_admin
        mock_search.return_value = pag

        await process_delete_page_next(msg, memory_fsm_context)

        data = await memory_fsm_context.get_data()
        assert data["search_page"] == 2
        # displayed_movie_ids replaced with page 2's IDs
        assert data["displayed_movie_ids"] == [4]
        assert 1 not in data["displayed_movie_ids"]


@pytest.mark.asyncio
async def test_back_preserves_search_query_and_page(memory_fsm_context: FSMContext):
    """BACK button in confirming state preserves search query, page and returns to results."""
    from app.handlers.admin_movie_delete import process_delete_back_search

    await memory_fsm_context.set_state(MovieDeleteStates.confirming)
    await memory_fsm_context.update_data(
        search_query="Lucifer",
        search_page=2,
        selected_movie_id=7,
        displayed_movie_ids=[7],
    )

    mock_session = AsyncMock()
    mock_admin = Admin(telegram_id=1001, role=AdminRole.ADMIN.value, is_active=True)

    msg = AsyncMock(spec=Message)
    msg.text = "🔙 BACK"
    msg.answer = AsyncMock()

    pag = PaginationResult(
        items=[Movie(id=7, title="Lucifer", release_year=2019, is_active=True)],
        total_count=7,
        page=2,
        page_size=6,
        total_pages=2,
    )

    with (
        patch("app.handlers.admin_movie_delete.get_session") as mock_get_session,
        patch("app.handlers.admin_movie_delete.guard_admin", new_callable=AsyncMock) as mock_guard,
        patch("app.services.movie_admin_service.search_movies_for_admin", new_callable=AsyncMock) as mock_search,
    ):
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session
        mock_guard.return_value = mock_admin
        mock_search.return_value = pag

        await process_delete_back_search(msg, memory_fsm_context)

        state = await memory_fsm_context.get_state()
        assert state == MovieDeleteStates.selecting_movie.state
        data = await memory_fsm_context.get_data()
        assert data["search_query"] == "Lucifer"
        assert data["search_page"] == 2


@pytest.mark.asyncio
async def test_new_search_resets_old_movie_selection(memory_fsm_context: FSMContext):
    """NEW SEARCH resets old movie selection and returns to search input state."""
    from app.handlers.admin_movie_delete import process_delete_new_search

    await memory_fsm_context.set_state(MovieDeleteStates.confirming)
    await memory_fsm_context.update_data(
        search_query="OldQuery",
        search_page=3,
        selected_movie_id=99,
        displayed_movie_ids=[99],
    )

    mock_session = AsyncMock()
    mock_admin = Admin(telegram_id=1001, role=AdminRole.ADMIN.value, is_active=True)

    msg = AsyncMock(spec=Message)
    msg.text = "🔍 NEW SEARCH"
    msg.answer = AsyncMock()

    with (
        patch("app.handlers.admin_movie_delete.get_session") as mock_get_session,
        patch("app.handlers.admin_movie_delete.guard_admin", new_callable=AsyncMock) as mock_guard,
    ):
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session
        mock_guard.return_value = mock_admin

        await process_delete_new_search(msg, memory_fsm_context)

        state = await memory_fsm_context.get_state()
        assert state == MovieDeleteStates.waiting_for_search_query.state
        data = await memory_fsm_context.get_data()
        assert data["selected_movie_id"] is None
        assert data["displayed_movie_ids"] == []
        assert data["search_query"] is None


@pytest.mark.asyncio
async def test_cancel_clears_fsm_and_returns_dashboard(memory_fsm_context: FSMContext):
    """CANCEL button clears FSM, logs movie.delete_cancelled, and returns dashboard keyboard."""
    from app.handlers.admin_movie_delete import cancel_delete_movie

    await memory_fsm_context.set_state(MovieDeleteStates.confirming)
    await memory_fsm_context.update_data(selected_movie_id=15)

    mock_session = AsyncMock()
    mock_session.commit = AsyncMock()
    mock_admin = Admin(telegram_id=1001, role=AdminRole.ADMIN.value, is_active=True)

    msg = AsyncMock(spec=Message)
    msg.text = "❌ CANCEL"
    msg.from_user = TelegramUser(id=1001, is_bot=False, first_name="Admin")
    msg.answer = AsyncMock()

    with (
        patch("app.handlers.admin_movie_delete.get_session") as mock_get_session,
        patch("app.handlers.admin_movie_delete.guard_admin", new_callable=AsyncMock) as mock_guard,
        patch("app.services.audit_service.log_audit_event", new_callable=AsyncMock) as mock_audit,
    ):
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session
        mock_guard.return_value = mock_admin

        await cancel_delete_movie(msg, memory_fsm_context)

        state = await memory_fsm_context.get_state()
        assert state is None
        data = await memory_fsm_context.get_data()
        assert data == {}

        mock_audit.assert_called_once()
        assert mock_audit.call_args.kwargs["action"] == "movie.delete_cancelled"

        msg.answer.assert_called_once()
        assert "cancelled" in msg.answer.call_args[0][0]


# ==============================================================================
# 6. CONFIRMATION SECURITY & VALIDATION
# ==============================================================================


@pytest.mark.asyncio
async def test_confirm_delete_missing_selected_movie_id_rejected(memory_fsm_context: FSMContext):
    """Confirmation without selected_movie_id in FSM is rejected."""
    from app.handlers.admin_movie_delete import process_confirm_delete_movie

    await memory_fsm_context.set_state(MovieDeleteStates.confirming)
    # selected_movie_id is NOT in FSM data
    await memory_fsm_context.update_data(movie_title="Drishyam")

    msg = AsyncMock(spec=Message)
    msg.text = "🗑 CONFIRM DELETE"
    msg.answer = AsyncMock()

    await process_confirm_delete_movie(msg, memory_fsm_context)

    assert "missing or invalid" in msg.answer.call_args[0][0]


@pytest.mark.asyncio
async def test_confirm_delete_mismatched_or_nonexistent_id_rejected(memory_fsm_context: FSMContext):
    """Confirmation with nonexistent or mismatched ID in database is rejected."""
    from app.handlers.admin_movie_delete import process_confirm_delete_movie

    await memory_fsm_context.set_state(MovieDeleteStates.confirming)
    await memory_fsm_context.update_data(selected_movie_id=99999)

    mock_session = AsyncMock()
    mock_admin = Admin(telegram_id=1001, role=AdminRole.ADMIN.value, is_active=True)

    msg = AsyncMock(spec=Message)
    msg.text = "🗑 CONFIRM DELETE"
    msg.answer = AsyncMock()

    with (
        patch("app.handlers.admin_movie_delete.get_session") as mock_get_session,
        patch("app.handlers.admin_movie_delete.guard_admin", new_callable=AsyncMock) as mock_guard,
    ):
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session
        mock_guard.return_value = mock_admin
        mock_session.get.return_value = None  # Nonexistent ID in DB

        await process_confirm_delete_movie(msg, memory_fsm_context)

        assert "does not exist" in msg.answer.call_args[0][0]


@pytest.mark.asyncio
async def test_confirm_delete_inactive_or_deleted_movie_rejected(memory_fsm_context: FSMContext):
    """If movie became inactive before confirmation, confirmation is rejected."""
    from app.handlers.admin_movie_delete import process_confirm_delete_movie

    await memory_fsm_context.set_state(MovieDeleteStates.confirming)
    await memory_fsm_context.update_data(selected_movie_id=45)

    mock_session = AsyncMock()
    mock_admin = Admin(telegram_id=1001, role=AdminRole.ADMIN.value, is_active=True)
    inactive_movie = Movie(id=45, title="DeletedMovie", is_active=False)

    msg = AsyncMock(spec=Message)
    msg.text = "🗑 CONFIRM DELETE"
    msg.answer = AsyncMock()

    with (
        patch("app.handlers.admin_movie_delete.get_session") as mock_get_session,
        patch("app.handlers.admin_movie_delete.guard_admin", new_callable=AsyncMock) as mock_guard,
    ):
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session
        mock_guard.return_value = mock_admin
        mock_session.get.return_value = inactive_movie

        await process_confirm_delete_movie(msg, memory_fsm_context)

        assert "already inactive/deleted" in msg.answer.call_args[0][0]


@pytest.mark.asyncio
async def test_confirm_delete_duplicate_click_protection(memory_fsm_context: FSMContext):
    """Clicking confirm while state is deleting is blocked as duplicate execution."""
    from app.handlers.admin_movie_delete import process_confirm_delete_movie

    await memory_fsm_context.set_state(MovieDeleteStates.deleting)

    msg = AsyncMock(spec=Message)
    msg.text = "🗑 CONFIRM DELETE"
    msg.answer = AsyncMock()

    with patch("app.services.movie_admin_service.soft_delete_movie", new_callable=AsyncMock) as mock_delete:
        await process_confirm_delete_movie(msg, memory_fsm_context)

        mock_delete.assert_not_called()
        assert "already in progress" in msg.answer.call_args[0][0]


@pytest.mark.asyncio
async def test_confirm_delete_success_clears_fsm(memory_fsm_context: FSMContext):
    """Successful confirmation executes soft delete, clears FSM, and sends success reply keyboard."""
    from app.handlers.admin_movie_delete import process_confirm_delete_movie

    await memory_fsm_context.set_state(MovieDeleteStates.confirming)
    await memory_fsm_context.update_data(selected_movie_id=10, movie_title="Premam", movie_year=2015)

    mock_session = AsyncMock()
    mock_admin = Admin(telegram_id=1001, role=AdminRole.ADMIN.value, is_active=True)
    active_movie = Movie(id=10, title="Premam", release_year=2015, is_active=True)
    deleted_movie = Movie(id=10, title="Premam", release_year=2015, is_active=False)

    msg = AsyncMock(spec=Message)
    msg.text = "🗑 CONFIRM DELETE"
    msg.answer = AsyncMock()

    with (
        patch("app.handlers.admin_movie_delete.get_session") as mock_get_session,
        patch("app.handlers.admin_movie_delete.guard_admin", new_callable=AsyncMock) as mock_guard,
        patch("app.services.movie_admin_service.soft_delete_movie", new_callable=AsyncMock) as mock_delete,
    ):
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session
        mock_guard.return_value = mock_admin
        mock_session.get.return_value = active_movie
        mock_delete.return_value = (True, "Deleted", deleted_movie)

        await process_confirm_delete_movie(msg, memory_fsm_context)

        mock_delete.assert_called_once_with(
            session=mock_session,
            actor_telegram_id=1001,
            movie_id=10,
        )

        state = await memory_fsm_context.get_state()
        assert state is None
        data = await memory_fsm_context.get_data()
        assert data == {}

        msg.answer.assert_called_once()
        reply_markup = msg.answer.call_args.kwargs["reply_markup"]
        assert isinstance(reply_markup, ReplyKeyboardMarkup)
        btn_texts = [btn.text for row in reply_markup.keyboard for btn in row]
        assert "🗑 DELETE ANOTHER MOVIE" in btn_texts
        assert "🏠 ADMIN DASHBOARD" in btn_texts


@pytest.mark.asyncio
async def test_confirm_delete_database_failure_restores_confirmation_state(memory_fsm_context: FSMContext):
    """Database failure restores confirming state so user can retry or cancel."""
    from app.handlers.admin_movie_delete import process_confirm_delete_movie

    await memory_fsm_context.set_state(MovieDeleteStates.confirming)
    await memory_fsm_context.update_data(selected_movie_id=10)

    mock_session = AsyncMock()
    mock_admin = Admin(telegram_id=1001, role=AdminRole.ADMIN.value, is_active=True)
    active_movie = Movie(id=10, title="Premam", is_active=True)

    msg = AsyncMock(spec=Message)
    msg.text = "🗑 CONFIRM DELETE"
    msg.answer = AsyncMock()

    with (
        patch("app.handlers.admin_movie_delete.get_session") as mock_get_session,
        patch("app.handlers.admin_movie_delete.guard_admin", new_callable=AsyncMock) as mock_guard,
        patch("app.services.movie_admin_service.soft_delete_movie", new_callable=AsyncMock) as mock_delete,
    ):
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session
        mock_guard.return_value = mock_admin
        mock_session.get.return_value = active_movie
        mock_delete.return_value = (False, "Database timeout", None)

        await process_confirm_delete_movie(msg, memory_fsm_context)

        state = await memory_fsm_context.get_state()
        assert state == MovieDeleteStates.confirming.state
        assert "Deletion failed: Database timeout" in msg.answer.call_args[0][0]


# ==============================================================================
# 7. PREVIEW FORMATTING & HTML SAFETY TESTS
# ==============================================================================


def test_format_delete_confirmation_text_escaping():
    """format_delete_confirmation_text escapes HTML characters in titles and categories."""
    from app.handlers.admin_movie_delete import format_delete_confirmation_text

    movie = Movie(
        id=99,
        title="Tom & Jerry <Special> \"Edition\"",
        release_year=2024,
        description="A great & fun <movie> with characters & stories.",
        is_active=True,
    )
    text = format_delete_confirmation_text(
        movie=movie,
        category_name="Action & Adventure <4K>",
        links_count=3,
        max_length=3900,
    )

    assert "Tom &amp; Jerry &lt;Special&gt; &quot;Edition&quot;" in text
    assert "Action &amp; Adventure &lt;4K&gt;" in text
    assert "<Special>" not in text
    assert "<movie>" not in text
    assert "Warning" in text


def test_format_delete_confirmation_text_respects_max_length():
    """format_delete_confirmation_text strictly respects max_length constraint."""
    from app.handlers.admin_movie_delete import format_delete_confirmation_text

    movie = Movie(
        id=1,
        title="Very Long Title " * 20,
        release_year=2024,
        description="Very Long Description " * 100,
        is_active=True,
    )

    for limit in (4096, 2000, 1000, 500, 250, 100, 40):
        result = format_delete_confirmation_text(
            movie=movie,
            category_name="Drama",
            links_count=5,
            max_length=limit,
        )
        assert len(result) <= limit, f"Failed at limit {limit}: got len {len(result)}"


def test_safe_escape_prefix_never_splits_entities():
    """_safe_escape_prefix does not cut entities in the middle."""
    from app.handlers.admin_movie_delete import _safe_escape_prefix

    raw = "&&&&&&&&&&"
    for budget in range(1, 40):
        prefix = _safe_escape_prefix(raw, max_escaped_len=budget, suffix="...")
        assert len(prefix) <= budget
        if "&" in prefix:
            assert not prefix.endswith("&")
            assert not prefix.endswith("&a")
            assert not prefix.endswith("&am")


def test_fsm_states_do_not_collide():
    """Verify MovieDeleteStates are distinct from MovieAddStates and MovieEditStates."""
    delete_states = {s.state for s in MovieDeleteStates.__all_states__}
    add_states = {s.state for s in MovieAddStates.__all_states__}
    edit_states = {s.state for s in MovieEditStates.__all_states__}

    assert not (delete_states & add_states)
    assert not (delete_states & edit_states)
