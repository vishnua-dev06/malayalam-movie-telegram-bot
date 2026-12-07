"""Phase 5D — Complete Admin Workflows Migration to Reply Keyboard Tests."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Message, ReplyKeyboardMarkup, User as TelegramUser

from app.core.constants import AdminRole
from app.database.models.admin import Admin
from app.database.models.audit_log import AuditLog
from app.states.admin import AdminMgmtStates
from app.states.movie import MovieAddStates, MovieDeleteStates, MovieEditStates


@pytest.fixture
def memory_fsm_context() -> FSMContext:
    storage = MemoryStorage()
    key = StorageKey(bot_id=1, chat_id=100, user_id=7412083181)
    return FSMContext(storage=storage, key=key)


def _make_message(text: str, user_id: int = 7412083181) -> Message:
    msg = AsyncMock(spec=Message)
    msg.text = text
    msg.from_user = TelegramUser(id=user_id, is_bot=False, first_name="Owner")
    msg.answer = AsyncMock()
    return msg


# ==============================================================================
# 1. REGRESSION: ZERO INLINE KEYBOARDS / CALLBACKS IN app/
# ==============================================================================


def test_zero_inline_keyboards_and_callbacks_in_app():
    """Project-wide Phase 5D audit: zero InlineKeyboard or CallbackQuery code in app/ (except FSub)."""
    app_dir = Path("app")
    fsub_allowed = {
        Path("app/handlers/subscription.py"),
        Path("app/keyboards/subscription.py"),
    }
    forbidden_tokens = [
        "InlineKeyboardMarkup",
        "InlineKeyboardBuilder",
        "InlineKeyboardButton",
        "callback_data",
        "CallbackQuery",
        "callback_query",
    ]
    violations: list[str] = []
    for py_file in app_dir.rglob("*.py"):
        if py_file in fsub_allowed:
            continue
        content = py_file.read_text(encoding="utf-8")
        for token in forbidden_tokens:
            if token in content:
                violations.append(f"{py_file}: {token}")

    assert violations == [], f"Forbidden inline/callback references found: {violations}"


def test_no_transitional_admin_dashboard_callback_in_admin_handler():
    """Transitional cb_admin_dashboard_transitional and admin:dashboard are removed."""
    import app.handlers.admin as admin_mod

    assert not hasattr(admin_mod, "cb_admin_dashboard_transitional")
    source = Path("app/handlers/admin.py").read_text(encoding="utf-8")
    assert "admin:dashboard" not in source


# ==============================================================================
# 2. ADMIN MANAGEMENT KEYBOARDS (ReplyKeyboardMarkup)
# ==============================================================================


def test_admin_management_keyboards_are_reply_keyboards():
    """All admin management keyboards return ReplyKeyboardMarkup with expected buttons."""
    from app.keyboards.admin_menu import (
        get_admin_detail_keyboard,
        get_admin_list_keyboard,
        get_admin_management_keyboard,
        get_audit_logs_keyboard,
        get_back_to_dashboard_keyboard,
        get_confirm_action_keyboard,
        get_new_admin_role_keyboard,
        get_role_select_keyboard,
    )

    mgmt_kb = get_admin_management_keyboard()
    assert isinstance(mgmt_kb, ReplyKeyboardMarkup)
    mgmt_texts = [b.text for r in mgmt_kb.keyboard for b in r]
    assert "📋 Admin List" in mgmt_texts
    assert "➕ Add Admin" not in mgmt_texts
    assert "📜 Audit Logs" in mgmt_texts
    assert "⚙️ Settings" in mgmt_texts
    assert "🔙 Back to Admin Dashboard" in mgmt_texts

    admins = [
        Admin(id=i, telegram_id=1000 + i, role=AdminRole.ADMIN.value, is_active=True)
        for i in range(1, 12)
    ]
    list_kb = get_admin_list_keyboard(admins, page=1, page_size=8)
    assert isinstance(list_kb, ReplyKeyboardMarkup)
    list_texts = [b.text for r in list_kb.keyboard for b in r]
    assert "➡️ Next Page" in list_texts
    assert "🔙 Back to Admin Management" in list_texts

    owner = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    regular = Admin(id=2, telegram_id=999999, role=AdminRole.ADMIN.value, is_active=True)
    detail_owner_kb = get_admin_detail_keyboard(owner, viewer_is_owner=True)
    assert isinstance(detail_owner_kb, ReplyKeyboardMarkup)
    detail_owner_texts = [b.text for r in detail_owner_kb.keyboard for b in r]
    assert "🔴 Deactivate Admin" not in detail_owner_texts
    assert "🔄 Change Role" not in detail_owner_texts

    detail_reg_kb = get_admin_detail_keyboard(regular, viewer_is_owner=True)
    detail_reg_texts = [b.text for r in detail_reg_kb.keyboard for b in r]
    assert "🔴 Deactivate Admin" in detail_reg_texts
    assert "🔄 Change Role" in detail_reg_texts

    assert isinstance(get_confirm_action_keyboard(), ReplyKeyboardMarkup)
    assert isinstance(get_role_select_keyboard(), ReplyKeyboardMarkup)
    assert isinstance(get_new_admin_role_keyboard(), ReplyKeyboardMarkup)
    assert isinstance(get_back_to_dashboard_keyboard(), ReplyKeyboardMarkup)
    assert isinstance(get_audit_logs_keyboard(has_prev=True, has_next=True), ReplyKeyboardMarkup)


# ==============================================================================
# 3. ADMIN MANAGEMENT FLOWS (LIST, DETAIL, TOGGLE, ROLE, ADD, LOGS, SETTINGS)
# ==============================================================================


@pytest.mark.asyncio
async def test_admin_management_hub_and_list_selection(memory_fsm_context: FSMContext):
    """OWNER can open Admin Management, view Admin List, and select an admin via Reply Keyboard."""
    from app.handlers.admin import (
        handle_admin_list_select,
        handle_admin_management_menu,
        show_admin_list,
    )

    owner = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    target = Admin(
        id=2,
        telegram_id=555666777,
        role=AdminRole.ADMIN.value,
        is_active=True,
        created_at=datetime.now(timezone.utc),
    )

    mock_session = AsyncMock()
    msg_hub = _make_message("👥 Admin Management")

    with patch("app.handlers.admin.guard_admin", return_value=owner), \
         patch("app.handlers.admin.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await handle_admin_management_menu(msg_hub, memory_fsm_context)
        assert await memory_fsm_context.get_state() == AdminMgmtStates.menu.state
        assert isinstance(msg_hub.answer.call_args[1]["reply_markup"], ReplyKeyboardMarkup)

    # View admin list
    msg_list = _make_message("📋 Admin List")
    with patch("app.handlers.admin.guard_admin", return_value=owner), \
         patch("app.handlers.admin.admin_service.list_admins", return_value=[owner, target]), \
         patch("app.handlers.admin.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await show_admin_list(msg_list, memory_fsm_context, page=1)
        assert await memory_fsm_context.get_state() == AdminMgmtStates.listing.state
        data = await memory_fsm_context.get_data()
        assert "displayed_admins" in data
        target_label = "🟢 ADMIN | 555666777"
        assert data["displayed_admins"][target_label] == 2

    # Select admin from list
    msg_sel = _make_message("🟢 ADMIN | 555666777")
    mock_session.execute = AsyncMock(
        return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=target))
    )
    with patch("app.handlers.admin.guard_admin", return_value=owner), \
         patch("app.handlers.admin.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await handle_admin_list_select(msg_sel, memory_fsm_context)
        assert await memory_fsm_context.get_state() == AdminMgmtStates.viewing.state
        data = await memory_fsm_context.get_data()
        assert data["target_admin_id"] == 2
        assert "555666777" in msg_sel.answer.call_args[0][0]


@pytest.mark.asyncio
async def test_admin_list_stale_selection_handled_gracefully(memory_fsm_context: FSMContext):
    """Unrecognized/stale text in AdminMgmtStates.listing safely refreshes list."""
    from app.handlers.admin import handle_admin_list_select

    owner = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    await memory_fsm_context.set_state(AdminMgmtStates.listing)
    await memory_fsm_context.set_data({"displayed_admins": {"🟢 OWNER | 7412083181": 1}, "admin_list_page": 1})

    mock_session = AsyncMock()
    msg_stale = _make_message("🟢 ADMIN | 99999999")

    with patch("app.handlers.admin.guard_admin", return_value=owner), \
         patch("app.handlers.admin.admin_service.list_admins", return_value=[owner]), \
         patch("app.handlers.admin.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await handle_admin_list_select(msg_stale, memory_fsm_context)
        assert msg_stale.answer.call_count >= 1
        assert "select an administrator" in msg_stale.answer.call_args_list[0][0][0].lower()


@pytest.mark.asyncio
async def test_admin_toggle_and_role_change_with_owner_protection(memory_fsm_context: FSMContext):
    """OWNER can deactivate/reactivate and change role of non-OWNER; OWNER target is protected."""
    from app.handlers.admin import (
        handle_admin_role_execute,
        handle_admin_role_prompt,
        handle_admin_toggle_execute,
        handle_admin_toggle_prompt,
    )

    owner = Admin(
        id=1,
        telegram_id=7412083181,
        role=AdminRole.OWNER.value,
        is_active=True,
        created_at=datetime.now(timezone.utc),
    )
    target = Admin(
        id=2,
        telegram_id=555666777,
        role=AdminRole.ADMIN.value,
        is_active=True,
        created_at=datetime.now(timezone.utc),
    )
    mock_session = AsyncMock()

    # 1. OWNER protection on toggle prompt
    await memory_fsm_context.set_state(AdminMgmtStates.viewing)
    await memory_fsm_context.set_data({"target_admin_id": 1})
    msg_prot = _make_message("🔴 Deactivate Admin")
    mock_session.execute = AsyncMock(
        return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=owner))
    )

    with patch("app.handlers.admin.guard_admin", return_value=owner), \
         patch("app.handlers.admin.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await handle_admin_toggle_prompt(msg_prot, memory_fsm_context)
        assert "OWNER account cannot be modified" in msg_prot.answer.call_args[0][0]
        assert await memory_fsm_context.get_state() == AdminMgmtStates.viewing.state

    # 2. Valid toggle prompt + execute on non-OWNER
    await memory_fsm_context.set_data({"target_admin_id": 2})
    msg_prompt = _make_message("🔴 Deactivate Admin")
    mock_session.execute = AsyncMock(
        return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=target))
    )
    with patch("app.handlers.admin.guard_admin", return_value=owner), \
         patch("app.handlers.admin.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await handle_admin_toggle_prompt(msg_prompt, memory_fsm_context)
        assert await memory_fsm_context.get_state() == AdminMgmtStates.confirming_toggle.state

    msg_confirm = _make_message("✅ Confirm")
    deactivated_target = Admin(
        id=2,
        telegram_id=555666777,
        role=AdminRole.ADMIN.value,
        is_active=False,
        created_at=datetime.now(timezone.utc),
    )
    mock_session.execute = AsyncMock(
        return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=deactivated_target))
    )
    with patch("app.handlers.admin.guard_admin", return_value=owner), \
         patch("app.handlers.admin.admin_service.deactivate_admin", return_value=(True, "Deactivated")), \
         patch("app.handlers.admin.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await handle_admin_toggle_execute(msg_confirm, memory_fsm_context)
        assert await memory_fsm_context.get_state() == AdminMgmtStates.viewing.state

    # 3. Role change prompt + execute
    msg_role_prompt = _make_message("🔄 Change Role")
    mock_session.execute = AsyncMock(
        return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=deactivated_target))
    )
    with patch("app.handlers.admin.guard_admin", return_value=owner), \
         patch("app.handlers.admin.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await handle_admin_role_prompt(msg_role_prompt, memory_fsm_context)
        assert await memory_fsm_context.get_state() == AdminMgmtStates.changing_role.state

    msg_role_exec = _make_message("CONTENT_ADMIN")
    updated_target = Admin(
        id=2,
        telegram_id=555666777,
        role=AdminRole.CONTENT_ADMIN.value,
        is_active=False,
        created_at=datetime.now(timezone.utc),
    )
    mock_session.execute = AsyncMock(
        return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=updated_target))
    )
    with patch("app.handlers.admin.guard_admin", return_value=owner), \
         patch("app.handlers.admin.admin_service.change_admin_role", return_value=(True, "Role updated")), \
         patch("app.handlers.admin.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await handle_admin_role_execute(msg_role_exec, memory_fsm_context)
        assert await memory_fsm_context.get_state() == AdminMgmtStates.viewing.state


@pytest.mark.asyncio
async def test_add_admin_button_removed_from_admin_ui():
    """Verify Add Admin option is completely removed from admin keyboards."""
    from app.keyboards.admin_menu import (
        get_admin_dashboard_keyboard,
        get_admin_list_keyboard,
        get_admin_management_keyboard,
    )

    owner = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    dash_texts = [b.text for r in get_admin_dashboard_keyboard(owner).keyboard for b in r]
    mgmt_texts = [b.text for r in get_admin_management_keyboard().keyboard for b in r]
    list_texts = [b.text for r in get_admin_list_keyboard([owner]).keyboard for b in r]
    assert "➕ Add Admin" not in dash_texts
    assert "➕ Add Admin" not in mgmt_texts
    assert "➕ Add Admin" not in list_texts
    assert "📩 Movie Requests" in dash_texts


@pytest.mark.asyncio
async def test_audit_logs_and_settings_views(memory_fsm_context: FSMContext):
    """OWNER can view paginated audit logs and settings via Reply Keyboard."""
    from app.handlers.admin import (
        handle_audit_logs_pagination,
        show_admin_settings,
        show_audit_logs,
    )

    owner = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    mock_session = AsyncMock()
    logs = [
        AuditLog(
            id=i,
            actor_telegram_id=7412083181,
            action="movie.created",
            target_telegram_id=123,
            success=True,
            created_at=datetime.now(timezone.utc),
        )
        for i in range(1, 12)
    ]

    msg_logs = _make_message("📜 Audit Logs")
    with patch("app.handlers.admin.guard_admin", return_value=owner), \
         patch("app.handlers.admin.audit_service.get_recent_audit_logs", return_value=logs), \
         patch("app.handlers.admin.audit_service.get_audit_log_count", return_value=25), \
         patch("app.handlers.admin.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await show_audit_logs(msg_logs, memory_fsm_context, offset=0)
        assert await memory_fsm_context.get_state() == AdminMgmtStates.viewing_logs.state
        assert "Audit Trail Logs" in msg_logs.answer.call_args[0][0]

    msg_older = _make_message("Older ➡️")
    with patch("app.handlers.admin.guard_admin", return_value=owner), \
         patch("app.handlers.admin.audit_service.get_recent_audit_logs", return_value=[]), \
         patch("app.handlers.admin.audit_service.get_audit_log_count", return_value=25), \
         patch("app.handlers.admin.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await handle_audit_logs_pagination(msg_older, memory_fsm_context)
        assert (await memory_fsm_context.get_data())["audit_logs_offset"] == 5

    msg_settings = _make_message("⚙️ Settings")
    fake_settings = MagicMock(ENVIRONMENT="testing")
    with patch("app.handlers.admin.guard_admin", return_value=owner), \
         patch("app.handlers.admin.get_settings", return_value=fake_settings), \
         patch("app.handlers.admin.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await show_admin_settings(msg_settings, memory_fsm_context)
        assert await memory_fsm_context.get_state() == AdminMgmtStates.viewing_settings.state
        assert "Bot System Configuration" in msg_settings.answer.call_args[0][0]


@pytest.mark.asyncio
async def test_unauthorized_admin_management_rejected(memory_fsm_context: FSMContext):
    """Non-OWNER / unauthorized users are rejected from Admin Management."""
    from app.handlers.admin import handle_admin_management_menu

    msg = _make_message("👥 Admin Management", user_id=999000111)
    mock_session = AsyncMock()

    with patch("app.handlers.admin.guard_admin", return_value=None), \
         patch("app.handlers.admin.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        await handle_admin_management_menu(msg, memory_fsm_context)
        assert await memory_fsm_context.get_state() is None


# ==============================================================================
# 4. ADD / EDIT / DELETE MOVIE REPLY KEYBOARD INTEGRATION
# ==============================================================================


def test_all_movie_workflows_use_reply_keyboards_exclusively():
    """Add, Edit, and Delete Movie keyboards are all ReplyKeyboardMarkup."""
    from app.keyboards.admin_menu import (
        get_movie_cancel_keyboard,
        get_movie_confirm_keyboard,
        get_movie_delete_confirm_keyboard,
        get_movie_delete_search_results_keyboard,
        get_movie_edit_confirm_keyboard,
        get_movie_edit_link_type_keyboard,
        get_movie_edit_links_menu_keyboard,
        get_movie_edit_menu_keyboard,
        get_movie_link_type_keyboard,
        get_movie_links_menu_keyboard,
        get_movie_management_keyboard,
    )

    kbs = [
        get_movie_management_keyboard(),
        get_movie_cancel_keyboard(),
        get_movie_link_type_keyboard(),
        get_movie_links_menu_keyboard(0),
        get_movie_confirm_keyboard(),
        get_movie_edit_menu_keyboard(),
        get_movie_edit_link_type_keyboard(),
        get_movie_edit_links_menu_keyboard([]),
        get_movie_edit_confirm_keyboard(),
        get_movie_delete_search_results_keyboard([], page=1, total_pages=1),
        get_movie_delete_confirm_keyboard(),
    ]
    for kb in kbs:
        assert isinstance(kb, ReplyKeyboardMarkup)
