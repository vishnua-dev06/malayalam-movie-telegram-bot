"""Phase 4B.1 test suite — Add Movie Feature (updated for simplified 4-step flow).

Covers:
1. Dashboard & Keyboards integration (role gating, button layouts)
2. Access Control (OWNER, ADMIN, CONTENT_ADMIN allowed; unauthorized & inactive rejected)
3. Service Layer validation & transactional persistence (atomic commit, rollback, field validation)
4. Simplified 4-step Add Movie FSM (Category -> Year -> Title -> Upload/DONE, cancel)
5. Duplicate DONE prevention & legacy regressions
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Message, PhotoSize, ReplyKeyboardMarkup, User as TelegramUser

from app.core.constants import AdminPermission, AdminRole, MAX_LINKS_PER_MOVIE, role_has_permission
from app.core.guards import UNAUTHORIZED_MESSAGE
from app.database.models import Category, Movie
from app.database.models.admin import Admin
from app.keyboards.admin_menu import (
    get_admin_dashboard_keyboard,
    get_movie_cancel_keyboard,
    get_movie_category_keyboard,
    get_movie_created_keyboard,
    get_movie_files_menu_keyboard,
    get_movie_management_keyboard,
    get_movie_title_keyboard,
    get_movie_year_keyboard,
)
from app.services import movie_admin_service
from app.states.movie import MovieAddStates


@pytest.fixture
def memory_fsm_context() -> FSMContext:
    """Provide a real FSMContext backed by in-memory storage."""
    storage = MemoryStorage()
    key = StorageKey(bot_id=123456, chat_id=1001, user_id=1001)
    return FSMContext(storage=storage, key=key)


def _make_admin_msg(text: str = "", user_id: int = 7412083181) -> AsyncMock:
    msg = AsyncMock(spec=Message)
    msg.text = text
    msg.chat = MagicMock(id=user_id)
    msg.from_user = TelegramUser(id=user_id, is_bot=False, first_name="Owner")
    msg.answer = AsyncMock()
    return msg


# ==============================================================================
# 1. DASHBOARD & KEYBOARDS INTEGRATION
# ==============================================================================


def test_dashboard_keyboard_has_add_movie_for_authorized_roles():
    """OWNER, ADMIN, and CONTENT_ADMIN see '🎬 Add Movie' on admin dashboard."""
    for role in (AdminRole.OWNER.value, AdminRole.ADMIN.value, AdminRole.CONTENT_ADMIN.value):
        kb = get_admin_dashboard_keyboard(role)
        assert isinstance(kb, ReplyKeyboardMarkup)
        button_texts = [btn.text for row in kb.keyboard for btn in row]
        assert "🎬 Add Movie" in button_texts


def test_dashboard_keyboard_does_not_disturb_admin_management():
    """Verify Admin Management remains strictly OWNER-only on dashboard."""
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
    """Verify ReplyKeyboardMarkup builders for the simplified 4-step Add Movie flow."""
    kb_cancel = get_movie_cancel_keyboard()
    assert isinstance(kb_cancel, ReplyKeyboardMarkup)
    assert kb_cancel.keyboard[0][0].text == "❌ CANCEL"

    cat1 = Category(id=1, name="Malayalam Movies", slug="malayalam-movies")
    cat2 = Category(id=2, name="Dubbed", slug="dubbed")
    kb_cat = get_movie_category_keyboard([cat1, cat2])
    assert isinstance(kb_cat, ReplyKeyboardMarkup)
    cat_texts = [btn.text for row in kb_cat.keyboard for btn in row]
    assert "📁 Malayalam Movies" in cat_texts
    assert "📁 Dubbed" in cat_texts
    assert "❌ CANCEL" in cat_texts

    kb_year = get_movie_year_keyboard()
    assert isinstance(kb_year, ReplyKeyboardMarkup)
    year_texts = [btn.text for row in kb_year.keyboard for btn in row]
    for yr in ("📅 2027", "📅 2026", "📅 2025", "📅 2024", "📅 2023"):
        assert yr in year_texts
    assert "⬅️ Go Back" in year_texts
    assert "❌ CANCEL" in year_texts

    kb_title = get_movie_title_keyboard()
    assert isinstance(kb_title, ReplyKeyboardMarkup)
    assert [b.text for b in kb_title.keyboard[-1]] == ["⬅️ Go Back", "❌ CANCEL"]

    kb_files_empty = get_movie_files_menu_keyboard(0)
    empty_texts = [btn.text for row in kb_files_empty.keyboard for btn in row]
    assert "✅ DONE" in empty_texts
    assert "🗑 Remove Last File" not in empty_texts
    assert "⬅️ Go Back" in empty_texts
    assert "❌ CANCEL" in empty_texts

    kb_files = get_movie_files_menu_keyboard(2)
    files_texts = [btn.text for row in kb_files.keyboard for btn in row]
    assert "✅ DONE" in files_texts
    assert "🗑 Remove Last File" in files_texts
    assert "⬅️ Go Back" in files_texts
    assert "❌ CANCEL" in files_texts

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

    mock_msg = _make_admin_msg("🎬 Add Movie", user_id=999999)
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

    mock_msg = _make_admin_msg("🎬 Add Movie", user_id=888888)
    mock_state = AsyncMock(spec=FSMContext)

    with patch("app.handlers.admin_movie.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await start_add_movie(mock_msg, mock_state)
        mock_msg.answer.assert_called_once_with(UNAUTHORIZED_MESSAGE)


@pytest.mark.asyncio
async def test_unauthorized_user_cannot_execute_done_save():
    """Non-admin cannot bypass FSM to execute DONE save directly."""
    from app.handlers.admin_movie import done_movie_files

    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    res_none = MagicMock()
    res_none.scalar_one_or_none.return_value = None
    mock_session.execute.return_value = res_none

    mock_msg = _make_admin_msg("✅ DONE", user_id=999999)
    mock_state = AsyncMock(spec=FSMContext)

    with patch("app.handlers.admin_movie.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await done_movie_files(mock_msg, mock_state)
        mock_msg.answer.assert_called_once_with(UNAUTHORIZED_MESSAGE)


# ==============================================================================
# 3. SERVICE LAYER VALIDATION & PERSISTENCE
# ==============================================================================


@pytest.mark.asyncio
async def test_validate_movie_data_success():
    """Valid movie parameters pass validation."""
    mock_session = AsyncMock()
    mock_session.get.return_value = Category(id=1, name="Malayalam", is_active=True)

    is_valid, msg = await movie_admin_service.validate_movie_data(
        session=mock_session,
        title="Drishyam",
        release_year=2013,
        category_id=1,
        links=[{"link_type": "WATCH", "label": "Watch Now", "url": "https://example.com/watch"}],
    )
    assert is_valid is True
    assert msg == "Valid"


@pytest.mark.asyncio
async def test_validate_movie_data_rejects_empty_or_excessive_title():
    """Empty or >256 character titles are rejected."""
    mock_session = AsyncMock()

    is_valid, msg = await movie_admin_service.validate_movie_data(
        session=mock_session, title="   ", release_year=2024, category_id=None
    )
    assert is_valid is False
    assert "empty" in msg.lower()

    is_valid, msg = await movie_admin_service.validate_movie_data(
        session=mock_session, title="A" * 257, release_year=2024, category_id=None
    )
    assert is_valid is False
    assert "256" in msg


@pytest.mark.asyncio
async def test_validate_movie_data_rejects_invalid_year():
    """Years outside 1900-2100 are rejected."""
    mock_session = AsyncMock()

    for bad_year in (1899, 2101, 1800, 3000):
        is_valid, msg = await movie_admin_service.validate_movie_data(
            session=mock_session, title="Valid Title", release_year=bad_year, category_id=None
        )
        assert is_valid is False
        assert "year" in msg.lower()


@pytest.mark.asyncio
async def test_validate_movie_data_rejects_inactive_category():
    """Non-existent or inactive category IDs are rejected."""
    mock_session = AsyncMock()
    mock_session.get.return_value = Category(id=9, name="Old", is_active=False)

    is_valid, msg = await movie_admin_service.validate_movie_data(
        session=mock_session, title="Valid", release_year=2024, category_id=9
    )
    assert is_valid is False
    assert "category" in msg.lower()


@pytest.mark.asyncio
async def test_validate_movie_data_rejects_invalid_links():
    """Invalid link types or unsafe URLs are rejected."""
    mock_session = AsyncMock()

    is_valid, msg = await movie_admin_service.validate_movie_data(
        session=mock_session,
        title="Valid",
        release_year=2024,
        category_id=None,
        links=[{"link_type": "BOGUS", "label": "Bad", "url": "https://example.com"}],
    )
    assert is_valid is False
    assert "link type" in msg.lower()

    is_valid, msg = await movie_admin_service.validate_movie_data(
        session=mock_session,
        title="Valid",
        release_year=2024,
        category_id=None,
        links=[{"link_type": "WATCH", "label": "Bad", "url": "javascript:alert(1)"}],
    )
    assert is_valid is False
    assert "url" in msg.lower()


@pytest.mark.asyncio
async def test_create_movie_atomic_persistence_with_links():
    """create_movie atomically persists Movie, MovieLinks, and audit log."""
    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    mock_session.get.return_value = Category(id=1, name="Malayalam", is_active=True)

    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)

    def _assign_id(obj):
        if getattr(obj, "id", None) is None:
            obj.id = 10

    mock_session.add.side_effect = _assign_id

    with patch("app.services.movie_admin_service.admin_service.get_admin", return_value=admin):
        success, msg, movie = await movie_admin_service.create_movie(
            session=mock_session,
            actor_telegram_id=admin.telegram_id,
            data={
                "title": "Lucifer",
                "release_year": 2019,
                "category_id": 1,
                "links": [
                    {"link_type": "WATCH", "label": "Watch", "url": "https://example.com/1"},
                    {"link_type": "DOWNLOAD", "label": "Download", "url": "https://example.com/2"},
                ],
            },
        )

    assert success is True
    assert movie is not None
    assert movie.title == "Lucifer"
    assert mock_session.add.call_count == 4  # 1 movie + 2 links + 1 audit
    assert mock_session.commit.called


@pytest.mark.asyncio
async def test_create_movie_rolls_back_on_db_exception():
    """Database error during create_movie triggers rollback and returns failure tuple."""
    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    mock_session.get.return_value = Category(id=1, name="Malayalam", is_active=True)
    mock_session.flush.side_effect = RuntimeError("DB failure")
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)

    with patch("app.services.movie_admin_service.admin_service.get_admin", return_value=admin):
        success, msg, movie = await movie_admin_service.create_movie(
            session=mock_session,
            actor_telegram_id=admin.telegram_id,
            data={"title": "Fail Movie", "release_year": 2024, "category_id": 1},
        )

    assert success is False
    assert movie is None
    assert mock_session.rollback.called


@pytest.mark.asyncio
async def test_regression_max_links_limit_enforced():
    """System enforces maximum MAX_LINKS_PER_MOVIE links in service validation."""
    mock_session = AsyncMock()
    too_many = [
        {"link_type": "WATCH", "label": f"L{i}", "url": f"https://example.com/{i}"}
        for i in range(MAX_LINKS_PER_MOVIE + 1)
    ]
    is_valid, msg = await movie_admin_service.validate_movie_data(
        session=mock_session, title="Links Test", release_year=2024, category_id=None, links=too_many
    )
    assert is_valid is False
    assert str(MAX_LINKS_PER_MOVIE) in msg


# ==============================================================================
# 4. SIMPLIFIED 4-STEP ADD MOVIE FSM
# ==============================================================================


@pytest.mark.asyncio
async def test_fsm_start_and_cancel_clears_state(memory_fsm_context: FSMContext):
    """Starting workflow enters waiting_for_category; cancelling clears state."""
    from app.handlers.admin_movie import cancel_add_movie, start_add_movie

    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    cat = Category(id=1, name="Malayalam Movies", slug="malayalam-movies", is_active=True)

    with patch("app.handlers.admin_movie.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie.catalogue_service.get_active_categories", AsyncMock(return_value=[cat])), \
         patch("app.handlers.admin_movie.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await start_add_movie(_make_admin_msg("🎬 Add Movie"), memory_fsm_context)
        assert await memory_fsm_context.get_state() == MovieAddStates.waiting_for_category.state

        await cancel_add_movie(_make_admin_msg("❌ CANCEL"), memory_fsm_context)
        assert await memory_fsm_context.get_state() is None
        assert await memory_fsm_context.get_data() == {}


@pytest.mark.asyncio
async def test_fsm_step1_category_selection(memory_fsm_context: FSMContext):
    """Step 1 accepts valid category button and advances to waiting_for_year."""
    from app.handlers.admin_movie import process_movie_category

    cat = Category(id=1, name="Malayalam Movies", slug="malayalam-movies", is_active=True)
    mock_session = AsyncMock()
    mock_session.get.return_value = cat
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)

    await memory_fsm_context.set_state(MovieAddStates.waiting_for_category)
    await memory_fsm_context.set_data({"displayed_categories": {"📁 Malayalam Movies": 1}})

    with patch("app.handlers.admin_movie.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await process_movie_category(_make_admin_msg("📁 Malayalam Movies"), memory_fsm_context)
        assert await memory_fsm_context.get_state() == MovieAddStates.waiting_for_year.state
        assert (await memory_fsm_context.get_data())["category_id"] == 1


@pytest.mark.asyncio
async def test_fsm_step2_year_validation(memory_fsm_context: FSMContext):
    """Step 2 rejects invalid years, accepts button or typed valid year -> waiting_for_title."""
    from app.handlers.admin_movie import process_movie_year

    mock_session = AsyncMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    await memory_fsm_context.set_state(MovieAddStates.waiting_for_year)

    with patch("app.handlers.admin_movie.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await process_movie_year(_make_admin_msg("1800"), memory_fsm_context)
        assert await memory_fsm_context.get_state() == MovieAddStates.waiting_for_year.state

        await process_movie_year(_make_admin_msg("📅 2026"), memory_fsm_context)
        assert await memory_fsm_context.get_state() == MovieAddStates.waiting_for_title.state
        assert (await memory_fsm_context.get_data())["release_year"] == 2026


@pytest.mark.asyncio
async def test_fsm_step3_title_validation(memory_fsm_context: FSMContext):
    """Step 3 rejects empty, >256, and command titles; accepts valid title -> waiting_for_files."""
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

        for bad_title in ("   ", "A" * 257, "/admin"):
            await process_movie_title(_make_admin_msg(bad_title), memory_fsm_context)
            assert await memory_fsm_context.get_state() == MovieAddStates.waiting_for_title.state

        await process_movie_title(_make_admin_msg("Premalu"), memory_fsm_context)
        assert await memory_fsm_context.get_state() == MovieAddStates.waiting_for_files.state
        assert (await memory_fsm_context.get_data())["title"] == "Premalu"


@pytest.mark.asyncio
async def test_fsm_step4_done_saves_and_clears_state(memory_fsm_context: FSMContext):
    """Step 4 DONE persists movie with optional photo poster and clears FSM."""
    from app.handlers.admin_movie import done_movie_files, process_movie_poster_in_upload

    mock_session = AsyncMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    saved = Movie(id=77, title="Premalu", release_year=2026, category_id=1, is_active=True)

    await memory_fsm_context.set_state(MovieAddStates.waiting_for_files)
    await memory_fsm_context.set_data(
        {
            "category_id": 1,
            "category_name": "Malayalam Movies",
            "release_year": 2026,
            "title": "Premalu",
            "media_files": [{"media_type": "video", "telegram_file_id": "fid1", "label": "P.mkv"}],
        }
    )

    with patch("app.handlers.admin_movie.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie.movie_admin_service.create_movie", AsyncMock(return_value=(True, "ok", saved))) as mock_create, \
         patch("app.handlers.admin_movie.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        pmsg = _make_admin_msg("")
        pmsg.photo = [PhotoSize(file_id="poster_77", file_unique_id="up77", width=200, height=300)]
        await process_movie_poster_in_upload(pmsg, memory_fsm_context)

        done_msg = _make_admin_msg("✅ DONE")
        await done_movie_files(done_msg, memory_fsm_context)

        assert await memory_fsm_context.get_state() is None
        mock_create.assert_awaited_once()
        assert mock_create.await_args.kwargs["data"]["poster_file_id"] == "poster_77"
        assert "Poster:</b> Yes" in done_msg.answer.call_args[0][0]


@pytest.mark.asyncio
async def test_fsm_step4_double_done_prevented(memory_fsm_context: FSMContext):
    """Second DONE tap after state cleared does not create a duplicate movie."""
    from app.handlers.admin_movie import done_movie_files

    mock_session = AsyncMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    saved = Movie(id=88, title="Aavesham", release_year=2024, category_id=1, is_active=True)

    await memory_fsm_context.set_state(MovieAddStates.waiting_for_files)
    await memory_fsm_context.set_data(
        {
            "category_id": 1,
            "release_year": 2024,
            "title": "Aavesham",
            "media_files": [{"media_type": "video", "telegram_file_id": "fid2", "label": "A.mkv"}],
        }
    )

    with patch("app.handlers.admin_movie.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie.movie_admin_service.create_movie", AsyncMock(return_value=(True, "ok", saved))) as mock_create, \
         patch("app.handlers.admin_movie.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await done_movie_files(_make_admin_msg("✅ DONE"), memory_fsm_context)
        await done_movie_files(_make_admin_msg("✅ DONE"), memory_fsm_context)
        assert mock_create.await_count == 1


@pytest.mark.asyncio
async def test_regression_cancel_during_movie_add_states(memory_fsm_context: FSMContext):
    """/cancel command while in MovieAddStates triggers Add Movie cancellation."""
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

        msg = _make_admin_msg("/cancel")
        await cancel_add_movie(msg, memory_fsm_context)

        assert await memory_fsm_context.get_state() is None
        assert await memory_fsm_context.get_data() == {}
        assert "Add Movie Cancelled" in msg.answer.call_args[0][0]
        assert mock_session.add.called
        assert mock_session.commit.called


@pytest.mark.asyncio
async def test_admin_add_removed_from_admin_fsm():
    """AdminAddStates is completely removed from the project."""
    import app.states.admin as admin_states

    assert not hasattr(admin_states, "AdminAddStates")
