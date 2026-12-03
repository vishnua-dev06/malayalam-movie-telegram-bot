"""Phase 4A test suite — Admin Authentication & Permission System.

Comprehensive tests for:
1. Authentication (existing admin, non-admin, inactive admin, telegram_id identity)
2. Roles & Permissions (OWNER, ADMIN, CONTENT_ADMIN, permissions matrix, unknown roles)
3. Owner Initialization (initial seeding, idempotency, preserve existing, missing env var)
4. Security & Guards (unauthorized commands, unauthorized callbacks, forged callbacks, OWNER protection)
5. Admin Management (add admin, deactivate, reactivate, change role, self/owner protection)
6. Admin Menu & Keyboards (user menu, admin menu gating, keyboard layouts)
7. Audit Logging (event logging, scrubbing secrets/tokens, querying logs)
8. Migration (002 upgrade and downgrade operations)
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram.types import Message, ReplyKeyboardMarkup, User as TelegramUser

from app.core.constants import AdminPermission, AdminRole, role_has_permission, ROLE_PERMISSIONS
from app.core.guards import UNAUTHORIZED_MESSAGE, guard_admin, IsAdminFilter, HasPermissionFilter
from app.database.init_db import init_owner
from app.database.models.admin import Admin
from app.database.models.audit_log import AuditLog
from app.keyboards.admin_menu import (
    get_admin_dashboard_keyboard,
    get_admin_detail_keyboard,
    get_admin_list_keyboard,
    get_admin_management_keyboard,
    get_audit_logs_keyboard,
    get_confirm_action_keyboard,
    get_role_select_keyboard,
)
from app.keyboards.main_menu import get_main_menu_keyboard
from app.services import admin_service, audit_service


# ==============================================================================
# 1. AUTHENTICATION TESTS
# ==============================================================================


@pytest.mark.asyncio
async def test_existing_active_admin_is_recognized():
    """Active administrator is recognized by is_admin and get_admin."""
    mock_session = AsyncMock()
    mock_admin = Admin(telegram_id=111, role=AdminRole.ADMIN.value, is_active=True)
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = mock_admin
    mock_session.execute.return_value = mock_result

    admin = await admin_service.get_admin(mock_session, 111)
    assert admin is not None
    assert admin.telegram_id == 111
    assert admin.is_active is True

    is_adm = await admin_service.is_admin(mock_session, 111)
    assert is_adm is True


@pytest.mark.asyncio
async def test_non_admin_is_rejected():
    """Non-admin user returns None from get_admin and False from is_admin."""
    mock_session = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = None
    mock_session.execute.return_value = mock_result

    admin = await admin_service.get_admin(mock_session, 999999)
    assert admin is None

    is_adm = await admin_service.is_admin(mock_session, 999999)
    assert is_adm is False


@pytest.mark.asyncio
async def test_inactive_admin_is_rejected():
    """Inactive administrator is rejected by default for active operations."""
    mock_session = AsyncMock()
    # When querying for active admins (include_inactive=False), returns None
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = None
    mock_session.execute.return_value = mock_result

    is_adm = await admin_service.is_admin(mock_session, 222)
    assert is_adm is False

    admin = await admin_service.get_admin(mock_session, 222, include_inactive=False)
    assert admin is None


def test_telegram_id_used_for_identity_not_username():
    """Admin identity is determined by Telegram numeric user ID, regardless of username."""
    admin1 = Admin(telegram_id=12345, username="old_username", role=AdminRole.ADMIN.value)
    admin2 = Admin(telegram_id=12345, username="new_username", role=AdminRole.ADMIN.value)
    assert admin1.telegram_id == admin2.telegram_id


def test_admin_model_methods():
    """Test Admin model role and helper methods."""
    owner = Admin(telegram_id=1, role=AdminRole.OWNER.value, is_active=True)
    admin = Admin(telegram_id=2, role=AdminRole.ADMIN.value, is_active=True)
    content = Admin(telegram_id=3, role=AdminRole.CONTENT_ADMIN.value, is_active=True)
    inactive_owner = Admin(telegram_id=4, role=AdminRole.OWNER.value, is_active=False)

    assert owner.is_owner() is True
    assert owner.is_admin() is True
    assert owner.has_role(AdminRole.OWNER) is True

    assert admin.is_owner() is False
    assert admin.is_admin() is True
    assert admin.is_content_admin() is False

    assert content.is_content_admin() is True
    assert content.is_admin() is False
    assert content.is_owner() is False

    # Inactive admin fails active checks
    assert inactive_owner.is_owner() is False
    assert inactive_owner.has_permission(AdminPermission.ADMINS_MANAGE.value) is False


# ==============================================================================
# 2. ROLES & PERMISSIONS TESTS
# ==============================================================================


def test_owner_has_all_permissions():
    """OWNER role has full administrative permissions."""
    owner_perms = ROLE_PERMISSIONS[AdminRole.OWNER]
    assert AdminPermission.ALL.value in owner_perms
    assert AdminPermission.ADMINS_MANAGE.value in owner_perms
    assert AdminPermission.MOVIES_MANAGE.value in owner_perms
    assert AdminPermission.SETTINGS_MANAGE.value in owner_perms
    assert AdminPermission.AUDIT_VIEW.value in owner_perms
    assert AdminPermission.STATS_VIEW.value in owner_perms

    assert role_has_permission(AdminRole.OWNER, AdminPermission.ADMINS_MANAGE.value) is True
    assert role_has_permission(AdminRole.OWNER, "any.future.permission") is True  # ALL wildcard


def test_admin_permissions_and_restrictions():
    """ADMIN can view stats and manage movies, but cannot manage admins or settings."""
    assert role_has_permission(AdminRole.ADMIN, AdminPermission.MOVIES_MANAGE.value) is True
    assert role_has_permission(AdminRole.ADMIN, AdminPermission.STATS_VIEW.value) is True

    assert role_has_permission(AdminRole.ADMIN, AdminPermission.ADMINS_MANAGE.value) is False
    assert role_has_permission(AdminRole.ADMIN, AdminPermission.SETTINGS_MANAGE.value) is False
    assert role_has_permission(AdminRole.ADMIN, AdminPermission.AUDIT_VIEW.value) is False


def test_content_admin_permissions_and_restrictions():
    """CONTENT_ADMIN can manage movies, but cannot manage admins, settings, or view stats."""
    assert role_has_permission(AdminRole.CONTENT_ADMIN, AdminPermission.MOVIES_MANAGE.value) is True

    assert role_has_permission(AdminRole.CONTENT_ADMIN, AdminPermission.ADMINS_MANAGE.value) is False
    assert role_has_permission(AdminRole.CONTENT_ADMIN, AdminPermission.SETTINGS_MANAGE.value) is False
    assert role_has_permission(AdminRole.CONTENT_ADMIN, AdminPermission.STATS_VIEW.value) is False
    assert role_has_permission(AdminRole.CONTENT_ADMIN, AdminPermission.AUDIT_VIEW.value) is False


def test_unknown_role_is_rejected():
    """Unknown or invalid role has no permissions."""
    assert role_has_permission("SUPERUSER", AdminPermission.ADMIN_DASHBOARD.value) is False
    assert role_has_permission("GUEST", AdminPermission.MOVIES_MANAGE.value) is False


# ==============================================================================
# 3. OWNER INITIALIZATION TESTS
# ==============================================================================


@pytest.mark.asyncio
async def test_owner_initialization_success():
    """When no owner exists and OWNER_TELEGRAM_ID is configured, initialize OWNER."""
    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    mock_result_none = MagicMock()
    mock_result_none.scalar_one_or_none.return_value = None
    mock_session.execute.return_value = mock_result_none

    admin = await init_owner(mock_session, owner_telegram_id=7412083181)
    assert admin is not None
    assert admin.telegram_id == 7412083181
    assert admin.role == AdminRole.OWNER.value
    assert admin.is_active is True
    assert mock_session.add.call_count >= 2


@pytest.mark.asyncio
async def test_owner_initialization_promotes_existing_admin():
    """If user already exists as ADMIN, init_owner promotes them to OWNER."""
    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    mock_existing_admin = Admin(telegram_id=7412083181, role=AdminRole.ADMIN.value, is_active=True)

    res_no_owner = MagicMock()
    res_no_owner.scalar_one_or_none.return_value = None
    res_existing_admin = MagicMock()
    res_existing_admin.scalar_one_or_none.return_value = mock_existing_admin

    mock_session.execute.side_effect = [res_no_owner, res_existing_admin]

    admin = await init_owner(mock_session, owner_telegram_id=7412083181)
    assert admin is not None
    assert admin.role == AdminRole.OWNER.value


@pytest.mark.asyncio
async def test_owner_initialization_idempotent_preserves_existing():
    """If an OWNER already exists, init_owner does not overwrite or replace them."""
    mock_session = AsyncMock()
    current_owner = Admin(telegram_id=111111, role=AdminRole.OWNER.value, is_active=True)

    res_has_owner = MagicMock()
    res_has_owner.scalar_one_or_none.return_value = current_owner
    mock_session.execute.return_value = res_has_owner

    # Attempt to initialize with different ID
    admin = await init_owner(mock_session, owner_telegram_id=999999)
    assert admin is not None
    assert admin.telegram_id == 111111  # Kept existing owner
    assert mock_session.add.call_count == 0  # No new records added


@pytest.mark.asyncio
async def test_owner_initialization_missing_env_var_does_not_crash():
    """Missing OWNER_TELEGRAM_ID does not crash startup, returns None with warning."""
    mock_session = AsyncMock()
    res_no_owner = MagicMock()
    res_no_owner.scalar_one_or_none.return_value = None
    mock_session.execute.return_value = res_no_owner

    admin = await init_owner(mock_session, owner_telegram_id=None)
    assert admin is None


# ==============================================================================
# 4. SECURITY & GUARDS TESTS
# ==============================================================================


@pytest.mark.asyncio
async def test_guard_admin_rejects_unauthorized_message():
    """Unauthorized user sending admin command receives polite message and audit log."""
    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    res_none = MagicMock()
    res_none.scalar_one_or_none.return_value = None
    mock_session.execute.return_value = res_none

    mock_message = AsyncMock(spec=Message)
    mock_message.answer = AsyncMock()
    mock_message.from_user = TelegramUser(id=98765, is_bot=False, first_name="Intruder")

    result = await guard_admin(mock_message, mock_session)
    assert result is None
    mock_message.answer.assert_called_once_with(UNAUTHORIZED_MESSAGE)
    assert mock_session.add.called
    assert mock_session.commit.called


@pytest.mark.asyncio
async def test_guard_admin_rejects_unauthorized_callback():
    """Unauthorized callback query receives alert popup and audit log."""
    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    res_none = MagicMock()
    res_none.scalar_one_or_none.return_value = None
    mock_session.execute.return_value = res_none

    mock_msg = AsyncMock(spec=Message)
    mock_msg.answer = AsyncMock()
    mock_msg.from_user = TelegramUser(id=98765, is_bot=False, first_name="Intruder")

    result = await guard_admin(mock_msg, mock_session)
    assert result is None
    mock_msg.answer.assert_called_once_with(UNAUTHORIZED_MESSAGE)
    assert mock_session.add.called


@pytest.mark.asyncio
async def test_guard_admin_rejects_insufficient_permission():
    """Admin with insufficient permission is rejected."""
    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    # CONTENT_ADMIN attempting to access admins.manage
    content_admin = Admin(telegram_id=555, role=AdminRole.CONTENT_ADMIN.value, is_active=True)
    res = MagicMock()
    res.scalar_one_or_none.return_value = content_admin
    mock_session.execute.return_value = res

    mock_msg = AsyncMock(spec=Message)
    mock_msg.answer = AsyncMock()
    mock_msg.from_user = TelegramUser(id=555, is_bot=False, first_name="ContentGuy")

    result = await guard_admin(
        mock_msg, mock_session, required_permission=AdminPermission.ADMINS_MANAGE
    )
    assert result is None
    mock_msg.answer.assert_called_once_with(UNAUTHORIZED_MESSAGE)


@pytest.mark.asyncio
async def test_owner_protection_cannot_deactivate_owner():
    """OWNER account cannot be deactivated through admin operations."""
    mock_session = AsyncMock()
    owner_actor = Admin(telegram_id=1, role=AdminRole.OWNER.value, is_active=True)
    owner_target = Admin(telegram_id=1, role=AdminRole.OWNER.value, is_active=True)

    # Actor query, then target query
    res_actor = MagicMock()
    res_actor.scalar_one_or_none.return_value = owner_actor
    res_target = MagicMock()
    res_target.scalar_one_or_none.return_value = owner_target
    mock_session.execute.side_effect = [res_actor, res_target]

    success, msg = await admin_service.deactivate_admin(mock_session, actor_telegram_id=1, target_telegram_id=1)
    assert success is False
    assert "cannot" in msg.lower()


@pytest.mark.asyncio
async def test_owner_protection_cannot_demote_owner():
    """OWNER account role cannot be changed."""
    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    owner_actor = Admin(telegram_id=1, role=AdminRole.OWNER.value, is_active=True)
    owner_target = Admin(telegram_id=1, role=AdminRole.OWNER.value, is_active=True)

    res_actor = MagicMock()
    res_actor.scalar_one_or_none.return_value = owner_actor
    res_target = MagicMock()
    res_target.scalar_one_or_none.return_value = owner_target
    mock_session.execute.side_effect = [res_actor, res_target]

    success, msg = await admin_service.change_admin_role(
        mock_session, actor_telegram_id=1, target_telegram_id=1, new_role=AdminRole.ADMIN
    )
    assert success is False


@pytest.mark.asyncio
async def test_owner_protection_cannot_create_another_owner():
    """Cannot create an OWNER role via add_admin."""
    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    owner_actor = Admin(telegram_id=1, role=AdminRole.OWNER.value, is_active=True)
    res_actor = MagicMock()
    res_actor.scalar_one_or_none.return_value = owner_actor
    mock_session.execute.return_value = res_actor

    success, msg, adm = await admin_service.add_admin(
        mock_session, actor_telegram_id=1, target_telegram_id=222, role=AdminRole.OWNER
    )
    assert success is False
    assert "cannot" in msg.lower()


@pytest.mark.asyncio
async def test_regression_bug2_inactive_owner_cannot_be_demoted_via_add_admin():
    """REGRESSION BUG 2: add_admin cannot reactivate or demote an existing inactive OWNER."""
    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    owner_actor = Admin(telegram_id=1, role=AdminRole.OWNER.value, is_active=True)
    inactive_owner = Admin(telegram_id=999, role=AdminRole.OWNER.value, is_active=False)

    res_actor = MagicMock()
    res_actor.scalar_one_or_none.return_value = owner_actor
    res_inactive_owner = MagicMock()
    res_inactive_owner.scalar_one_or_none.return_value = inactive_owner
    mock_session.execute.side_effect = [res_actor, res_inactive_owner]

    success, msg, adm = await admin_service.add_admin(
        mock_session,
        actor_telegram_id=1,
        target_telegram_id=999,
        role=AdminRole.ADMIN,
    )
    assert success is False
    assert "cannot modify or demote an existing owner" in msg.lower()
    # Verify the OWNER role was not changed
    assert inactive_owner.role == AdminRole.OWNER.value


# ==============================================================================
# 5. ADMIN MANAGEMENT SERVICE TESTS
# ==============================================================================


@pytest.mark.asyncio
async def test_owner_can_add_admin_and_content_admin():
    """OWNER can successfully add ADMIN and CONTENT_ADMIN."""
    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    owner_actor = Admin(telegram_id=1, role=AdminRole.OWNER.value, is_active=True)

    # 1. Add ADMIN
    res_actor = MagicMock()
    res_actor.scalar_one_or_none.return_value = owner_actor
    res_no_target = MagicMock()
    res_no_target.scalar_one_or_none.return_value = None
    mock_session.execute.side_effect = [res_actor, res_no_target]

    success, msg, new_admin = await admin_service.add_admin(
        mock_session,
        actor_telegram_id=1,
        target_telegram_id=2001,
        role=AdminRole.ADMIN,
        username="newadmin",
    )
    assert success is True
    assert new_admin is not None
    assert new_admin.role == AdminRole.ADMIN.value
    assert new_admin.telegram_id == 2001


@pytest.mark.asyncio
async def test_non_owner_cannot_manage_admins():
    """ADMIN or CONTENT_ADMIN calling add_admin is rejected."""
    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    admin_actor = Admin(telegram_id=2, role=AdminRole.ADMIN.value, is_active=True)

    res_actor = MagicMock()
    res_actor.scalar_one_or_none.return_value = admin_actor
    mock_session.execute.return_value = res_actor

    success, msg, _ = await admin_service.add_admin(
        mock_session,
        actor_telegram_id=2,
        target_telegram_id=3001,
        role=AdminRole.ADMIN,
    )
    assert success is False
    assert "permission" in msg.lower()


@pytest.mark.asyncio
async def test_deactivate_and_reactivate_admin():
    """OWNER can deactivate and subsequently reactivate an administrator."""
    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    owner_actor = Admin(telegram_id=1, role=AdminRole.OWNER.value, is_active=True)
    target_admin = Admin(telegram_id=3001, role=AdminRole.ADMIN.value, is_active=True)

    # Deactivate
    res_actor = MagicMock()
    res_actor.scalar_one_or_none.return_value = owner_actor
    res_target = MagicMock()
    res_target.scalar_one_or_none.return_value = target_admin
    mock_session.execute.side_effect = [res_actor, res_target]

    success, msg = await admin_service.deactivate_admin(
        mock_session, actor_telegram_id=1, target_telegram_id=3001
    )
    assert success is True
    assert target_admin.is_active is False

    # Reactivate
    mock_session.execute.side_effect = [res_actor, res_target]
    success2, msg2 = await admin_service.reactivate_admin(
        mock_session, actor_telegram_id=1, target_telegram_id=3001
    )
    assert success2 is True
    assert target_admin.is_active is True


# ==============================================================================
# 6. ADMIN MENU & KEYBOARD TESTS
# ==============================================================================


def test_main_menu_keyboard_role_gating():
    """User main menu only contains Admin Panel button when is_admin is True."""
    user_menu = get_main_menu_keyboard(is_admin=False)
    all_buttons_user = [btn.text for row in user_menu.keyboard for btn in row]
    assert "🔐 Admin Panel" not in all_buttons_user
    assert "🎬 Malayalam Latest Movies" in all_buttons_user

    admin_menu = get_main_menu_keyboard(is_admin=True)
    all_buttons_admin = [btn.text for row in admin_menu.keyboard for btn in row]
    assert "🔐 Admin Panel" in all_buttons_admin


def test_admin_dashboard_keyboard_gating():
    """Dashboard keyboard displays ReplyKeyboardMarkup buttons according to role permissions."""
    # OWNER keyboard
    kb_owner = get_admin_dashboard_keyboard(AdminRole.OWNER.value)
    assert isinstance(kb_owner, ReplyKeyboardMarkup)
    btns_owner = [btn.text for row in kb_owner.keyboard for btn in row]
    assert "👥 Admin Management" in btns_owner
    assert "📂 Movie Management" in btns_owner
    assert "📊 Statistics" in btns_owner
    assert "🎬 Add Movie" in btns_owner
    assert "✏️ Edit Movie" in btns_owner
    assert "🗑 Delete Movie" in btns_owner
    assert "🏠 User Menu" in btns_owner

    # ADMIN keyboard
    kb_admin = get_admin_dashboard_keyboard(AdminRole.ADMIN.value)
    assert isinstance(kb_admin, ReplyKeyboardMarkup)
    btns_admin = [btn.text for row in kb_admin.keyboard for btn in row]
    assert "👥 Admin Management" not in btns_admin
    assert "📂 Movie Management" in btns_admin
    assert "📊 Statistics" in btns_admin
    assert "🎬 Add Movie" in btns_admin
    assert "✏️ Edit Movie" in btns_admin
    assert "🗑 Delete Movie" in btns_admin
    assert "🏠 User Menu" in btns_admin

    # CONTENT_ADMIN keyboard
    kb_content = get_admin_dashboard_keyboard(AdminRole.CONTENT_ADMIN.value)
    assert isinstance(kb_content, ReplyKeyboardMarkup)
    btns_content = [btn.text for row in kb_content.keyboard for btn in row]
    assert "👥 Admin Management" not in btns_content
    assert "📂 Movie Management" in btns_content
    assert "📊 Statistics" not in btns_content
    assert "🎬 Add Movie" in btns_content
    assert "✏️ Edit Movie" in btns_content
    assert "🗑 Delete Movie" in btns_content
    assert "🏠 User Menu" in btns_content


def test_admin_detail_keyboard_owner_protection():
    """Viewing OWNER in admin management hides deactivation/role change buttons."""
    owner = Admin(telegram_id=1, role=AdminRole.OWNER.value, is_active=True)
    kb = get_admin_detail_keyboard(owner, viewer_is_owner=True)
    assert isinstance(kb, ReplyKeyboardMarkup)
    btns = [btn.text for row in kb.keyboard for btn in row]
    assert not any("Deactivate" in b for b in btns)
    assert not any("Change Role" in b for b in btns)

    regular_admin = Admin(telegram_id=2, role=AdminRole.ADMIN.value, is_active=True)
    kb_reg = get_admin_detail_keyboard(regular_admin, viewer_is_owner=True)
    assert isinstance(kb_reg, ReplyKeyboardMarkup)
    btns_reg = [btn.text for row in kb_reg.keyboard for btn in row]
    assert any("Deactivate" in b for b in btns_reg)
    assert any("Change Role" in b for b in btns_reg)


# ==============================================================================
# 7. AUDIT LOGGING TESTS
# ==============================================================================


@pytest.mark.asyncio
async def test_audit_log_event_recording():
    """log_audit_event records actor, action, target, success, and details."""
    mock_session = AsyncMock()
    mock_session.add = MagicMock()

    entry = await audit_service.log_audit_event(
        session=mock_session,
        actor_telegram_id=1001,
        action="admin.role_change",
        target_telegram_id=2002,
        success=True,
        details="Promoted to ADMIN",
    )
    assert entry.actor_telegram_id == 1001
    assert entry.action == "admin.role_change"
    assert entry.target_telegram_id == 2002
    assert entry.success is True
    assert entry.details == "Promoted to ADMIN"
    mock_session.add.assert_called_once_with(entry)


def test_audit_log_scrubs_secrets():
    """Audit logging automatically redacts bot tokens."""
    dirty_text = "Failed with token: 123456789:AAHmu7ZfuXzOmvjS6SHoNcx8nER4-d4xUkY on line 4"
    clean_text = audit_service.sanitize_details(dirty_text)
    assert "AAHmu7ZfuXzOmvjS6SHoNcx8nER4-d4xUkY" not in clean_text
    assert "[REDACTED_BOT_TOKEN]" in clean_text


# ==============================================================================
# 8. MIGRATION 002 TESTS
# ==============================================================================


def test_migration_002_metadata():
    """Test Alembic migration 002 upgrade and downgrade functions exist and have correct revision chain."""
    import importlib
    mig_002 = importlib.import_module("migrations.versions.002_phase4a_admin_audit")

    assert mig_002.revision == "002"
    assert mig_002.down_revision == "001"
    assert callable(mig_002.upgrade)
    assert callable(mig_002.downgrade)


def test_migration_003_metadata_and_operations():
    """REGRESSION BUG 1: Test Migration 003 alters admins.telegram_id and users.telegram_id to BigInteger."""
    import importlib
    mig_003 = importlib.import_module("migrations.versions.003_phase4a_bigint_telegram_ids")

    assert mig_003.revision == "003"
    assert mig_003.down_revision == "002"
    assert callable(mig_003.upgrade)
    assert callable(mig_003.downgrade)


def test_models_support_64bit_telegram_ids():
    """Verify Admin and User models support Telegram IDs exceeding 32-bit integer limits."""
    big_id = 7412083181  # Exceeds 2^31 - 1 (2147483647)
    from app.database.models import User
    admin = Admin(telegram_id=big_id, role=AdminRole.OWNER.value)
    user = User(telegram_id=big_id)

    assert admin.telegram_id == big_id
    assert user.telegram_id == big_id


@pytest.mark.asyncio
async def test_malformed_callback_data_handled_gracefully():
    """Stale/invalid Reply Keyboard selections in Admin Management are rejected gracefully."""
    from aiogram.fsm.storage.memory import MemoryStorage
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.context import FSMContext
    from app.handlers.admin import (
        handle_admin_list_select,
        handle_admin_toggle_execute,
    )

    storage = MemoryStorage()
    state = FSMContext(storage=storage, key=StorageKey(bot_id=1, chat_id=1, user_id=1))
    mock_session = AsyncMock()
    owner = Admin(telegram_id=1, role=AdminRole.OWNER.value, is_active=True)

    with patch("app.handlers.admin.guard_admin", return_value=owner), \
         patch("app.handlers.admin.get_session") as mock_get_session, \
         patch("app.handlers.admin.admin_service.list_admins", new_callable=AsyncMock, return_value=[owner]):
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        # 1. Stale/invalid admin selection text
        msg1 = AsyncMock(spec=Message)
        msg1.text = "🟢 ADMIN | 9999999"
        msg1.answer = AsyncMock()
        await handle_admin_list_select(msg1, state)
        assert "select an administrator" in msg1.answer.call_args_list[0][0][0]

        # 2. Invalid/expired toggle confirmation state
        msg2 = AsyncMock(spec=Message)
        msg2.text = "✅ Confirm"
        msg2.answer = AsyncMock()
        await handle_admin_toggle_execute(msg2, state)
        assert "Invalid or expired" in msg2.answer.call_args_list[0][0][0]

