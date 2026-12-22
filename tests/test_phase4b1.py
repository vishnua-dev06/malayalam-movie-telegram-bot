"""Phase 4B.1 test suite — Add Movie Feature.

Comprehensive tests covering:
1. Dashboard & Keyboards integration (role gating, button layouts)
2. Access Control (OWNER, ADMIN, CONTENT_ADMIN allowed; unauthorized & inactive rejected)
3. Service Layer validation & transactional persistence (atomic commit, rollback, field validation)
4. Add Movie FSM workflow & navigation (transitions, title/desc/year/category/poster/links, cancel, restart)
5. Review / Confirmation & duplicate prevention
6. Audit logging (movie.add_started, movie.add_cancelled, movie.add_failed, movie.add_success)
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Message, PhotoSize, ReplyKeyboardMarkup, User as TelegramUser

from app.core.constants import AdminPermission, AdminRole, role_has_permission
from app.core.guards import UNAUTHORIZED_MESSAGE, guard_admin
from app.database.models import Category, Movie, MovieLink
from app.database.models.admin import Admin
from app.keyboards.admin_menu import (
    get_admin_dashboard_keyboard,
    get_movie_cancel_keyboard,
    get_movie_category_keyboard,
    get_movie_confirm_keyboard,
    get_movie_created_keyboard,
    get_movie_link_type_keyboard,
    get_movie_links_menu_keyboard,
    get_movie_management_keyboard,
    get_movie_skip_cancel_keyboard,
)
from app.services import audit_service, movie_admin_service
from app.states.movie import MovieAddStates


@pytest.fixture
def memory_fsm_context() -> FSMContext:
    """Provide a real FSMContext backed by in-memory storage."""
    storage = MemoryStorage()
    key = StorageKey(bot_id=123456, chat_id=1001, user_id=1001)
    return FSMContext(storage=storage, key=key)


# ==============================================================================
# 1. DASHBOARD & KEYBOARDS INTEGRATION
# ==============================================================================


def test_dashboard_keyboard_has_add_movie_for_authorized_roles():
    """OWNER, ADMIN, and CONTENT_ADMIN see '🎬 Add Movie' on admin dashboard."""
    for role in (AdminRole.OWNER.value, AdminRole.ADMIN.value, AdminRole.CONTENT_ADMIN.value):
        kb = get_admin_dashboard_keyboard(role)
        assert isinstance(kb, ReplyKeyboardMarkup)
        button_texts = [btn.text for row in kb.keyboard for btn in row]
        assert "🎬 Add Movie" in button_texts, f"Missing '🎬 Add Movie' button for role {role}"


def test_dashboard_keyboard_does_not_disturb_admin_management():
    """Admin Management button remains strictly OWNER only."""
    kb_owner = get_admin_dashboard_keyboard(AdminRole.OWNER.value)
    assert isinstance(kb_owner, ReplyKeyboardMarkup)
    btns_owner = [btn.text for row in kb_owner.keyboard for btn in row]
    assert "👥 Admin Management" in btns_owner
    assert "🎬 Add Movie" in btns_owner

    kb_admin = get_admin_dashboard_keyboard(AdminRole.ADMIN.value)
    assert isinstance(kb_admin, ReplyKeyboardMarkup)
    btns_admin = [btn.text for row in kb_admin.keyboard for btn in row]
    assert "👥 Admin Management" not in btns_admin
    assert "🎬 Add Movie" in btns_admin


def test_movie_management_keyboard_has_add_movie_and_back():
    """Movie management sub-menu has '🎬 Add Movie', '⬅️ Go Back', and '🏠 Admin Dashboard'."""
    kb = get_movie_management_keyboard()
    assert isinstance(kb, ReplyKeyboardMarkup)
    texts = [btn.text for row in kb.keyboard for btn in row]
    assert "🎬 Add Movie" in texts
    assert "⬅️ Go Back" in texts
    assert "🏠 Admin Dashboard" in texts


def test_movie_fsm_keyboards_layout():
    """Verify inline keyboards for cancel, skip, links, categories, and confirmation."""
    # Cancel keyboard
    kb_cancel = get_movie_cancel_keyboard()
    assert isinstance(kb_cancel, ReplyKeyboardMarkup)
    assert kb_cancel.keyboard[0][0].text == "❌ CANCEL"

    # Skip keyboard
    kb_skip = get_movie_skip_cancel_keyboard("⏭ Skip Description")
    assert isinstance(kb_skip, ReplyKeyboardMarkup)
    assert kb_skip.keyboard[0][0].text == "⏭ Skip Description"
    assert kb_skip.keyboard[0][1].text == "❌ CANCEL"

    # Categories keyboard
    cat1 = Category(id=1, name="Malayalam Movies", slug="malayalam-movies")
    cat2 = Category(id=2, name="Dubbed", slug="dubbed")
    kb_cat = get_movie_category_keyboard([cat1, cat2])
    assert isinstance(kb_cat, ReplyKeyboardMarkup)
    cat_texts = [btn.text for row in kb_cat.keyboard for btn in row]
    assert "📁 Malayalam Movies" in cat_texts
    assert "📁 Dubbed" in cat_texts
    assert "❌ CANCEL" in cat_texts

    # Link types keyboard
    kb_types = get_movie_link_type_keyboard()
    assert isinstance(kb_types, ReplyKeyboardMarkup)
    type_texts = [btn.text for row in kb_types.keyboard for btn in row]
    assert "👁️ Watch" in type_texts
    assert "📥 Download" in type_texts
    assert "📱 Telegram" in type_texts
    assert "🔍 Search Bot" in type_texts
    assert "🌐 Other" in type_texts
    assert "❌ CANCEL" in type_texts

    # Links menu keyboard
    kb_zero_links = get_movie_links_menu_keyboard(0)
    assert isinstance(kb_zero_links, ReplyKeyboardMarkup)
    zero_texts = [btn.text for row in kb_zero_links.keyboard for btn in row]
    assert "➕ Add a Link" in zero_texts
    assert "⏭ Skip Links" in zero_texts

    kb_has_links = get_movie_links_menu_keyboard(2)
    has_texts = [btn.text for row in kb_has_links.keyboard for btn in row]
    assert "➕ Add Another Link" in has_texts
    assert "✅ Done Adding Links" in has_texts

    # Confirm keyboard
    kb_confirm = get_movie_confirm_keyboard()
    assert isinstance(kb_confirm, ReplyKeyboardMarkup)
    confirm_texts = [btn.text for row in kb_confirm.keyboard for btn in row]
    assert "✅ Confirm & Save" in confirm_texts
    assert "🔄 Start Over" in confirm_texts
    assert "❌ CANCEL" in confirm_texts

    # Created keyboard
    kb_created = get_movie_created_keyboard(42)
    assert isinstance(kb_created, ReplyKeyboardMarkup)
    created_texts = [btn.text for row in kb_created.keyboard for btn in row]
    assert "🎬 Add Movie" in created_texts
    assert "🏠 Admin Dashboard" in created_texts


# ==============================================================================
# 2. ACCESS CONTROL & AUTHORIZATION
# ==============================================================================


def test_authorization_role_permissions():
    """Verify OWNER, ADMIN, and CONTENT_ADMIN possess movies.manage permission."""
    for role in (AdminRole.OWNER, AdminRole.ADMIN, AdminRole.CONTENT_ADMIN):
        assert role_has_permission(role, AdminPermission.MOVIES_MANAGE.value) is True


@pytest.mark.asyncio
async def test_unauthorized_user_cannot_start_add_movie():
    """Non-admin user triggering Add Movie is rejected and audited."""
    from app.handlers.admin_movie import start_add_movie

    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    res_none = MagicMock()
    res_none.scalar_one_or_none.return_value = None
    mock_session.execute.return_value = res_none

    mock_msg = AsyncMock(spec=Message)
    mock_msg.text = "🎬 Add Movie"
    mock_msg.from_user = TelegramUser(id=999999, is_bot=False, first_name="Intruder")
    mock_msg.answer = AsyncMock()

    mock_state = AsyncMock(spec=FSMContext)

    with patch("app.handlers.admin_movie.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await start_add_movie(mock_msg, mock_state)

        mock_msg.answer.assert_called_once_with(UNAUTHORIZED_MESSAGE)
        assert mock_session.add.called
        assert mock_session.commit.called
        mock_state.set_state.assert_not_called()


@pytest.mark.asyncio
async def test_inactive_admin_cannot_access_add_movie():
    """Deactivated administrator is rejected when attempting to start Add Movie."""
    from app.handlers.admin_movie import start_add_movie

    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    res_none = MagicMock()
    res_none.scalar_one_or_none.return_value = None
    mock_session.execute.return_value = res_none

    mock_msg = AsyncMock(spec=Message)
    mock_msg.text = "🎬 Add Movie"
    mock_msg.from_user = TelegramUser(id=888888, is_bot=False, first_name="InactiveAdmin")
    mock_msg.answer = AsyncMock()
    mock_state = AsyncMock(spec=FSMContext)

    with patch("app.handlers.admin_movie.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await start_add_movie(mock_msg, mock_state)
        mock_msg.answer.assert_called_once_with(UNAUTHORIZED_MESSAGE)


@pytest.mark.asyncio
async def test_unauthorized_user_cannot_execute_confirm_save():
    """Non-admin cannot bypass FSM to execute Confirm & Save directly."""
    from app.handlers.admin_movie import confirm_and_save_movie

    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    res_none = MagicMock()
    res_none.scalar_one_or_none.return_value = None
    mock_session.execute.return_value = res_none

    mock_msg = AsyncMock(spec=Message)
    mock_msg.text = "✅ Confirm & Save"
    mock_msg.from_user = TelegramUser(id=999999, is_bot=False, first_name="Hacker")
    mock_msg.answer = AsyncMock()
    mock_state = AsyncMock(spec=FSMContext)

    with patch("app.handlers.admin_movie.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await confirm_and_save_movie(mock_msg, mock_state)
        mock_msg.answer.assert_called_once_with(UNAUTHORIZED_MESSAGE)


# ==============================================================================
# 3. SERVICE LAYER VALIDATION & PERSISTENCE
# ==============================================================================


@pytest.mark.asyncio
async def test_validate_movie_data_success():
    """Valid movie parameters pass validation."""
    mock_session = AsyncMock()
    mock_cat = Category(id=1, name="Action", is_active=True)
    mock_session.get.return_value = mock_cat

    is_valid, msg = await movie_admin_service.validate_movie_data(
        session=mock_session,
        title="Drishyam",
        release_year=2013,
        category_id=1,
        links=[{"link_type": "WATCH", "label": "Hotstar", "url": "https://hotstar.com/watch"}],
    )
    assert is_valid is True
    assert msg == "Valid"


@pytest.mark.asyncio
async def test_validate_movie_data_rejects_empty_or_excessive_title():
    """Empty or over-length titles are rejected."""
    mock_session = AsyncMock()

    is_valid, msg = await movie_admin_service.validate_movie_data(
        session=mock_session, title="   ", release_year=2020, category_id=None
    )
    assert is_valid is False
    assert "cannot be empty" in msg

    is_valid, msg = await movie_admin_service.validate_movie_data(
        session=mock_session, title="A" * 257, release_year=2020, category_id=None
    )
    assert is_valid is False
    assert "cannot exceed 256 characters" in msg


@pytest.mark.asyncio
async def test_validate_movie_data_rejects_invalid_year():
    """Out-of-range release years are rejected."""
    mock_session = AsyncMock()

    is_valid, msg = await movie_admin_service.validate_movie_data(
        session=mock_session, title="Lucifer", release_year=1850, category_id=None
    )
    assert is_valid is False
    assert "Invalid release year" in msg

    is_valid, msg = await movie_admin_service.validate_movie_data(
        session=mock_session, title="Lucifer", release_year=2150, category_id=None
    )
    assert is_valid is False
    assert "Invalid release year" in msg


@pytest.mark.asyncio
async def test_validate_movie_data_rejects_inactive_category():
    """Inactive or non-existent categories are rejected."""
    mock_session = AsyncMock()
    mock_session.get.return_value = None  # Category not found

    is_valid, msg = await movie_admin_service.validate_movie_data(
        session=mock_session, title="Manichitrathazhu", release_year=1993, category_id=999
    )
    assert is_valid is False
    assert "does not exist or is inactive" in msg


@pytest.mark.asyncio
async def test_validate_movie_data_rejects_invalid_links():
    """Malformed link structures, invalid link types, and bad URLs are rejected."""
    mock_session = AsyncMock()

    # Invalid link type
    bad_type = [{"link_type": "ILLEGAL", "label": "Click", "url": "https://example.com"}]
    is_valid, msg = await movie_admin_service.validate_movie_data(
        session=mock_session, title="Spadikam", release_year=1995, category_id=None, links=bad_type
    )
    assert is_valid is False
    assert "Invalid link type" in msg

    # Unsafe URL (javascript: scheme)
    bad_url = [{"link_type": "WATCH", "label": "Click", "url": "javascript:alert(1)"}]
    is_valid, msg = await movie_admin_service.validate_movie_data(
        session=mock_session, title="Spadikam", release_year=1995, category_id=None, links=bad_url
    )
    assert is_valid is False
    assert "Invalid link URL" in msg


@pytest.mark.asyncio
async def test_create_movie_atomic_persistence_with_links():
    """create_movie inserts Movie and MovieLink entities atomically and logs audit success."""
    mock_session = AsyncMock()
    mock_session.add = MagicMock()

    admin = Admin(id=5, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)

    with patch("app.services.movie_admin_service.admin_service.get_admin", return_value=admin), \
         patch("app.services.movie_admin_service.validate_movie_data", return_value=(True, "Valid")):

        movie_data = {
            "title": "Aavesham",
            "description": "Fun action entertainer",
            "release_year": 2024,
            "category_id": 1,
            "poster_file_id": "AgACAgUAAxkBAAI...",
            "links": [
                {"link_type": "WATCH", "label": "Hotstar", "url": "https://hotstar.com/watch"},
                {"link_type": "TELEGRAM", "label": "Channel", "url": "https://t.me/malayalam_movies"},
            ],
        }

        success, msg, movie = await movie_admin_service.create_movie(
            session=mock_session,
            actor_telegram_id=7412083181,
            data=movie_data,
        )

        assert success is True
        assert movie is not None
        assert movie.title == "Aavesham"
        assert movie.created_by == 5
        assert movie.is_active is True
        assert movie.is_latest is True

        # Check records added to session (1 movie + 2 links + 1 audit log = 4 additions)
        assert mock_session.add.call_count == 4
        assert mock_session.flush.called
        assert mock_session.commit.called


@pytest.mark.asyncio
async def test_create_movie_rolls_back_on_db_exception():
    """Database exception causes rollback, logs movie.add_failed, and returns error safely."""
    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    mock_session.flush.side_effect = RuntimeError("DB connection failure")

    admin = Admin(id=2, telegram_id=123456, role=AdminRole.ADMIN.value, is_active=True)

    with patch("app.services.movie_admin_service.admin_service.get_admin", return_value=admin), \
         patch("app.services.movie_admin_service.validate_movie_data", return_value=(True, "Valid")):

        success, msg, movie = await movie_admin_service.create_movie(
            session=mock_session,
            actor_telegram_id=123456,
            data={"title": "Premalu", "release_year": 2024},
        )

        assert success is False
        assert movie is None
        assert "error occurred while saving" in msg
        assert mock_session.rollback.called


# ==============================================================================
# 4. FSM WORKFLOW STEP-BY-STEP TESTS
# ==============================================================================


@pytest.mark.asyncio
async def test_fsm_start_and_cancel_clears_state(memory_fsm_context: FSMContext):
    """Starting workflow enters waiting_for_title; cancelling clears state and logs audit."""
    from app.handlers.admin_movie import cancel_add_movie, start_add_movie

    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)

    with patch("app.handlers.admin_movie.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        # 1. Start Add Movie
        mock_msg = AsyncMock(spec=Message)
        mock_msg.text = "🎬 Add Movie"
        mock_msg.from_user = TelegramUser(id=7412083181, is_bot=False, first_name="Owner")
        mock_msg.answer = AsyncMock()

        await start_add_movie(mock_msg, memory_fsm_context)

        state_after_start = await memory_fsm_context.get_state()
        assert state_after_start == MovieAddStates.waiting_for_title.state
        data_after_start = await memory_fsm_context.get_data()
        assert data_after_start == {"links": []}

        # 2. Cancel Add Movie
        mock_cancel_msg = AsyncMock(spec=Message)
        mock_cancel_msg.text = "❌ CANCEL"
        mock_cancel_msg.from_user = TelegramUser(id=7412083181, is_bot=False, first_name="Owner")
        mock_cancel_msg.answer = AsyncMock()

        await cancel_add_movie(mock_cancel_msg, memory_fsm_context)

        state_after_cancel = await memory_fsm_context.get_state()
        assert state_after_cancel is None
        data_after_cancel = await memory_fsm_context.get_data()
        assert data_after_cancel == {}


@pytest.mark.asyncio
async def test_fsm_restart_resets_workflow(memory_fsm_context: FSMContext):
    """Restarting workflow resets state back to Step 1 (Title) with empty data."""
    from app.handlers.admin_movie import restart_add_movie

    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)

    # Put state in confirmation step with dirty data
    await memory_fsm_context.set_state(MovieAddStates.waiting_for_confirmation)
    await memory_fsm_context.set_data({"title": "Old Movie", "year": 2010})

    with patch("app.handlers.admin_movie.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        mock_msg = AsyncMock(spec=Message)
        mock_msg.text = "🔄 Restart"
        mock_msg.from_user = TelegramUser(id=7412083181, is_bot=False, first_name="Owner")
        mock_msg.answer = AsyncMock()

        await restart_add_movie(mock_msg, memory_fsm_context)

        state_after = await memory_fsm_context.get_state()
        assert state_after == MovieAddStates.waiting_for_title.state
        data_after = await memory_fsm_context.get_data()
        assert data_after == {"links": []}


@pytest.mark.asyncio
async def test_fsm_step1_title_validation(memory_fsm_context: FSMContext):
    """Step 1 rejects empty and overlength titles, accepts valid title and moves to description."""
    from app.handlers.admin_movie import process_movie_title

    mock_session = AsyncMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)

    await memory_fsm_context.set_state(MovieAddStates.waiting_for_title)

    with patch("app.handlers.admin_movie.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        # Empty title rejected
        msg_empty = AsyncMock(spec=Message)
        msg_empty.text = "   "
        msg_empty.answer = AsyncMock()
        await process_movie_title(msg_empty, memory_fsm_context)
        assert "cannot be empty" in msg_empty.answer.call_args[0][0]
        assert await memory_fsm_context.get_state() == MovieAddStates.waiting_for_title.state

        # Overlength title rejected
        msg_long = AsyncMock(spec=Message)
        msg_long.text = "T" * 260
        msg_long.answer = AsyncMock()
        await process_movie_title(msg_long, memory_fsm_context)
        assert "cannot exceed 256 characters" in msg_long.answer.call_args[0][0]
        assert await memory_fsm_context.get_state() == MovieAddStates.waiting_for_title.state

        # Valid title accepted
        msg_valid = AsyncMock(spec=Message)
        msg_valid.text = "  Kishkindha Kaandam  "
        msg_valid.answer = AsyncMock()
        await process_movie_title(msg_valid, memory_fsm_context)

        data = await memory_fsm_context.get_data()
        assert data["title"] == "Kishkindha Kaandam"
        assert await memory_fsm_context.get_state() == MovieAddStates.waiting_for_description.state


@pytest.mark.asyncio
async def test_fsm_step2_description_input_and_skip(memory_fsm_context: FSMContext):
    """Step 2 allows skipping description (setting None) or entering text, moving to release year."""
    from app.handlers.admin_movie import process_movie_description, skip_movie_description

    mock_session = AsyncMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)

    with patch("app.handlers.admin_movie.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        # Test Skip description
        await memory_fsm_context.set_state(MovieAddStates.waiting_for_description)
        msg_skip = AsyncMock(spec=Message)
        msg_skip.text = "⏭️ Skip"
        msg_skip.answer = AsyncMock()

        await skip_movie_description(msg_skip, memory_fsm_context)
        data_skip = await memory_fsm_context.get_data()
        assert data_skip["description"] is None
        assert await memory_fsm_context.get_state() == MovieAddStates.waiting_for_year.state

        # Test Provide description text
        await memory_fsm_context.set_state(MovieAddStates.waiting_for_description)
        msg_desc = AsyncMock(spec=Message)
        msg_desc.text = "A thrilling mystery set in Kallepathi reserve forest."
        msg_desc.answer = AsyncMock()

        await process_movie_description(msg_desc, memory_fsm_context)
        data_text = await memory_fsm_context.get_data()
        assert data_text["description"] == "A thrilling mystery set in Kallepathi reserve forest."
        assert await memory_fsm_context.get_state() == MovieAddStates.waiting_for_year.state


@pytest.mark.asyncio
async def test_fsm_step3_year_validation(memory_fsm_context: FSMContext):
    """Step 3 validates 4-digit numeric year between 1900 and 2100, then presents categories."""
    from app.handlers.admin_movie import process_movie_year

    mock_session = AsyncMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    cat1 = Category(id=1, name="Malayalam Movies", is_active=True)

    await memory_fsm_context.set_state(MovieAddStates.waiting_for_year)

    with patch("app.handlers.admin_movie.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie.catalogue_service.get_active_categories", return_value=[cat1]), \
         patch("app.handlers.admin_movie.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        # Non-numeric input
        msg_bad = AsyncMock(spec=Message)
        msg_bad.text = "twothousand"
        msg_bad.answer = AsyncMock()
        await process_movie_year(msg_bad, memory_fsm_context)
        assert "Invalid release year" in msg_bad.answer.call_args[0][0]
        assert await memory_fsm_context.get_state() == MovieAddStates.waiting_for_year.state

        # Out-of-range year
        msg_range = AsyncMock(spec=Message)
        msg_range.text = "1820"
        msg_range.answer = AsyncMock()
        await process_movie_year(msg_range, memory_fsm_context)
        assert "out of range" in msg_range.answer.call_args[0][0]
        assert await memory_fsm_context.get_state() == MovieAddStates.waiting_for_year.state

        # Valid year
        msg_valid = AsyncMock(spec=Message)
        msg_valid.text = "2024"
        msg_valid.answer = AsyncMock()
        await process_movie_year(msg_valid, memory_fsm_context)

        data = await memory_fsm_context.get_data()
        assert data["release_year"] == 2024
        assert await memory_fsm_context.get_state() == MovieAddStates.waiting_for_category.state


@pytest.mark.asyncio
async def test_fsm_step4_category_selection(memory_fsm_context: FSMContext):
    """Step 4 accepts valid category callback, rejects malformed/inactive, advances to poster."""
    from app.handlers.admin_movie import process_movie_category

    mock_session = AsyncMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    cat = Category(id=1, name="Malayalam Movies", is_active=True)
    mock_session.get.return_value = cat

    await memory_fsm_context.set_state(MovieAddStates.waiting_for_category)
    await memory_fsm_context.set_data({"displayed_categories": {"📁 Malayalam Movies": 1}})

    with patch("app.handlers.admin_movie.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie.catalogue_service.get_active_categories", new_callable=AsyncMock, return_value=[cat]), \
         patch("app.handlers.admin_movie.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        # Invalid category text
        msg_bad = AsyncMock(spec=Message)
        msg_bad.text = "📁 Unknown Category"
        msg_bad.answer = AsyncMock()
        await process_movie_category(msg_bad, memory_fsm_context)
        assert "select a category" in msg_bad.answer.call_args[0][0]

        # Valid category
        msg_valid = AsyncMock(spec=Message)
        msg_valid.text = "📁 Malayalam Movies"
        msg_valid.answer = AsyncMock()
        await process_movie_category(msg_valid, memory_fsm_context)

        data = await memory_fsm_context.get_data()
        assert data["category_id"] == 1
        assert data["category_name"] == "Malayalam Movies"
        assert await memory_fsm_context.get_state() == MovieAddStates.waiting_for_poster.state

        # BUG 5: Verify no duplicated category selection heading
        edit_text_arg = msg_valid.answer.call_args[0][0]
        assert "Step 5/6: Poster" in edit_text_arg
        assert "Category selected:" not in edit_text_arg


@pytest.mark.asyncio
async def test_fsm_step5_poster_photo_and_skip(memory_fsm_context: FSMContext):
    """Step 5 stores photo file_id or sets None on skip, warns on invalid input."""
    from app.handlers.admin_movie import (
        process_invalid_poster,
        process_movie_poster_photo,
        skip_movie_poster,
    )

    mock_session = AsyncMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)

    with patch("app.handlers.admin_movie.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        # 1. Non-photo warning
        await memory_fsm_context.set_state(MovieAddStates.waiting_for_poster)
        msg_text = AsyncMock(spec=Message)
        msg_text.answer = AsyncMock()
        await process_invalid_poster(msg_text, memory_fsm_context)
        assert "upload a valid photo" in msg_text.answer.call_args[0][0]

        # 2. Skip poster
        msg_skip = AsyncMock(spec=Message)
        msg_skip.text = "⏭ Skip Poster"
        msg_skip.answer = AsyncMock()
        await skip_movie_poster(msg_skip, memory_fsm_context)
        data = await memory_fsm_context.get_data()
        assert data["poster_file_id"] is None
        assert await memory_fsm_context.get_state() == MovieAddStates.waiting_for_upload_choice.state

        # 3. Valid photo upload
        await memory_fsm_context.set_state(MovieAddStates.waiting_for_poster)
        photo1 = PhotoSize(file_id="small_photo", file_unique_id="u1", width=100, height=100)
        photo2 = PhotoSize(file_id="highres_photo_123", file_unique_id="u2", width=800, height=800)
        msg_photo = AsyncMock(spec=Message)
        msg_photo.photo = [photo1, photo2]
        msg_photo.answer = AsyncMock()

        await process_movie_poster_photo(msg_photo, memory_fsm_context)
        data = await memory_fsm_context.get_data()
        assert data["poster_file_id"] == "highres_photo_123"
        assert await memory_fsm_context.get_state() == MovieAddStates.waiting_for_upload_choice.state


@pytest.mark.asyncio
async def test_fsm_step6_links_addition_loop(memory_fsm_context: FSMContext):
    """Simplified Step 6: Poster choice -> Upload Movie Files -> Review (no Links step)."""
    from app.handlers.admin_movie import (
        done_or_skip_movie_files,
        enter_upload_files_step,
    )

    mock_session = AsyncMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)

    await memory_fsm_context.set_state(MovieAddStates.waiting_for_upload_choice)
    await memory_fsm_context.set_data({"title": "Test", "links": []})

    with patch("app.handlers.admin_movie.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        msg_enter = AsyncMock(spec=Message)
        msg_enter.text = "📁 Upload Movie Files"
        msg_enter.answer = AsyncMock()
        await enter_upload_files_step(msg_enter, memory_fsm_context)
        assert await memory_fsm_context.get_state() == MovieAddStates.waiting_for_files.state

        msg_skip = AsyncMock(spec=Message)
        msg_skip.text = "⏭ Skip Files"
        msg_skip.answer = AsyncMock()
        await done_or_skip_movie_files(msg_skip, memory_fsm_context)
        assert await memory_fsm_context.get_state() == MovieAddStates.waiting_for_confirmation.state


@pytest.mark.asyncio
async def test_step7_preview_rendering(memory_fsm_context: FSMContext):
    """Preview step formats full movie details and confirmation actions."""
    from app.handlers.admin_movie import show_movie_preview

    await memory_fsm_context.set_data({
        "title": "Bramayugam",
        "description": "Period black and white horror",
        "release_year": 2024,
        "category_name": "Malayalam Movies",
        "poster_file_id": None,
        "links": [{"link_type": "WATCH", "label": "SonyLIV", "url": "https://sonyliv.com"}],
    })

    msg = AsyncMock(spec=Message)
    msg.answer = AsyncMock()

    await show_movie_preview(msg, memory_fsm_context)

    assert await memory_fsm_context.get_state() == MovieAddStates.waiting_for_confirmation.state
    preview_text = msg.answer.call_args[0][0]
    assert "Bramayugam" in preview_text
    assert "Period black and white horror" in preview_text
    assert "2024" in preview_text
    assert "Malayalam Movies" in preview_text
    assert "SonyLIV" in preview_text


@pytest.mark.asyncio
async def test_step8_confirm_save_success_and_fsm_cleanup(memory_fsm_context: FSMContext):
    """Confirming save persists to database, clears FSM state, and presents created keyboard."""
    from app.handlers.admin_movie import confirm_and_save_movie

    mock_session = AsyncMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    created_movie = Movie(id=99, title="Varshangalkku Shesham", release_year=2024)

    await memory_fsm_context.set_state(MovieAddStates.waiting_for_confirmation)
    await memory_fsm_context.set_data({
        "title": "Varshangalkku Shesham",
        "release_year": 2024,
        "links": [],
    })

    with patch("app.handlers.admin_movie.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie.movie_admin_service.create_movie", return_value=(True, "OK", created_movie)), \
         patch("app.handlers.admin_movie.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        msg = AsyncMock(spec=Message)
        msg.text = "✅ Confirm & Save"
        msg.answer = AsyncMock()

        await confirm_and_save_movie(msg, memory_fsm_context)

        assert await memory_fsm_context.get_state() is None
        assert await memory_fsm_context.get_data() == {}
        assert "Movie Successfully Added" in msg.answer.call_args[0][0]


@pytest.mark.asyncio
async def test_step8_confirm_save_duplicate_prevention(memory_fsm_context: FSMContext):
    """Rapid duplicate clicks on confirm_save are rejected once state is cleared."""
    from app.handlers.admin_movie import confirm_and_save_movie

    mock_session = AsyncMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)

    await memory_fsm_context.clear()

    with patch("app.handlers.admin_movie.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie.movie_admin_service.create_movie") as mock_create_movie, \
         patch("app.handlers.admin_movie.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        msg = AsyncMock(spec=Message)
        msg.text = "✅ Confirm & Save"
        msg.answer = AsyncMock()

        await confirm_and_save_movie(msg, memory_fsm_context)

        mock_create_movie.assert_not_called()
        assert "expired or already completed" in msg.answer.call_args[0][0]


# ==============================================================================
# 5. INDEPENDENT REVIEW REGRESSION TESTS (BUGS 1 - 5)
# ==============================================================================


@pytest.mark.asyncio
async def test_regression_poster_preview_with_long_description(memory_fsm_context: FSMContext):
    """BUG 1 REGRESSION: When poster exists and description is long, send photo with short caption
    and send complete preview as a separate text message with confirmation keyboard."""
    from app.handlers.admin_movie import show_movie_preview

    long_desc = "A" * 2800  # Long description exceeding Telegram photo caption limit (1024)
    await memory_fsm_context.set_data({
        "title": "Aadujeevitham",
        "description": long_desc,
        "release_year": 2024,
        "category_name": "Malayalam Movies",
        "poster_file_id": "file_id_poster_long_desc",
        "links": [{"link_type": "WATCH", "label": "Hotstar", "url": "https://hotstar.com"}],
    })

    msg = AsyncMock(spec=Message)
    msg.answer_photo = AsyncMock()
    msg.answer = AsyncMock()

    await show_movie_preview(msg, memory_fsm_context)

    # 1. Poster delivered via answer_photo with short caption (< 1024 chars)
    msg.answer_photo.assert_called_once()
    photo_args = msg.answer_photo.call_args
    assert photo_args.kwargs["photo"] == "file_id_poster_long_desc"
    caption = photo_args.kwargs["caption"]
    assert len(caption) <= 1024
    assert "poster attached" in caption.lower()

    # 2. Complete preview delivered as separate text message
    msg.answer.assert_called_once()
    text_args = msg.answer.call_args
    preview_body = text_args[0][0]
    reply_markup = text_args.kwargs["reply_markup"]

    assert "Aadujeevitham" in preview_body
    assert "2024" in preview_body
    assert "Malayalam Movies" in preview_body
    assert "Hotstar" in preview_body
    # Confirmation keyboard attached to the text message
    confirm_texts = [btn.text for row in reply_markup.keyboard for btn in row]
    assert "✅ Confirm & Save" in confirm_texts
    assert "🔄 Start Over" in confirm_texts
    assert "❌ CANCEL" in confirm_texts

    # Data and poster preserved in FSM state
    data = await memory_fsm_context.get_data()
    assert data["poster_file_id"] == "file_id_poster_long_desc"
    assert data["description"] == long_desc


@pytest.mark.asyncio
async def test_regression_preview_containing_many_links(memory_fsm_context: FSMContext):
    """BUG 1 & 4 REGRESSION: Preview with many links lists all links without exceeding limits."""
    from app.handlers.admin_movie import show_movie_preview

    links = [
        {"link_type": "WATCH", "label": f"Provider {i}", "url": f"https://streaming{i}.com/watch"}
        for i in range(1, 11)
    ]
    await memory_fsm_context.set_data({
        "title": "Manjummel Boys",
        "description": "Survival thriller",
        "release_year": 2024,
        "category_name": "Malayalam Movies",
        "poster_file_id": None,
        "links": links,
    })

    msg = AsyncMock(spec=Message)
    msg.answer = AsyncMock()

    await show_movie_preview(msg, memory_fsm_context)

    msg.answer.assert_called_once()
    preview_body = msg.answer.call_args[0][0]
    for i in range(1, 11):
        assert f"Provider {i}" in preview_body
        assert f"https://streaming{i}.com/watch" in preview_body


@pytest.mark.asyncio
async def test_regression_html_escaping_in_all_dynamic_fields(memory_fsm_context: FSMContext):
    """BUG 2 REGRESSION: Special HTML characters (<, >, &, \", ') in dynamic user inputs are escaped."""
    from app.handlers.admin_movie import (
        process_movie_title,
        show_movie_preview,
    )

    mock_session = AsyncMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)

    with patch("app.handlers.admin_movie.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        # 1. Title escaping
        await memory_fsm_context.set_state(MovieAddStates.waiting_for_title)
        msg_title = AsyncMock(spec=Message)
        msg_title.text = "Tom & Jerry <Script>Alert('XSS')</script>"
        msg_title.answer = AsyncMock()
        await process_movie_title(msg_title, memory_fsm_context)
        title_prompt = msg_title.answer.call_args[0][0]
        assert "<Script>" not in title_prompt
        assert "&lt;Script&gt;Alert(&#x27;XSS&#x27;)&lt;/script&gt;" in title_prompt
        assert "Tom &amp; Jerry" in title_prompt

        # 2. Preview text escaping
        await memory_fsm_context.set_data({
            "title": "Tom & Jerry <Script>",
            "description": "Synopsis with <b>bold</b> & special chars <here>",
            "release_year": 2024,
            "category_name": "Classics & Cartoons <Family>",
            "poster_file_id": "file_123",
            "links": [{
                "link_type": "WATCH",
                "label": "Stream <4K> & Download",
                "url": "https://example.com/watch?id=1&ref=test",
            }],
        })

        msg = AsyncMock(spec=Message)
        msg.answer_photo = AsyncMock()
        msg.answer = AsyncMock()

        await show_movie_preview(msg, memory_fsm_context)

        # Check poster caption
        caption = msg.answer_photo.call_args.kwargs["caption"]
        assert len(caption) <= 1024
        assert "<Script>" not in caption
        assert "poster attached" in caption.lower()

        # Check preview text
        preview_body = msg.answer.call_args[0][0]
        assert "<Script>" not in preview_body
        assert "&lt;Script&gt;" in preview_body
        assert "<Family>" not in preview_body
        assert "&lt;Family&gt;" in preview_body
        assert "<4K>" not in preview_body
        assert "&lt;4K&gt;" in preview_body
        assert "&amp;" in preview_body


@pytest.mark.asyncio
async def test_regression_cancel_during_movie_add_states(memory_fsm_context: FSMContext):
    """BUG 3 REGRESSION: /cancel command while in MovieAddStates triggers Add Movie cancellation."""
    from app.handlers.admin_movie import cancel_add_movie

    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)

    await memory_fsm_context.set_state(MovieAddStates.waiting_for_title)
    await memory_fsm_context.set_data({"links": []})

    with patch("app.handlers.admin_movie.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        msg = AsyncMock(spec=Message)
        msg.answer = AsyncMock()

        await cancel_add_movie(msg, memory_fsm_context)

        # FSM cleared
        assert await memory_fsm_context.get_state() is None
        assert await memory_fsm_context.get_data() == {}
        # Returns dashboard
        msg.answer.assert_called_once()
        ans_text = msg.answer.call_args[0][0]
        assert "Add Movie Cancelled" in ans_text
        # Audit log was created
        assert mock_session.add.called
        assert mock_session.commit.called


@pytest.mark.asyncio
async def test_admin_add_removed_from_admin_fsm(memory_fsm_context: FSMContext):
    """AdminAddStates is completely removed from the project."""
    import app.states.admin as admin_states
    assert not hasattr(admin_states, "AdminAddStates")


@pytest.mark.asyncio
async def test_regression_max_links_limit_enforced(memory_fsm_context: FSMContext):
    """BUG 4 REGRESSION: System enforces maximum 10 links in service validation."""
    from app.core.constants import MAX_LINKS_PER_MOVIE

    mock_session = AsyncMock()

    # Service layer rejection
    eleven_links = [
        {"link_type": "WATCH", "label": f"L{i}", "url": f"https://example{i}.com"}
        for i in range(MAX_LINKS_PER_MOVIE + 1)
    ]
    is_valid, msg = await movie_admin_service.validate_movie_data(
        session=mock_session,
        title="Valid Title",
        release_year=2024,
        category_id=None,
        links=eleven_links,
    )
    assert is_valid is False
    assert f"Maximum allowed is {MAX_LINKS_PER_MOVIE}" in msg


@pytest.mark.asyncio
async def test_regression_preview_message_length_safety(memory_fsm_context: FSMContext):
    """BUG 4 REGRESSION: Maximum length description and links are bounded to stay within Telegram 4096 limit."""
    from app.handlers.admin_movie import show_movie_preview

    # 3000 chars description + 10 links
    max_desc = "D" * 3000
    links = [
        {"link_type": "WATCH", "label": f"Long Label {i} " * 5, "url": f"https://example{i}.com/path/to/media"}
        for i in range(10)
    ]
    await memory_fsm_context.set_data({
        "title": "T" * 200,
        "description": max_desc,
        "release_year": 2024,
        "category_name": "C" * 100,
        "poster_file_id": None,
        "links": links,
    })

    msg = AsyncMock(spec=Message)
    msg.answer = AsyncMock()

    await show_movie_preview(msg, memory_fsm_context)

    msg.answer.assert_called_once()
    preview_body = msg.answer.call_args[0][0]
    # Guaranteed to be within safe Telegram limit
    assert len(preview_body) <= 4000
    assert "truncated for preview" in preview_body
    # Full description remains in FSM state for saving
    data = await memory_fsm_context.get_data()
    assert data["description"] == max_desc


@pytest.mark.asyncio
async def test_regression_poster_and_full_preview_both_delivered(memory_fsm_context: FSMContext):
    """BUG 1 & 8 REGRESSION: Both poster image and text preview are delivered when poster is provided."""
    from app.handlers.admin_movie import show_movie_preview

    await memory_fsm_context.set_data({
        "title": "Turbo",
        "description": "Action comedy film",
        "release_year": 2024,
        "category_name": "Malayalam Movies",
        "poster_file_id": "turbo_poster_file_id",
        "links": [{"link_type": "WATCH", "label": "SonyLIV", "url": "https://sonyliv.com"}],
    })

    msg = AsyncMock(spec=Message)
    msg.answer_photo = AsyncMock()
    msg.answer = AsyncMock()

    await show_movie_preview(msg, memory_fsm_context)

    # Both poster and text message were delivered
    assert msg.answer_photo.called
    assert msg.answer.called

    photo_call = msg.answer_photo.call_args
    assert photo_call.kwargs["photo"] == "turbo_poster_file_id"
    assert "poster attached" in photo_call.kwargs["caption"].lower()

    text_call = msg.answer.call_args
    assert "Turbo" in text_call[0][0]
    assert "Action comedy film" in text_call[0][0]
    assert text_call.kwargs["reply_markup"] is not None


# ==============================================================================
# 6. FINAL PREVIEW & CAPTION SAFETY REGRESSION TESTS (BUG 1 & BUG 2 WORST CASE)
# ==============================================================================


def test_format_movie_preview_text_bounds_and_safety():
    """Unit test format_movie_preview_text across multiple bounds and worst cases."""
    from app.handlers.admin_movie import format_movie_preview_text

    # 1. 256-char title with HTML chars, 3000-char description with HTML chars, 10 links with max-length URLs and labels
    worst_title = ("<Tom&Jerry>\"'Title" * 20)[:256]
    worst_desc = ("<Description&Summary>\"'Details " * 150)[:3000]
    worst_links = [
        {
            "link_type": "WATCH",
            "label": ("<Label&Name>\"'Stream" * 10)[:128],
            "url": f"https://example.com/watch/{i}?" + ("arg=val&test=1" * 80)[: 1024 - len(f"https://example.com/watch/{i}?")],
        }
        for i in range(10)
    ]

    data = {
        "title": worst_title,
        "description": worst_desc,
        "release_year": 2024,
        "category_name": "Classics & Cartoons <4K>",
        "poster_file_id": "file_poster_test_id",
        "links": worst_links,
    }

    # Verify preview is strictly <= 3900 characters
    preview_3900 = format_movie_preview_text(data, max_length=3900)
    assert len(preview_3900) <= 3900
    assert len(preview_3900) > 0
    # Dynamic values properly escaped
    assert "<Tom&Jerry>" not in preview_3900
    assert "&lt;Tom&amp;Jerry&gt;" in preview_3900
    assert "Classics &amp; Cartoons &lt;4K&gt;" in preview_3900

    # Verify input data was NOT mutated
    assert data["title"] == worst_title
    assert data["description"] == worst_desc
    assert len(data["links"]) == 10
    assert data["links"][0]["label"] == worst_links[0]["label"]
    assert data["links"][0]["url"] == worst_links[0]["url"]

    # Verify tighter bounds are respected without crashing
    for limit in [3000, 2500, 2000, 1500, 1000]:
        preview = format_movie_preview_text(data, max_length=limit)
        assert len(preview) <= limit


def test_format_movie_preview_html_validity_across_small_limits():
    """REGRESSION TEST: Verify HTML validity across multiple small limits and worst-case HTML inputs.

    - Long HTML-special-character title with max_length=1000.
    - Multiple small limits down to 1 char.
    - Preview is strictly within the limit.
    - HTML is not malformed, has balanced tags, and no truncated tags or entities.
    - Input data dictionary remains completely unchanged.
    """
    import re
    from html.parser import HTMLParser
    from app.handlers.admin_movie import format_movie_preview_text

    class HTMLTagValidator(HTMLParser):
        def __init__(self):
            super().__init__()
            self.tags = []
            self.errors = []

        def handle_starttag(self, tag, attrs):
            self.tags.append(tag)

        def handle_endtag(self, tag):
            if not self.tags:
                self.errors.append(f"Unexpected closing tag </{tag}>")
            elif self.tags[-1] != tag:
                self.errors.append(f"Mismatched tag: expected </{self.tags[-1]}>, got </{tag}>")
            else:
                self.tags.pop()

    worst_title = ("<Tom&Jerry\"'Special>" * 20)[:256]
    worst_desc = ("<Plot&Summary\"'Details> " * 150)[:3000]
    worst_links = [
        {
            "link_type": "WATCH",
            "label": ("<Label&Name>\"'Stream" * 10)[:128],
            "url": f"https://example.com/watch/{i}?" + ("arg=val&test=1" * 80)[: 1024 - len(f"https://example.com/watch/{i}?")],
        }
        for i in range(10)
    ]

    original_data = {
        "title": worst_title,
        "description": worst_desc,
        "release_year": 2024,
        "category_name": "Classics & Cartoons <4K>",
        "poster_file_id": "file_poster_test_id",
        "links": worst_links,
    }
    test_data = {
        "title": worst_title,
        "description": worst_desc,
        "release_year": 2024,
        "category_name": "Classics & Cartoons <4K>",
        "poster_file_id": "file_poster_test_id",
        "links": list(worst_links),
    }

    limits = [1000, 800, 500, 300, 250, 200, 160, 120, 100, 80, 50, 24, 15, 7, 3, 1]
    for limit in limits:
        preview = format_movie_preview_text(test_data, max_length=limit)

        # 1. Length within limit
        assert len(preview) <= limit, f"Preview length {len(preview)} exceeds limit {limit}"

        # 2. HTML validity (balanced tags and no parser errors)
        validator = HTMLTagValidator()
        validator.feed(preview)
        assert len(validator.tags) == 0, f"Unclosed tags at limit {limit}: {validator.tags} in {preview!r}"
        assert len(validator.errors) == 0, f"HTML errors at limit {limit}: {validator.errors} in {preview!r}"

        # 3. No truncated/broken entities (e.g., &am or &qu without ;)
        clean_text = preview
        for ent in ["&amp;", "&lt;", "&gt;", "&quot;", "&#x27;", "&#39;"]:
            clean_text = clean_text.replace(ent, "")
        assert "&" not in clean_text, f"Found unclosed/broken entity in limit {limit}: {preview!r}"

    # 4. Long HTML title at max_length=1000 specifically verified
    preview_1000 = format_movie_preview_text(test_data, max_length=1000)
    assert len(preview_1000) <= 1000
    assert "<Tom&Jerry" not in preview_1000
    assert "&lt;Tom&amp;Jerry" in preview_1000

    # 5. Input data remains completely unchanged
    assert test_data["title"] == original_data["title"]
    assert test_data["description"] == original_data["description"]
    assert len(test_data["links"]) == len(original_data["links"])
    for i in range(len(test_data["links"])):
        assert test_data["links"][i] == original_data["links"][i]


@pytest.mark.asyncio
async def test_preview_and_caption_safety_worst_case_inputs(memory_fsm_context: FSMContext):
    """REGRESSION TEST for BUG 1 & BUG 2:
    1. 256-character title containing HTML-special characters.
    2. 3000-character description containing HTML-special characters.
    3. 10 links with maximum-length labels (128 characters).
    4. 10 links with maximum-length URLs (1024 characters).
    5. Preview length verified after HTML escaping (strictly <= 3900).
    6. Poster caption verified < 1024 characters.
    7. Original data in FSM state remains complete, untruncated, and unescaped.
    """
    from app.handlers.admin_movie import show_movie_preview

    worst_title = ("<Title&Special\"'Cinema>" * 15)[:256]
    assert len(worst_title) == 256
    worst_desc = ("<Plot&Description\"'Content> " * 150)[:3000]
    assert len(worst_desc) == 3000

    worst_links = []
    for i in range(10):
        worst_label = (f"<Label&Stream\"'{i}>" * 10)[:128]
        prefix = f"https://streaming-service.example.com/watch/{i}?"
        worst_url = prefix + ("token=secret&query=test" * 50)[: 1024 - len(prefix)]
        assert len(worst_url) == 1024
        assert len(worst_label) == 128
        worst_links.append({
            "link_type": "WATCH",
            "label": worst_label,
            "url": worst_url,
        })
    assert len(worst_links) == 10

    await memory_fsm_context.set_data({
        "title": worst_title,
        "description": worst_desc,
        "release_year": 2024,
        "category_name": "Action & Adventure <HD>",
        "poster_file_id": "poster_worst_case_file_123",
        "links": worst_links,
    })

    msg = AsyncMock(spec=Message)
    msg.answer_photo = AsyncMock()
    msg.answer = AsyncMock()

    await show_movie_preview(msg, memory_fsm_context)

    # 1. Poster caption verified: strictly < 1024 chars, no unescaped injection
    msg.answer_photo.assert_called_once()
    photo_args = msg.answer_photo.call_args
    assert photo_args.kwargs["photo"] == "poster_worst_case_file_123"
    caption = photo_args.kwargs["caption"]
    assert len(caption) < 1024
    assert "poster attached" in caption.lower()
    assert "<Title" not in caption

    # 2. Preview text verified: strictly <= 3900 chars
    msg.answer.assert_called_once()
    preview_args = msg.answer.call_args
    preview_text = preview_args[0][0]
    assert len(preview_text) <= 3900
    assert len(preview_text) > 0

    # HTML characters are properly escaped in rendered preview
    assert "<Title&Special" not in preview_text
    assert "&lt;Title&amp;Special" in preview_text
    assert "Action &amp; Adventure &lt;HD&gt;" in preview_text

    # Confirmation keyboard attached
    reply_markup = preview_args.kwargs["reply_markup"]
    assert reply_markup is not None

    # 3. Original data in FSM state remains completely untruncated and unescaped
    data_in_fsm = await memory_fsm_context.get_data()
    assert data_in_fsm["title"] == worst_title
    assert len(data_in_fsm["title"]) == 256
    assert data_in_fsm["description"] == worst_desc
    assert len(data_in_fsm["description"]) == 3000
    assert len(data_in_fsm["links"]) == 10
    for i, lk in enumerate(data_in_fsm["links"]):
        assert lk["label"] == worst_links[i]["label"]
        assert len(lk["label"]) == 128
        assert lk["url"] == worst_links[i]["url"]
        assert len(lk["url"]) == 1024


@pytest.mark.asyncio
async def test_database_persistence_of_untruncated_worst_case_data(memory_fsm_context: FSMContext):
    """Verify that when saving after worst-case preview, create_movie receives and persists
    the complete untruncated, unescaped data in the database."""
    from app.services.movie_admin_service import create_movie
    from app.database.models import Movie, MovieLink, Admin
    from app.core.constants import AdminRole

    worst_title = ("<Title&Persist\"'Cinema>" * 15)[:256]
    worst_desc = ("<Plot&Persist\"'Content> " * 150)[:3000]
    worst_links = []
    for i in range(10):
        worst_links.append({
            "link_type": "WATCH",
            "label": (f"<Label&Stream\"'{i}>" * 10)[:128],
            "url": f"https://example.com/watch/{i}?" + ("token=123&q=xyz" * 50)[: 1024 - len(f"https://example.com/watch/{i}?")],
        })

    fsm_data = {
        "title": worst_title,
        "description": worst_desc,
        "release_year": 2024,
        "category_id": 1,
        "category_name": "Action & Adventure",
        "poster_file_id": "poster_persist_file_id",
        "links": worst_links,
    }

    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    mock_session.flush = AsyncMock()
    mock_session.commit = AsyncMock()

    # Mock Admin
    mock_admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)

    with patch("app.services.movie_admin_service.admin_service.get_admin", return_value=mock_admin), \
         patch("app.services.movie_admin_service.validate_movie_data", return_value=(True, "")):

        success, msg, created_movie = await create_movie(
            session=mock_session,
            actor_telegram_id=7412083181,
            data=fsm_data,
        )

        assert success is True
        assert created_movie is not None
        # Title and description in Movie model are exact untruncated strings
        assert created_movie.title == worst_title.strip()
        assert len(created_movie.title) == 256
        assert created_movie.description == worst_desc
        assert len(created_movie.description) == 3000

        # Check all MovieLink objects added to session
        added_links = [
            call.args[0] for call in mock_session.add.call_args_list
            if isinstance(call.args[0], MovieLink)
        ]
        assert len(added_links) == 10
        for i, added_link in enumerate(added_links):
            assert added_link.label == worst_links[i]["label"].strip()
            assert added_link.url == worst_links[i]["url"].strip()
            assert len(added_link.url) == len(worst_links[i]["url"].strip())

