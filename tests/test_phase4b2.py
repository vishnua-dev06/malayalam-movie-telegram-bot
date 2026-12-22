"""Phase 4B.2 test suite — Edit Movie Feature.

Comprehensive tests covering:
1. Dashboard & Keyboards integration (role gating, button layouts, Edit Movie buttons)
2. Access Control (OWNER, ADMIN, CONTENT_ADMIN allowed; unauthorized & inactive rejected)
3. Service Layer validation & transactional persistence (search, get_for_edit, update_movie atomic persistence, rollback, diff tracking)
4. FSM workflow & navigation (search, pagination, selection, edit menu hub, individual field editors)
5. Review / Confirmation & preview safety formatting (change indicators, HTML safety, length guarantees)
6. Audit logging (movie.edit_started, movie.edit_cancelled, movie.edit_failed, movie.edit_success)
"""

from __future__ import annotations

from contextlib import asynccontextmanager

import html
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Message, PhotoSize, ReplyKeyboardMarkup, User as TelegramUser

from app.core.constants import AdminPermission, AdminRole, MAX_LINKS_PER_MOVIE, role_has_permission
from app.core.guards import UNAUTHORIZED_MESSAGE, guard_admin
from app.database.models import Category, Movie, MovieLink
from app.database.models.admin import Admin
from app.keyboards.admin_menu import (
    get_admin_dashboard_keyboard,
    get_movie_edit_category_keyboard,
    get_movie_edit_confirm_keyboard,
    get_movie_edit_field_keyboard,
    get_movie_edit_links_menu_keyboard,
    get_movie_edit_menu_keyboard,
    get_movie_edit_poster_keyboard,
    get_movie_edit_search_keyboard,
    get_movie_edit_search_results_keyboard,
    get_movie_edit_single_link_keyboard,
    get_movie_edit_success_keyboard,
    get_movie_management_keyboard,
)
from app.services import audit_service, movie_admin_service
from app.services.catalogue_service import PaginationResult
from app.states.movie import MovieEditStates


@pytest.fixture
def memory_fsm_context() -> FSMContext:
    """Provide a real FSMContext backed by in-memory storage."""
    storage = MemoryStorage()
    key = StorageKey(bot_id=123456, chat_id=1001, user_id=1001)
    return FSMContext(storage=storage, key=key)


# ==============================================================================
# 1. DASHBOARD & KEYBOARDS INTEGRATION
# ==============================================================================


def test_dashboard_keyboard_has_edit_movie_for_authorized_roles():
    """OWNER, ADMIN, and CONTENT_ADMIN see '✏️ Edit Movie' on admin dashboard."""
    for role in (AdminRole.OWNER.value, AdminRole.ADMIN.value, AdminRole.CONTENT_ADMIN.value):
        kb = get_admin_dashboard_keyboard(role)
        assert isinstance(kb, ReplyKeyboardMarkup)
        button_texts = [btn.text for row in kb.keyboard for btn in row]
        assert "✏️ Edit Movie" in button_texts, f"Missing '✏️ Edit Movie' button for role {role}"


def test_dashboard_keyboard_does_not_disturb_existing_buttons():
    """Admin dashboard retains Add Movie and preserves Admin Management role gating."""
    kb_owner = get_admin_dashboard_keyboard(AdminRole.OWNER.value)
    assert isinstance(kb_owner, ReplyKeyboardMarkup)
    btns_owner = [btn.text for row in kb_owner.keyboard for btn in row]
    assert "🎬 Add Movie" in btns_owner
    assert "✏️ Edit Movie" in btns_owner
    assert "👥 Admin Management" in btns_owner

    kb_content = get_admin_dashboard_keyboard(AdminRole.CONTENT_ADMIN.value)
    assert isinstance(kb_content, ReplyKeyboardMarkup)
    btns_content = [btn.text for row in kb_content.keyboard for btn in row]
    assert "🎬 Add Movie" in btns_content
    assert "✏️ Edit Movie" in btns_content
    assert "👥 Admin Management" not in btns_content


def test_movie_management_keyboard_has_edit_movie():
    """Movie management sub-menu has Add Movie, Edit Movie, Go Back, and Admin Dashboard."""
    kb = get_movie_management_keyboard()
    assert isinstance(kb, ReplyKeyboardMarkup)
    texts = [btn.text for row in kb.keyboard for btn in row]
    assert "🎬 Add Movie" in texts
    assert "✏️ Edit Movie" in texts
    assert "⬅️ Go Back" in texts
    assert "🏠 Admin Dashboard" in texts


def test_edit_keyboards_structure():
    """Verify ReplyKeyboardMarkup builders for all edit-related keyboards."""
    kb_search = get_movie_edit_search_keyboard()
    assert isinstance(kb_search, ReplyKeyboardMarkup)
    assert kb_search.keyboard[0][0].text == "❌ CANCEL"

    movies = [
        Movie(id=1, title="Manichitrathazhu", release_year=1993, is_active=True),
        Movie(id=2, title="Spadikam", release_year=1995, is_active=True),
    ]
    kb_res = get_movie_edit_search_results_keyboard(movies=movies, page=1, total_pages=3)
    assert isinstance(kb_res, ReplyKeyboardMarkup)
    texts_res = [btn.text for row in kb_res.keyboard for btn in row]
    assert any("Manichitrathazhu" in t and "[#1]" in t for t in texts_res)
    assert any("Spadikam" in t and "[#2]" in t for t in texts_res)
    assert "➡️ Next" in texts_res
    assert "🔍 New Search" in texts_res
    assert "❌ CANCEL" in texts_res

    kb_menu = get_movie_edit_menu_keyboard("Manichitrathazhu")
    assert isinstance(kb_menu, ReplyKeyboardMarkup)
    texts_menu = [btn.text for row in kb_menu.keyboard for btn in row]
    for label in ("📝 Title", "📄 Description", "📅 Year", "📁 Category", "🖼️ Poster", "🔗 Links", "👁️ Review & Save", "❌ CANCEL"):
        assert label in texts_menu

    kb_field_noclear = get_movie_edit_field_keyboard("title", allow_clear=False)
    texts_fn = [btn.text for row in kb_field_noclear.keyboard for btn in row]
    assert "⏭ Keep Current" in texts_fn
    assert "🔙 Back to Edit Menu" in texts_fn
    assert "❌ CANCEL" in texts_fn

    kb_field_clear = get_movie_edit_field_keyboard("description", allow_clear=True)
    texts_fc = [btn.text for row in kb_field_clear.keyboard for btn in row]
    assert "🗑️ Clear" in texts_fc
    assert "⏭ Keep Current" in texts_fc

    cat1 = Category(id=1, name="Classics", is_active=True)
    cat2 = Category(id=2, name="New Wave", is_active=True)
    kb_cat = get_movie_edit_category_keyboard([cat1, cat2])
    texts_cat = [btn.text for row in kb_cat.keyboard for btn in row]
    assert "📁 Classics" in texts_cat
    assert "📁 New Wave" in texts_cat
    assert "⏭ Keep Current" in texts_cat
    assert "🔙 Back to Edit Menu" in texts_cat

    kb_poster_with_id = get_movie_edit_poster_keyboard(has_poster=True)
    texts_p = [btn.text for row in kb_poster_with_id.keyboard for btn in row]
    assert "🗑️ Remove Poster" in texts_p
    assert "⏭ Keep Current" in texts_p
    assert "🔙 Back to Edit Menu" in texts_p

    links = [
        {"link_type": "WATCH", "label": "Hotstar", "url": "https://hotstar.com"},
        {"link_type": "DOWNLOAD", "label": "Drive", "url": "https://drive.google.com"},
    ]
    kb_links = get_movie_edit_links_menu_keyboard(links)
    texts_links = [btn.text for row in kb_links.keyboard for btn in row]
    assert any("Hotstar" in t for t in texts_links)
    assert any("Drive" in t for t in texts_links)
    assert "➕ Add Link" in texts_links
    assert "✅ Keep / Done" in texts_links

    kb_single_link = get_movie_edit_single_link_keyboard(0)
    texts_sl = [btn.text for row in kb_single_link.keyboard for btn in row]
    for label in ("🏷️ Edit Type", "✏️ Edit Label", "🔗 Edit URL", "🗑️ Remove Link", "🔙 Back to Links"):
        assert label in texts_sl

    kb_confirm = get_movie_edit_confirm_keyboard()
    texts_c = [btn.text for row in kb_confirm.keyboard for btn in row]
    assert "✅ Confirm Save" in texts_c
    assert "✏️ Continue Editing" in texts_c
    assert "❌ CANCEL" in texts_c

    kb_success = get_movie_edit_success_keyboard()
    texts_s = [btn.text for row in kb_success.keyboard for btn in row]
    assert "✏️ Edit Movie" in texts_s
    assert "🏠 Admin Dashboard" in texts_s


# ==============================================================================
# 2. ACCESS CONTROL & AUTHORIZATION
# ==============================================================================


def test_edit_movie_authorization_permissions():
    """Verify OWNER, ADMIN, and CONTENT_ADMIN possess movies.manage permission."""
    for role in (AdminRole.OWNER, AdminRole.ADMIN, AdminRole.CONTENT_ADMIN):
        assert role_has_permission(role, AdminPermission.MOVIES_MANAGE.value) is True


@pytest.mark.asyncio
async def test_unauthorized_user_cannot_start_edit_movie():
    """Non-admin user triggering Edit Movie is rejected and audited."""
    from app.handlers.admin_movie_edit import start_edit_movie

    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    res_none = MagicMock()
    res_none.scalar_one_or_none.return_value = None
    mock_session.execute.return_value = res_none

    mock_msg = AsyncMock(spec=Message)
    mock_msg.text = "✏️ Edit Movie"
    mock_msg.from_user = TelegramUser(id=999999, is_bot=False, first_name="Intruder")
    mock_msg.answer = AsyncMock()
    mock_state = AsyncMock(spec=FSMContext)

    with patch("app.handlers.admin_movie_edit.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await start_edit_movie(mock_msg, mock_state)

        mock_msg.answer.assert_called_once_with(UNAUTHORIZED_MESSAGE)
        assert mock_session.add.called
        assert mock_session.commit.called
        mock_state.set_state.assert_not_called()


@pytest.mark.asyncio
async def test_inactive_admin_cannot_access_edit_movie():
    """Deactivated administrator is rejected when attempting to start Edit Movie."""
    from app.handlers.admin_movie_edit import start_edit_movie

    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    res_none = MagicMock()
    res_none.scalar_one_or_none.return_value = None
    mock_session.execute.return_value = res_none

    mock_msg = AsyncMock(spec=Message)
    mock_msg.text = "✏️ Edit Movie"
    mock_msg.from_user = TelegramUser(id=888888, is_bot=False, first_name="InactiveAdmin")
    mock_msg.answer = AsyncMock()
    mock_state = AsyncMock(spec=FSMContext)

    with patch("app.handlers.admin_movie_edit.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await start_edit_movie(mock_msg, mock_state)
        mock_msg.answer.assert_called_once_with(UNAUTHORIZED_MESSAGE)


@pytest.mark.asyncio
async def test_unauthorized_user_cannot_select_movie():
    """Non-admin cannot bypass FSM to select movie for edit."""
    from app.handlers.admin_movie_edit import process_movie_selection

    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    res_none = MagicMock()
    res_none.scalar_one_or_none.return_value = None
    mock_session.execute.return_value = res_none

    mock_msg = AsyncMock(spec=Message)
    mock_msg.text = "🎬 Movie [#42]"
    mock_msg.from_user = TelegramUser(id=999999, is_bot=False, first_name="Hacker")
    mock_msg.answer = AsyncMock()
    mock_state = AsyncMock(spec=FSMContext)
    mock_state.get_data.return_value = {"displayed_edit_movies": {"🎬 Movie [#42]": 42}}

    with patch("app.handlers.admin_movie_edit.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await process_movie_selection(mock_msg, mock_state)
        mock_msg.answer.assert_called_once_with(UNAUTHORIZED_MESSAGE)


@pytest.mark.asyncio
async def test_unauthorized_user_cannot_confirm_save_edit():
    """Non-admin cannot bypass FSM to execute Confirm Save directly."""
    from app.handlers.admin_movie_edit import confirm_and_save_movie_edits

    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    res_none = MagicMock()
    res_none.scalar_one_or_none.return_value = None
    mock_session.execute.return_value = res_none

    mock_msg = AsyncMock(spec=Message)
    mock_msg.text = "✅ Confirm Save"
    mock_msg.from_user = TelegramUser(id=999999, is_bot=False, first_name="Hacker")
    mock_msg.answer = AsyncMock()
    mock_state = AsyncMock(spec=FSMContext)
    mock_state.get_state.return_value = MovieEditStates.waiting_for_confirmation.state
    mock_state.get_data.return_value = {"movie_id": 42}

    with patch("app.handlers.admin_movie_edit.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await confirm_and_save_movie_edits(mock_msg, mock_state)
        mock_msg.answer.assert_called_once_with(UNAUTHORIZED_MESSAGE)


# ==============================================================================
# 3. SERVICE LAYER VALIDATION & PERSISTENCE
# ==============================================================================


@pytest.mark.asyncio
async def test_search_movies_for_admin():
    """search_movies_for_admin delegates cleanly to catalogue_service.search_movies."""
    mock_session = AsyncMock()
    fake_res = PaginationResult(items=[], total_count=0, page=1, page_size=6, total_pages=0)

    with patch("app.services.movie_admin_service.catalogue_service.search_movies", return_value=fake_res) as mock_search:
        res = await movie_admin_service.search_movies_for_admin(mock_session, query="Drishyam", page=1, page_size=6)
        assert res == fake_res
        mock_search.assert_called_once_with(session=mock_session, query="Drishyam", page=1, page_size=6)


@pytest.mark.asyncio
async def test_get_movie_for_edit():
    """get_movie_for_edit returns movie, active links, and category."""
    mock_session = AsyncMock()
    movie = Movie(id=10, title="Premam", release_year=2015, category_id=1, is_active=True)
    link = MovieLink(id=1, movie_id=10, link_type="WATCH", label="Hotstar", url="https://hotstar.com", is_active=True)
    category = Category(id=1, name="Romance", is_active=True)

    with patch("app.services.movie_admin_service.catalogue_service.get_movie_by_id", return_value=movie), \
         patch("app.services.movie_admin_service.catalogue_service.get_movie_links", return_value=[link]):
        mock_session.get.return_value = category

        m, links, cat = await movie_admin_service.get_movie_for_edit(mock_session, 10)
        assert m.title == "Premam"
        assert len(links) == 1
        assert cat.name == "Romance"

    # Inactive movie returns None
    movie_inactive = Movie(id=11, title="Deleted", is_active=False)
    with patch("app.services.movie_admin_service.catalogue_service.get_movie_by_id", return_value=movie_inactive):
        m, links, cat = await movie_admin_service.get_movie_for_edit(mock_session, 11)
        assert m is None
        assert links == []
        assert cat is None


@pytest.mark.asyncio
async def test_update_movie_unauthorized():
    """Actor without movies.manage permission is rejected and audit log recorded."""
    mock_session = AsyncMock()
    admin = Admin(id=2, telegram_id=12345, role="viewer", is_active=True)

    with patch("app.services.movie_admin_service.admin_service.get_admin", return_value=admin), \
         patch("app.services.movie_admin_service.audit_service.log_audit_event") as mock_audit:
        success, msg, movie, changed = await movie_admin_service.update_movie(
            mock_session, actor_telegram_id=12345, movie_id=10, data={"title": "New Title"}
        )
        assert success is False
        assert "Unauthorized" in msg
        assert movie is None
        mock_audit.assert_called_once()
        assert mock_audit.call_args[1]["action"] == "movie.edit_failed"


@pytest.mark.asyncio
async def test_update_movie_not_found():
    """Missing or deleted movie returns error and logs movie.edit_failed."""
    mock_session = AsyncMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    mock_session.get.return_value = None  # Movie not found

    with patch("app.services.movie_admin_service.admin_service.get_admin", return_value=admin), \
         patch("app.services.movie_admin_service.audit_service.log_audit_event") as mock_audit:
        success, msg, movie, changed = await movie_admin_service.update_movie(
            mock_session, actor_telegram_id=7412083181, movie_id=999, data={"title": "New Title"}
        )
        assert success is False
        assert "not found" in msg
        assert movie is None
        assert mock_audit.call_args[1]["action"] == "movie.edit_failed"


@pytest.mark.asyncio
async def test_update_movie_field_validations():
    """update_movie validates title, year, category, links, and description lengths."""
    mock_session = AsyncMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    movie = Movie(id=10, title="Original", release_year=2020, is_active=True)

    with patch("app.services.movie_admin_service.admin_service.get_admin", return_value=admin):
        mock_session.get.return_value = movie

        # Empty title
        ok, msg, _, _ = await movie_admin_service.update_movie(mock_session, 7412083181, 10, {"title": "   "})
        assert ok is False
        assert "cannot be empty" in msg

        # Overlength title
        ok, msg, _, _ = await movie_admin_service.update_movie(mock_session, 7412083181, 10, {"title": "X" * 257})
        assert ok is False
        assert "cannot exceed 256" in msg

        # Invalid release year
        ok, msg, _, _ = await movie_admin_service.update_movie(mock_session, 7412083181, 10, {"release_year": 1850})
        assert ok is False
        assert "Invalid release year" in msg

        # Overlength description
        ok, msg, _, _ = await movie_admin_service.update_movie(mock_session, 7412083181, 10, {"description": "D" * 3001})
        assert ok is False
        assert "cannot exceed 3000" in msg

        # Too many links
        ok, msg, _, _ = await movie_admin_service.update_movie(
            mock_session, 7412083181, 10, {"links": [{"link_type": "WATCH", "label": "L", "url": "https://a.com"}] * 11}
        )
        assert ok is False
        assert "Maximum allowed is 10" in msg

        # Invalid link type
        ok, msg, _, _ = await movie_admin_service.update_movie(
            mock_session, 7412083181, 10, {"links": [{"link_type": "BAD", "label": "L", "url": "https://a.com"}]}
        )
        assert ok is False
        assert "Invalid link type" in msg

        # Invalid link URL
        ok, msg, _, _ = await movie_admin_service.update_movie(
            mock_session, 7412083181, 10, {"links": [{"link_type": "WATCH", "label": "L", "url": "javascript:alert(1)"}]}
        )
        assert ok is False
        assert "Invalid link URL" in msg


@pytest.mark.asyncio
async def test_update_movie_atomic_persistence_and_diff_tracking():
    """update_movie persists modifications atomically, detects diffs, and logs audit success."""
    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    mock_session.delete = AsyncMock()
    mock_session.flush = AsyncMock()
    mock_session.commit = AsyncMock()

    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    movie = Movie(
        id=10,
        title="Old Title",
        description="Old Description",
        release_year=2020,
        category_id=1,
        poster_file_id="old_poster_id",
        is_active=True,
    )
    category = Category(id=2, name="Drama", is_active=True)

    # Mock movie lookup and category lookup
    def fake_get(model, pk):
        if model == Movie:
            return movie
        if model == Category and pk == 2:
            return category
        return None
    mock_session.get.side_effect = fake_get

    # Existing links
    existing_links_res = MagicMock()
    existing_link = MovieLink(id=1, movie_id=10, link_type="WATCH", label="Old Link", url="https://old.com", is_active=True)
    existing_links_res.scalars.return_value.all.return_value = [existing_link]
    mock_session.execute.return_value = existing_links_res

    update_payload = {
        "title": "New Title",
        "description": "Updated description",
        "release_year": 2021,
        "category_id": 2,
        "poster_action": "replace",
        "poster_file_id": "new_poster_id",
        "links": [
            {"link_type": "WATCH", "label": "Hotstar", "url": "https://hotstar.com"},
            {"link_type": "TELEGRAM", "label": "Channel", "url": "https://t.me/channel"},
        ],
    }

    with patch("app.services.movie_admin_service.admin_service.get_admin", return_value=admin), \
         patch("app.services.movie_admin_service.audit_service.log_audit_event") as mock_audit:

        ok, msg, updated_movie, diff = await movie_admin_service.update_movie(
            session=mock_session,
            actor_telegram_id=7412083181,
            movie_id=10,
            data=update_payload,
        )

        assert ok is True
        assert "Movie updated successfully" in msg
        assert updated_movie.title == "New Title"
        assert updated_movie.description == "Updated description"
        assert updated_movie.release_year == 2021
        assert updated_movie.category_id == 2
        assert updated_movie.poster_file_id == "new_poster_id"

        # Check diff dict
        assert "title" in diff
        assert diff["title"]["old"] == "Old Title"
        assert diff["title"]["new"] == "New Title"
        assert "links" in diff
        assert diff["links"]["old_count"] == 1
        assert diff["links"]["new_count"] == 2

        # Verify old links deleted and new links added
        mock_session.delete.assert_called_once_with(existing_link)
        assert mock_session.add.call_count == 2
        mock_session.commit.assert_called_once()

        # Audit log verified
        assert mock_audit.call_count == 1
        audit_call = mock_audit.call_args[1]
        assert audit_call["action"] == "movie.edit_success"
        assert audit_call["success"] is True
        assert "New Title" in audit_call["details"]


@pytest.mark.asyncio
async def test_update_movie_preserves_unchanged_fields():
    """Unchanged fields remain intact and are not reported in diff."""
    mock_session = AsyncMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    movie = Movie(
        id=15,
        title="Unchanged Title",
        description="Preserved description",
        release_year=2018,
        category_id=1,
        poster_file_id="preserved_poster",
        is_active=True,
    )

    mock_session.get.return_value = movie

    with patch("app.services.movie_admin_service.admin_service.get_admin", return_value=admin), \
         patch("app.services.movie_admin_service.audit_service.log_audit_event"):

        # Only change title
        ok, msg, updated_movie, diff = await movie_admin_service.update_movie(
            mock_session, 7412083181, 15, {"title": "Updated Title Only"}
        )

        assert ok is True
        assert updated_movie.title == "Updated Title Only"
        assert updated_movie.description == "Preserved description"
        assert updated_movie.release_year == 2018
        assert updated_movie.poster_file_id == "preserved_poster"
        assert list(diff.keys()) == ["title"]


@pytest.mark.asyncio
async def test_update_movie_rollback_on_database_error():
    """Database exception triggers session.rollback() and logs movie.edit_failed."""
    mock_session = AsyncMock()
    mock_session.commit.side_effect = RuntimeError("DB Connection Terminated")
    mock_session.rollback = AsyncMock()

    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    movie = Movie(id=20, title="Crash Movie", is_active=True)
    mock_session.get.return_value = movie

    with patch("app.services.movie_admin_service.admin_service.get_admin", return_value=admin), \
         patch("app.services.movie_admin_service.audit_service.log_audit_event") as mock_audit:

        ok, msg, res_m, diff = await movie_admin_service.update_movie(
            mock_session, 7412083181, 20, {"title": "Will Fail"}
        )

        assert ok is False
        assert "error occurred" in msg.lower()
        assert res_m is None
        mock_session.rollback.assert_called_once()
        assert any(call[1]["action"] == "movie.edit_failed" for call in mock_audit.call_args_list)


# ==============================================================================
# 4. FSM WORKFLOW & HANDLERS
# ==============================================================================


@pytest.mark.asyncio
async def test_fsm_start_edit_movie_prompts_search(memory_fsm_context: FSMContext):
    """Triggering admin:movie:edit sets waiting_for_search_query and sends prompt."""
    from app.handlers.admin_movie_edit import start_edit_movie

    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)

    with patch("app.handlers.admin_movie_edit.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie_edit.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        msg_start = AsyncMock(spec=Message)
        msg_start.text = "✏️ Edit Movie"
        msg_start.answer = AsyncMock()

        await start_edit_movie(msg_start, memory_fsm_context)

        assert await memory_fsm_context.get_state() == MovieEditStates.waiting_for_search_query.state
        msg_start.answer.assert_called_once()
        assert "Edit Movie — Search" in msg_start.answer.call_args[0][0]


@pytest.mark.asyncio
async def test_fsm_search_query_empty_rejection(memory_fsm_context: FSMContext):
    """Empty or whitespace search query is rejected without transitioning state."""
    from app.handlers.admin_movie_edit import process_search_query

    await memory_fsm_context.set_state(MovieEditStates.waiting_for_search_query)

    msg = AsyncMock(spec=Message)
    msg.text = "   "
    msg.answer = AsyncMock()

    await process_search_query(msg, memory_fsm_context)

    msg.answer.assert_called_once()
    assert "Search query cannot be empty" in msg.answer.call_args[0][0]
    assert await memory_fsm_context.get_state() == MovieEditStates.waiting_for_search_query.state


@pytest.mark.asyncio
async def test_fsm_search_query_no_results(memory_fsm_context: FSMContext):
    """Search query with 0 results prompts user to try another search."""
    from app.handlers.admin_movie_edit import process_search_query

    await memory_fsm_context.set_state(MovieEditStates.waiting_for_search_query)

    msg = AsyncMock(spec=Message)
    msg.text = "NonExistentFilmXYZ"
    msg.from_user = TelegramUser(id=7412083181, is_bot=False, first_name="Owner")
    msg.answer = AsyncMock()

    mock_session = AsyncMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    empty_res = PaginationResult(items=[], total_count=0, page=1, page_size=6, total_pages=0)

    with patch("app.handlers.admin_movie_edit.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie_edit.movie_admin_service.search_movies_for_admin", return_value=empty_res), \
         patch("app.handlers.admin_movie_edit.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await process_search_query(msg, memory_fsm_context)

        msg.answer.assert_called_once()
        assert "No movies found matching" in msg.answer.call_args[0][0]
        assert await memory_fsm_context.get_state() == MovieEditStates.waiting_for_search_query.state


@pytest.mark.asyncio
async def test_fsm_search_query_results_and_pagination(memory_fsm_context: FSMContext):
    """Valid search query displays paginated results and transitions to selecting_movie."""
    from app.handlers.admin_movie_edit import process_search_pagination, process_search_query

    await memory_fsm_context.set_state(MovieEditStates.waiting_for_search_query)

    msg = AsyncMock(spec=Message)
    msg.text = "Lucifer"
    msg.from_user = TelegramUser(id=7412083181, is_bot=False, first_name="Owner")
    msg.answer = AsyncMock()

    mock_session = AsyncMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    m1 = Movie(id=1, title="Lucifer", release_year=2019, is_active=True)
    m2 = Movie(id=2, title="Empuraan (Lucifer 2)", release_year=2025, is_active=True)
    p1_res = PaginationResult(items=[m1], total_count=2, page=1, page_size=1, total_pages=2)
    p2_res = PaginationResult(items=[m2], total_count=2, page=2, page_size=1, total_pages=2)

    with patch("app.handlers.admin_movie_edit.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie_edit.movie_admin_service.search_movies_for_admin", return_value=p1_res), \
         patch("app.handlers.admin_movie_edit.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await process_search_query(msg, memory_fsm_context)

        assert await memory_fsm_context.get_state() == MovieEditStates.selecting_movie.state
        data = await memory_fsm_context.get_data()
        assert data["search_query"] == "Lucifer"
        assert data["current_page"] == 1

        # Test Pagination to Page 2
        msg_page = AsyncMock(spec=Message)
        msg_page.text = "➡️ Next"
        msg_page.answer = AsyncMock()

        admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
        with patch("app.handlers.admin_movie_edit.guard_admin", return_value=admin), \
             patch("app.handlers.admin_movie_edit.movie_admin_service.search_movies_for_admin", return_value=p2_res):
            await process_search_pagination(msg_page, memory_fsm_context)

            data_p2 = await memory_fsm_context.get_data()
            assert data_p2["current_page"] == 2
            msg_page.answer.assert_called_once()
            kb = msg_page.answer.call_args[1]["reply_markup"]
            button_texts = [btn.text for row in kb.keyboard for btn in row]
            assert any("Empuraan" in t for t in button_texts)


@pytest.mark.asyncio
async def test_fsm_select_movie_loads_state_and_edit_menu(memory_fsm_context: FSMContext):
    """Selecting a movie loads original attributes and sets editing_menu state."""
    from app.handlers.admin_movie_edit import process_movie_selection

    await memory_fsm_context.set_state(MovieEditStates.selecting_movie)
    await memory_fsm_context.set_data({
        "displayed_edit_movies": {"🎬 Kumbalangi Nights (2019) [#55]": 55}
    })

    mock_session = AsyncMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    movie = Movie(
        id=55,
        title="Kumbalangi Nights",
        description="Four brothers living in Kumbalangi.",
        release_year=2019,
        category_id=1,
        poster_file_id="poster_file_kumbalangi",
        is_active=True,
    )
    cat = Category(id=1, name="Drama", is_active=True)
    link = MovieLink(id=1, movie_id=55, link_type="WATCH", label="Prime", url="https://primevideo.com", is_active=True)

    msg = AsyncMock(spec=Message)
    msg.text = "🎬 Kumbalangi Nights (2019) [#55]"
    msg.from_user = TelegramUser(id=7412083181, is_bot=False, first_name="Owner")
    msg.answer = AsyncMock()

    with patch("app.handlers.admin_movie_edit.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie_edit.movie_admin_service.get_movie_for_edit", return_value=(movie, [link], cat)), \
         patch("app.handlers.admin_movie_edit.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await process_movie_selection(msg, memory_fsm_context)

        assert await memory_fsm_context.get_state() == MovieEditStates.editing_menu.state
        data = await memory_fsm_context.get_data()
        assert data["movie_id"] == 55
        assert data["title"] == "Kumbalangi Nights"
        assert data["description"] == "Four brothers living in Kumbalangi."
        assert data["release_year"] == 2019
        assert data["category_id"] == 1
        assert data["category_name"] == "Drama"
        assert len(data["links"]) == 1
        assert data["orig_title"] == "Kumbalangi Nights"


@pytest.mark.asyncio
async def test_fsm_edit_title_flow(memory_fsm_context: FSMContext):
    """Editing title: validation, update, and keep current."""
    from app.handlers.admin_movie_edit import process_edit_title, start_edit_field_title

    await memory_fsm_context.set_state(MovieEditStates.editing_menu)
    await memory_fsm_context.set_data({"title": "Original Title", "orig_title": "Original Title"})

    # 1. Enter edit title
    msg_enter = AsyncMock(spec=Message)
    msg_enter.text = "✏️ Title"
    msg_enter.answer = AsyncMock()

    await start_edit_field_title(msg_enter, memory_fsm_context)
    assert await memory_fsm_context.get_state() == MovieEditStates.editing_title.state

    # 2. Reject empty title
    msg_empty = AsyncMock(spec=Message)
    msg_empty.text = "   "
    msg_empty.answer = AsyncMock()
    await process_edit_title(msg_empty, memory_fsm_context)
    assert "cannot be empty" in msg_empty.answer.call_args[0][0]
    assert await memory_fsm_context.get_state() == MovieEditStates.editing_title.state

    # 3. Reject overlength title
    msg_long = AsyncMock(spec=Message)
    msg_long.text = "T" * 260
    msg_long.answer = AsyncMock()
    await process_edit_title(msg_long, memory_fsm_context)
    assert "cannot exceed 256" in msg_long.answer.call_args[0][0]

    # 4. Valid title updates state and returns to edit menu
    msg_valid = AsyncMock(spec=Message)
    msg_valid.text = "Updated Title"
    msg_valid.answer = AsyncMock()
    await process_edit_title(msg_valid, memory_fsm_context)
    assert await memory_fsm_context.get_state() == MovieEditStates.editing_menu.state
    data = await memory_fsm_context.get_data()
    assert data["title"] == "Updated Title"

    # 5. Keep current title
    await memory_fsm_context.set_state(MovieEditStates.editing_title)
    from app.handlers.admin_movie_edit import keep_edit_title
    msg_keep = AsyncMock(spec=Message)
    msg_keep.text = "✅ Keep Current"
    msg_keep.answer = AsyncMock()
    await keep_edit_title(msg_keep, memory_fsm_context)
    assert await memory_fsm_context.get_state() == MovieEditStates.editing_menu.state


@pytest.mark.asyncio
async def test_fsm_edit_description_flow(memory_fsm_context: FSMContext):
    """Editing description: update, clear to None, and keep current."""
    from app.handlers.admin_movie_edit import (
        clear_edit_description,
        keep_edit_description,
        process_edit_description,
    )

    await memory_fsm_context.set_state(MovieEditStates.editing_description)
    await memory_fsm_context.set_data({"description": "Current description", "orig_description": "Current description"})

    # 1. Update description
    msg = AsyncMock(spec=Message)
    msg.text = "Brand new synopsis for the movie."
    msg.answer = AsyncMock()
    await process_edit_description(msg, memory_fsm_context)
    data = await memory_fsm_context.get_data()
    assert data["description"] == "Brand new synopsis for the movie."
    assert await memory_fsm_context.get_state() == MovieEditStates.editing_menu.state

    # 2. Clear description
    await memory_fsm_context.set_state(MovieEditStates.editing_description)
    msg_clear = AsyncMock(spec=Message)
    msg_clear.text = "🗑 Clear Description"
    msg_clear.answer = AsyncMock()
    await clear_edit_description(msg_clear, memory_fsm_context)
    data_cleared = await memory_fsm_context.get_data()
    assert data_cleared["description"] is None
    assert await memory_fsm_context.get_state() == MovieEditStates.editing_menu.state

    # 3. Keep current description
    await memory_fsm_context.set_state(MovieEditStates.editing_description)
    msg_keep = AsyncMock(spec=Message)
    msg_keep.text = "✅ Keep Current"
    msg_keep.answer = AsyncMock()
    await keep_edit_description(msg_keep, memory_fsm_context)
    assert await memory_fsm_context.get_state() == MovieEditStates.editing_menu.state


@pytest.mark.asyncio
async def test_fsm_edit_year_flow(memory_fsm_context: FSMContext):
    """Editing release year: validation (1900-2100), update, and keep current."""
    from app.handlers.admin_movie_edit import keep_edit_year, process_edit_year

    await memory_fsm_context.set_state(MovieEditStates.editing_year)
    await memory_fsm_context.set_data({"release_year": 2010, "orig_release_year": 2010})

    # Reject non-numeric
    msg_nan = AsyncMock(spec=Message)
    msg_nan.text = "twenty-ten"
    msg_nan.answer = AsyncMock()
    await process_edit_year(msg_nan, memory_fsm_context)
    assert "numeric year" in msg_nan.answer.call_args[0][0]

    # Reject out of range
    msg_oor = AsyncMock(spec=Message)
    msg_oor.text = "1899"
    msg_oor.answer = AsyncMock()
    await process_edit_year(msg_oor, memory_fsm_context)
    assert "between 1900 and 2100" in msg_oor.answer.call_args[0][0]

    # Valid year
    msg_ok = AsyncMock(spec=Message)
    msg_ok.text = "2024"
    msg_ok.answer = AsyncMock()
    await process_edit_year(msg_ok, memory_fsm_context)
    data = await memory_fsm_context.get_data()
    assert data["release_year"] == 2024
    assert await memory_fsm_context.get_state() == MovieEditStates.editing_menu.state

    # Keep year
    await memory_fsm_context.set_state(MovieEditStates.editing_year)
    msg_keep = AsyncMock(spec=Message)
    msg_keep.text = "✅ Keep Current"
    msg_keep.answer = AsyncMock()
    await keep_edit_year(msg_keep, memory_fsm_context)
    assert await memory_fsm_context.get_state() == MovieEditStates.editing_menu.state


@pytest.mark.asyncio
async def test_fsm_edit_category_flow(memory_fsm_context: FSMContext):
    """Editing category: select from active categories and keep current."""
    from app.handlers.admin_movie_edit import keep_edit_category, process_edit_category

    await memory_fsm_context.set_state(MovieEditStates.editing_category)
    await memory_fsm_context.set_data({
        "category_id": 1,
        "category_name": "Old Cat",
        "displayed_categories": {"📁 Action Thriller": 3},
    })

    mock_session = AsyncMock()
    new_cat = Category(id=3, name="Action Thriller", is_active=True)
    mock_session.get.return_value = new_cat

    # Select new category
    msg_cat = AsyncMock(spec=Message)
    msg_cat.text = "📁 Action Thriller"
    msg_cat.answer = AsyncMock()

    with patch("app.handlers.admin_movie_edit.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await process_edit_category(msg_cat, memory_fsm_context)

        data = await memory_fsm_context.get_data()
        assert data["category_id"] == 3
        assert data["category_name"] == "Action Thriller"
        assert await memory_fsm_context.get_state() == MovieEditStates.editing_menu.state

    # Keep category
    await memory_fsm_context.set_state(MovieEditStates.editing_category)
    msg_keep = AsyncMock(spec=Message)
    msg_keep.text = "✅ Keep Current"
    msg_keep.answer = AsyncMock()
    await keep_edit_category(msg_keep, memory_fsm_context)
    assert await memory_fsm_context.get_state() == MovieEditStates.editing_menu.state


@pytest.mark.asyncio
async def test_fsm_edit_poster_flow(memory_fsm_context: FSMContext):
    """Editing poster: replace with photo, remove, and keep current."""
    from app.handlers.admin_movie_edit import (
        keep_edit_poster,
        process_edit_poster_photo,
        remove_edit_poster,
    )

    await memory_fsm_context.set_state(MovieEditStates.editing_poster)
    await memory_fsm_context.set_data({"poster_file_id": "old_fid", "poster_action": "keep"})

    # 1. Replace with photo
    msg = AsyncMock(spec=Message)
    photo = PhotoSize(file_id="new_photo_fid", file_unique_id="u1", width=100, height=100)
    msg.photo = [photo]
    msg.answer = AsyncMock()

    await process_edit_poster_photo(msg, memory_fsm_context)
    data = await memory_fsm_context.get_data()
    assert data["poster_file_id"] == "new_photo_fid"
    assert data["poster_action"] == "replace"
    assert await memory_fsm_context.get_state() == MovieEditStates.editing_menu.state

    # 2. Remove poster
    await memory_fsm_context.set_state(MovieEditStates.editing_poster)
    msg_rem = AsyncMock(spec=Message)
    msg_rem.text = "🗑 Remove Poster"
    msg_rem.answer = AsyncMock()

    await remove_edit_poster(msg_rem, memory_fsm_context)
    data_rem = await memory_fsm_context.get_data()
    assert data_rem["poster_action"] == "remove"
    assert await memory_fsm_context.get_state() == MovieEditStates.editing_menu.state

    # 3. Keep poster
    await memory_fsm_context.set_state(MovieEditStates.editing_poster)
    msg_keep = AsyncMock(spec=Message)
    msg_keep.text = "✅ Keep Current"
    msg_keep.answer = AsyncMock()

    await keep_edit_poster(msg_keep, memory_fsm_context)
    assert await memory_fsm_context.get_state() == MovieEditStates.editing_menu.state


@pytest.mark.asyncio
async def test_fsm_links_management_full_lifecycle(memory_fsm_context: FSMContext):
    """Links management: add new link, edit label, edit url, delete link, and cap at 10."""
    from app.handlers.admin_movie_edit import (
        delete_single_link,
        done_manage_links,
        process_add_link_label,
        process_add_link_type,
        process_add_link_url,
        process_edit_link_label,
        process_edit_link_url,
        select_link_in_edit,
        start_add_link_in_edit,
        start_edit_link_label,
        start_edit_link_url,
    )

    await memory_fsm_context.set_state(MovieEditStates.managing_links)
    await memory_fsm_context.set_data({"links": []})

    # 1. Add link: select type
    msg_add = AsyncMock(spec=Message)
    msg_add.text = "➕ Add Link"
    msg_add.answer = AsyncMock()
    await start_add_link_in_edit(msg_add, memory_fsm_context)
    assert await memory_fsm_context.get_state() == MovieEditStates.adding_link_type.state

    # Select link type WATCH
    msg_type = AsyncMock(spec=Message)
    msg_type.text = "👁️ Watch"
    msg_type.answer = AsyncMock()
    await process_add_link_type(msg_type, memory_fsm_context)
    assert await memory_fsm_context.get_state() == MovieEditStates.adding_link_label.state
    assert (await memory_fsm_context.get_data())["new_link_type"] == "WATCH"

    # Input label
    msg_lbl = AsyncMock(spec=Message)
    msg_lbl.text = "Disney+ Hotstar"
    msg_lbl.answer = AsyncMock()
    await process_add_link_label(msg_lbl, memory_fsm_context)
    assert await memory_fsm_context.get_state() == MovieEditStates.adding_link_url.state
    assert (await memory_fsm_context.get_data())["new_link_label"] == "Disney+ Hotstar"

    # Input invalid url -> rejected
    msg_bad_url = AsyncMock(spec=Message)
    msg_bad_url.text = "not_a_valid_url"
    msg_bad_url.answer = AsyncMock()
    await process_add_link_url(msg_bad_url, memory_fsm_context)
    assert "Invalid URL" in msg_bad_url.answer.call_args[0][0]
    assert await memory_fsm_context.get_state() == MovieEditStates.adding_link_url.state

    # Input valid url -> added and returns to managing_links
    msg_good_url = AsyncMock(spec=Message)
    msg_good_url.text = "https://www.hotstar.com/watch/123"
    msg_good_url.answer = AsyncMock()
    await process_add_link_url(msg_good_url, memory_fsm_context)
    assert await memory_fsm_context.get_state() == MovieEditStates.managing_links.state
    data = await memory_fsm_context.get_data()
    assert len(data["links"]) == 1
    assert data["links"][0]["label"] == "Disney+ Hotstar"
    assert "displayed_edit_links" in data

    # 2. Select link and edit existing link label
    link_btn_text = next(iter(data["displayed_edit_links"].keys()))
    msg_sel = AsyncMock(spec=Message)
    msg_sel.text = link_btn_text
    msg_sel.answer = AsyncMock()
    await select_link_in_edit(msg_sel, memory_fsm_context)
    assert await memory_fsm_context.get_state() == MovieEditStates.managing_single_link.state

    msg_edit_lbl = AsyncMock(spec=Message)
    msg_edit_lbl.text = "✏️ Edit Label"
    msg_edit_lbl.answer = AsyncMock()
    await start_edit_link_label(msg_edit_lbl, memory_fsm_context)
    assert await memory_fsm_context.get_state() == MovieEditStates.editing_link_label.state

    msg_new_lbl = AsyncMock(spec=Message)
    msg_new_lbl.text = "Hotstar Premium"
    msg_new_lbl.answer = AsyncMock()
    await process_edit_link_label(msg_new_lbl, memory_fsm_context)
    assert await memory_fsm_context.get_state() == MovieEditStates.managing_links.state
    data = await memory_fsm_context.get_data()
    assert data["links"][0]["label"] == "Hotstar Premium"

    # 3. Select link and edit existing link url
    link_btn_text = next(iter(data["displayed_edit_links"].keys()))
    msg_sel2 = AsyncMock(spec=Message)
    msg_sel2.text = link_btn_text
    msg_sel2.answer = AsyncMock()
    await select_link_in_edit(msg_sel2, memory_fsm_context)

    msg_edit_url = AsyncMock(spec=Message)
    msg_edit_url.text = "🔗 Edit URL"
    msg_edit_url.answer = AsyncMock()
    await start_edit_link_url(msg_edit_url, memory_fsm_context)
    assert await memory_fsm_context.get_state() == MovieEditStates.editing_link_url.state

    msg_new_url = AsyncMock(spec=Message)
    msg_new_url.text = "https://www.hotstar.com/watch/456"
    msg_new_url.answer = AsyncMock()
    await process_edit_link_url(msg_new_url, memory_fsm_context)
    assert await memory_fsm_context.get_state() == MovieEditStates.managing_links.state
    data = await memory_fsm_context.get_data()
    assert data["links"][0]["url"] == "https://www.hotstar.com/watch/456"

    # 4. Cap at 10 links
    ten_links = [{"link_type": "WATCH", "label": f"L{i}", "url": f"https://example.com/{i}"} for i in range(10)]
    await memory_fsm_context.set_data({"links": ten_links})
    msg_over = AsyncMock(spec=Message)
    msg_over.text = "➕ Add Link"
    msg_over.answer = AsyncMock()
    await start_add_link_in_edit(msg_over, memory_fsm_context)
    msg_over.answer.assert_called_once()
    assert "Maximum link limit reached" in msg_over.answer.call_args[0][0]

    # 5. Delete link
    await memory_fsm_context.update_data(editing_link_idx=0)
    await memory_fsm_context.set_state(MovieEditStates.managing_single_link)
    msg_del = AsyncMock(spec=Message)
    msg_del.text = "🗑 Delete Link"
    msg_del.answer = AsyncMock()
    await delete_single_link(msg_del, memory_fsm_context)
    data = await memory_fsm_context.get_data()
    assert len(data["links"]) == 9

    # 6. Finish links editing returns to edit menu
    msg_done = AsyncMock(spec=Message)
    msg_done.text = "🔙 Back to Edit Menu"
    msg_done.answer = AsyncMock()
    await done_manage_links(msg_done, memory_fsm_context)
    assert await memory_fsm_context.get_state() == MovieEditStates.editing_menu.state


# ==============================================================================
# 5. REVIEW / CONFIRMATION & PREVIEW SAFETY
# ==============================================================================


def test_preview_formatting_indicators_and_safety():
    """format_movie_edit_preview_text indicates modified, new, and unchanged values."""
    from app.handlers.admin_movie_edit import format_movie_edit_preview_text

    data = {
        "title": "New Title",
        "orig_title": "Old Title",
        "release_year": 2024,
        "orig_release_year": 2020,
        "category_name": "New Cat",
        "orig_category_name": "Old Cat",
        "poster_action": "replace",
        "poster_file_id": "poster_fid",
        "description": "Short description",
        "orig_description": "Short description",
        "links": [{"link_type": "WATCH", "label": "Hotstar", "url": "https://hotstar.com"}],
        "orig_links": [],
    }

    preview = format_movie_edit_preview_text(data, max_length=3900)
    assert len(preview) <= 3900
    assert "[CHANGED]" in preview
    assert "New Title" in preview
    assert "2024" in preview
    assert "Hotstar" in preview


def test_preview_formatting_guaranteed_max_length_and_valid_html():
    """format_movie_edit_preview_text satisfies max_length and preserves valid HTML across limits."""
    from app.handlers.admin_movie_edit import format_movie_edit_preview_text

    data = {
        "title": "<Script> 'Dangerous & Long Title' </Script>" * 20,
        "description": "A very long description with special characters <>&\"' " * 100,
        "release_year": 2024,
        "category_name": "Drama & Thriller",
        "poster_file_id": "poster123",
        "poster_action": "keep",
        "links": [
            {"link_type": "WATCH", "label": f"Link & Label {i}", "url": f"https://example.com/watch?q={i}&x=1"}
            for i in range(10)
        ],
    }

    # Test across multiple small and standard limits
    for limit in (3900, 1000, 500, 200, 100, 50, 20, 10, 5):
        rendered = format_movie_edit_preview_text(data, max_length=limit)
        assert len(rendered) <= limit, f"Rendered length {len(rendered)} exceeds limit {limit}"
        # Verify no open trailing unescaped ampersand or broken tag
        assert not rendered.endswith("&amp") or rendered.endswith("&amp;")


@pytest.mark.asyncio
async def test_fsm_confirm_save_success(memory_fsm_context: FSMContext):
    """Confirming save invokes update_movie, clears state, and shows success."""
    from app.handlers.admin_movie_edit import confirm_and_save_movie_edits

    await memory_fsm_context.set_state(MovieEditStates.waiting_for_confirmation)
    await memory_fsm_context.set_data({"movie_id": 42, "title": "Verified Movie", "release_year": 2024})

    mock_session = AsyncMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    updated_movie = Movie(id=42, title="Verified Movie", release_year=2024, is_active=True)

    msg = AsyncMock(spec=Message)
    msg.text = "✅ Confirm Save"
    msg.from_user = TelegramUser(id=7412083181, is_bot=False, first_name="Owner")
    msg.answer = AsyncMock()

    with patch("app.handlers.admin_movie_edit.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie_edit.movie_admin_service.update_movie", return_value=(True, "Saved", updated_movie, {"title": {"old": "A", "new": "B"}})), \
         patch("app.handlers.admin_movie_edit.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await confirm_and_save_movie_edits(msg, memory_fsm_context)

        # State cleared
        assert await memory_fsm_context.get_state() is None
        assert await memory_fsm_context.get_data() == {}

        msg.answer.assert_called_once()
        assert "Movie Updated Successfully!" in msg.answer.call_args[0][0]


# ==============================================================================
# 6. CANCELLATION & AUDIT LOGGING
# ==============================================================================


@pytest.mark.asyncio
async def test_cancel_edit_via_command_and_callback(memory_fsm_context: FSMContext):
    """Cancelling via /cancel or button clears state and logs movie.edit_cancelled."""
    from app.handlers.admin_movie_edit import cancel_edit_movie

    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)

    # 1. Cancel via Reply Keyboard button
    await memory_fsm_context.set_state(MovieEditStates.editing_menu)
    await memory_fsm_context.set_data({"movie_id": 99, "orig_title": "Cancel Me"})

    msg_btn = AsyncMock(spec=Message)
    msg_btn.text = "❌ CANCEL"
    msg_btn.from_user = TelegramUser(id=7412083181, is_bot=False, first_name="Owner")
    msg_btn.answer = AsyncMock()

    with patch("app.handlers.admin_movie_edit.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie_edit.audit_service.log_audit_event") as mock_audit, \
         patch("app.handlers.admin_movie_edit.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await cancel_edit_movie(msg_btn, memory_fsm_context)

        assert await memory_fsm_context.get_state() is None
        assert await memory_fsm_context.get_data() == {}
        mock_audit.assert_called_once()
        assert mock_audit.call_args[1]["action"] == "movie.edit_cancelled"

    # 2. Cancel via /cancel command
    await memory_fsm_context.set_state(MovieEditStates.waiting_for_search_query)
    msg = AsyncMock(spec=Message)
    msg.text = "/cancel"
    msg.from_user = TelegramUser(id=7412083181, is_bot=False, first_name="Owner")
    msg.answer = AsyncMock()

    with patch("app.handlers.admin_movie_edit.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie_edit.audit_service.log_audit_event") as mock_audit2, \
         patch("app.handlers.admin_movie_edit.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await cancel_edit_movie(msg, memory_fsm_context)

        assert await memory_fsm_context.get_state() is None
        assert await memory_fsm_context.get_data() == {}
        mock_audit2.assert_called_once()
        assert mock_audit2.call_args[1]["action"] == "movie.edit_cancelled"


# ==============================================================================
# 7. REGRESSION TESTS — INDEPENDENT REVIEW FIXES
# ==============================================================================


def test_movie_edit_link_type_keyboard_uses_medit_cancel_callback():
    """BUG 1: Edit Movie link-type keyboard uses ReplyKeyboardMarkup with ❌ CANCEL and link type buttons."""
    from app.keyboards.admin_menu import get_movie_edit_link_type_keyboard

    kb = get_movie_edit_link_type_keyboard()
    assert isinstance(kb, ReplyKeyboardMarkup)
    texts = [btn.text for row in kb.keyboard for btn in row]
    assert "❌ CANCEL" in texts
    assert "👁️ Watch" in texts


@pytest.mark.asyncio
async def test_cancel_during_link_type_selection_triggers_edit_cancel_only(memory_fsm_context: FSMContext):
    """BUG 1: Cancelling during link-type selection clears Edit FSM, logs movie.edit_cancelled, and does not trigger Add Movie."""
    from app.handlers.admin_movie_edit import cancel_edit_movie

    await memory_fsm_context.set_state(MovieEditStates.adding_link_type)
    await memory_fsm_context.set_data({"movie_id": 10, "title": "Aavesham"})

    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)

    msg = AsyncMock(spec=Message)
    msg.text = "❌ CANCEL"
    msg.from_user = TelegramUser(id=7412083181, is_bot=False, first_name="Owner")
    msg.answer = AsyncMock()

    with patch("app.handlers.admin_movie_edit.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie_edit.audit_service.log_audit_event") as mock_audit, \
         patch("app.handlers.admin_movie_edit.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await cancel_edit_movie(msg, memory_fsm_context)

        # Edit FSM is cleared
        assert await memory_fsm_context.get_state() is None
        assert await memory_fsm_context.get_data() == {}

        # Exactly movie.edit_cancelled logged, NEVER movie.add_cancelled
        mock_audit.assert_called_once()
        assert mock_audit.call_args[1]["action"] == "movie.edit_cancelled"
        assert mock_audit.call_args[1]["action"] != "movie.add_cancelled"


def test_links_management_text_length_safe_with_10_maximum_links_and_entities():
    """BUG 2: format_manage_links_text guarantees <= 3900 chars and valid HTML with 10 max links."""
    from app.handlers.admin_movie_edit import format_manage_links_text

    max_links = [
        {
            "link_type": "DOWNLOAD",
            "label": f"Special <Label> & 'Quotes' #{i}" + "X" * 100,
            "url": f"https://example.com/download/very/long/path/with/query?movie_id={i}&token=" + "A" * 900,
        }
        for i in range(10)
    ]

    rendered = format_manage_links_text(max_links, max_length=3900)
    assert len(rendered) <= 3900
    assert "Manage Movie Links</b> (10/10)" in rendered
    assert "..." in rendered
    assert "<Label>" not in rendered
    assert "&lt;Label&gt;" in rendered

    for budget in (3900, 1500, 800, 400, 200, 100, 50, 20):
        res = format_manage_links_text(max_links, max_length=budget)
        assert len(res) <= budget, f"Result {len(res)} exceeded budget {budget}"


@pytest.mark.asyncio
async def test_save_failure_preserves_fsm_and_allows_successful_retry(memory_fsm_context: FSMContext):
    """BUG 3: On persistence failure, FSM data is NOT cleared; state is restored to waiting_for_confirmation and retry succeeds."""
    from app.handlers.admin_movie_edit import confirm_and_save_movie_edits

    await memory_fsm_context.set_state(MovieEditStates.waiting_for_confirmation)
    movie_data = {
        "movie_id": 88,
        "title": "Spadikam 4K Remastered",
        "release_year": 1995,
        "description": "A classic reborn.",
    }
    await memory_fsm_context.set_data(movie_data)

    mock_session = AsyncMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    updated_movie = Movie(id=88, title="Spadikam 4K Remastered", release_year=1995, is_active=True)

    msg = AsyncMock(spec=Message)
    msg.text = "✅ Confirm Save"
    msg.from_user = TelegramUser(id=7412083181, is_bot=False, first_name="Owner")
    msg.answer = AsyncMock()

    with patch("app.handlers.admin_movie_edit.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie_edit.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        # ATTEMPT 1: Persistence fails (e.g. database error)
        with patch("app.handlers.admin_movie_edit.movie_admin_service.update_movie", return_value=(False, "DB Deadlock", None, {})):
            await confirm_and_save_movie_edits(msg, memory_fsm_context)

            # Error message displayed with retry keyboard
            msg.answer.assert_called_once()
            assert "DB Deadlock" in msg.answer.call_args[0][0]

            # FSM state is restored to waiting_for_confirmation, NOT cleared!
            assert await memory_fsm_context.get_state() == MovieEditStates.waiting_for_confirmation.state
            current_data = await memory_fsm_context.get_data()
            assert current_data["movie_id"] == 88
            assert current_data["title"] == "Spadikam 4K Remastered"

        msg.answer.reset_mock()

        # ATTEMPT 2 (RETRY): Persistence succeeds
        with patch("app.handlers.admin_movie_edit.movie_admin_service.update_movie", return_value=(True, "Success", updated_movie, {"title": {"old": "A", "new": "B"}})):
            await confirm_and_save_movie_edits(msg, memory_fsm_context)

            # FSM state is cleared ONLY after success
            assert await memory_fsm_context.get_state() is None
            assert await memory_fsm_context.get_data() == {}
            msg.answer.assert_called_once()
            assert "Movie Updated Successfully!" in msg.answer.call_args[0][0]


@pytest.mark.asyncio
async def test_duplicate_save_callback_prevented_while_saving(memory_fsm_context: FSMContext):
    """BUG 3: Concurrent save while saving is in progress is rejected without updating movie."""
    from app.handlers.admin_movie_edit import confirm_and_save_movie_edits

    await memory_fsm_context.set_state(MovieEditStates.saving)
    await memory_fsm_context.set_data({"movie_id": 99, "title": "Saving Movie"})

    msg = AsyncMock(spec=Message)
    msg.text = "✅ Confirm Save"
    msg.answer = AsyncMock()

    with patch("app.handlers.admin_movie_edit.movie_admin_service.update_movie") as mock_update:
        await confirm_and_save_movie_edits(msg, memory_fsm_context)

        msg.answer.assert_called_once_with("⏳ Saving in progress, please wait...")
        mock_update.assert_not_called()


@pytest.mark.asyncio
async def test_process_edit_description_rejects_non_text_messages(memory_fsm_context: FSMContext):
    """BUG 4: Non-text messages (photos, stickers) or whitespace do not clear description; FSM data is preserved."""
    from app.handlers.admin_movie_edit import clear_edit_description, process_edit_description

    await memory_fsm_context.set_state(MovieEditStates.editing_description)
    initial_desc = "Original preserved description."
    await memory_fsm_context.set_data({"description": initial_desc})

    # 1. Photo message (message.text is None)
    msg_photo = AsyncMock(spec=Message)
    msg_photo.text = None
    msg_photo.photo = [PhotoSize(file_id="fid_123", file_unique_id="u123", width=50, height=50)]
    msg_photo.answer = AsyncMock()

    await process_edit_description(msg_photo, memory_fsm_context)
    assert "send a text description" in msg_photo.answer.call_args[0][0]
    data1 = await memory_fsm_context.get_data()
    assert data1["description"] == initial_desc

    # 2. Sticker message (message.text is None)
    msg_sticker = AsyncMock(spec=Message)
    msg_sticker.text = None
    msg_sticker.answer = AsyncMock()

    await process_edit_description(msg_sticker, memory_fsm_context)
    assert "send a text description" in msg_sticker.answer.call_args[0][0]
    data2 = await memory_fsm_context.get_data()
    assert data2["description"] == initial_desc

    # 3. Whitespace-only message
    msg_space = AsyncMock(spec=Message)
    msg_space.text = "     "
    msg_space.answer = AsyncMock()

    await process_edit_description(msg_space, memory_fsm_context)
    assert "cannot be only whitespace" in msg_space.answer.call_args[0][0]
    data3 = await memory_fsm_context.get_data()
    assert data3["description"] == initial_desc

    # 4. Valid text message updates description
    msg_valid = AsyncMock(spec=Message)
    msg_valid.text = "Brand new updated description."
    msg_valid.answer = AsyncMock()

    await process_edit_description(msg_valid, memory_fsm_context)
    data4 = await memory_fsm_context.get_data()
    assert data4["description"] == "Brand new updated description."

    # 5. Explicit clear button clears description to None
    msg_clear = AsyncMock(spec=Message)
    msg_clear.text = "🗑 Clear Description"
    msg_clear.answer = AsyncMock()

    await clear_edit_description(msg_clear, memory_fsm_context)
    data5 = await memory_fsm_context.get_data()
    assert data5["description"] is None
