"""Admin dashboard and management handlers via Reply Keyboard (Phase 5D)."""

from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import Message
from sqlalchemy import select

from app.core.config import get_settings
from app.core.constants import AdminPermission, AdminRole
from app.core.guards import guard_admin
from app.core.logging import get_logger
from app.database.connection import get_session
from app.database.models.admin import Admin
from app.keyboards.admin_menu import (
    build_admin_button_map,
    get_admin_dashboard_keyboard,
    get_admin_detail_keyboard,
    get_admin_list_keyboard,
    get_admin_management_keyboard,
    get_audit_logs_keyboard,
    get_back_to_dashboard_keyboard,
    get_confirm_action_keyboard,
    get_movie_management_keyboard,
    get_role_select_keyboard,
)
from app.keyboards.main_menu import get_main_menu_keyboard
from app.services import admin_service, audit_service
from app.states.admin import AdminMgmtStates
from app.states.catalogue import CatalogueStates

logger = get_logger(__name__)
router = Router(name="admin")

ADMIN_LIST_PAGE_SIZE = 8


# ==============================================================================
# Admin Dashboard Entrypoints
# ==============================================================================


@router.message(
    Command("admin"),
    StateFilter(
        None,
        CatalogueStates.MAIN_MENU,
        CatalogueStates.BROWSING_YEAR,
        CatalogueStates.BROWSING_MOVIES,
        CatalogueStates.HOW_TO_DOWNLOAD,
    ),
)
@router.message(
    F.text == "🔐 Admin Panel",
    StateFilter(
        None,
        CatalogueStates.MAIN_MENU,
        CatalogueStates.BROWSING_YEAR,
        CatalogueStates.BROWSING_MOVIES,
        CatalogueStates.HOW_TO_DOWNLOAD,
    ),
)
@router.message(
    F.text == "🏠 ADMIN DASHBOARD",
    StateFilter(None, CatalogueStates.MAIN_MENU, AdminMgmtStates),
)
@router.message(
    F.text == "🏠 Admin Dashboard",
    StateFilter(None, CatalogueStates.MAIN_MENU, AdminMgmtStates),
)
@router.message(
    F.text == "🔙 Back to Admin Dashboard",
    StateFilter(None, CatalogueStates.MAIN_MENU, AdminMgmtStates),
)
async def show_admin_panel(message: Message, state: FSMContext) -> None:
    """Entrypoint to admin panel via command or Reply Keyboard button."""
    async with get_session() as session:
        admin = await guard_admin(message, session)
        if admin is None:
            return
        await state.clear()

        await audit_service.log_audit_event(
            session=session,
            actor_telegram_id=admin.telegram_id,
            action="admin.access",
            success=True,
            details=f"Accessed admin dashboard with role {admin.role}",
        )
        await session.commit()

        role_display = admin.role.replace("_", " ").title()
        welcome_text = (
            "🔐 <b>Admin Control Panel</b>\n\n"
            f"👤 <b>Identity:</b> <code>{admin.telegram_id}</code>\n"
            f"🛡️ <b>Role:</b> <b>{role_display}</b>\n"
            f"🟢 <b>Status:</b> Active\n\n"
            "Select an administrative action below:"
        )

        await message.answer(
            welcome_text,
            reply_markup=get_admin_dashboard_keyboard(admin),
        )


@router.message(F.text == "🏠 User Menu", StateFilter(None, CatalogueStates.MAIN_MENU, AdminMgmtStates))
async def handle_user_menu(message: Message, state: FSMContext) -> None:
    """Return to user main menu from admin panel."""
    await state.clear()
    await state.set_state(CatalogueStates.MAIN_MENU)
    async with get_session() as session:
        is_adm = False
        if message.from_user:
            is_adm = await admin_service.is_admin(session, message.from_user.id)
        await message.answer(
            "🏠 <b>Main Menu</b>\n\nChoose an option below:",
            reply_markup=get_main_menu_keyboard(is_admin=is_adm),
        )


@router.message(
    F.text.in_({"📂 Movie Management", "🎬 Movie Management"}),
    StateFilter(None, CatalogueStates.MAIN_MENU),
)
async def handle_movie_management_menu(message: Message, state: FSMContext) -> None:
    """Display standardized Movie Management Reply Keyboard."""
    await state.clear()
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        text = (
            "📂 <b>Movie Management</b>\n\n"
            "Select an operation below:\n"
            "• 🎬 <b>Add Movie</b> — Add a new movie to the catalogue\n"
            "• ✏️ <b>Edit Movie</b> — Modify title, year, category, or links\n"
            "• 🗑 <b>Delete Movie</b> — Soft delete a movie from the catalogue"
        )
        await message.answer(
            text,
            reply_markup=get_movie_management_keyboard(admin),
        )


@router.message(F.text == "👥 Admin Management", StateFilter(None, CatalogueStates.MAIN_MENU))
@router.message(
    F.text == "🔙 Back to Admin Management", StateFilter(None, CatalogueStates.MAIN_MENU, AdminMgmtStates)
)
async def handle_admin_management_menu(message: Message, state: FSMContext) -> None:
    """Open administrator management menu (OWNER only)."""
    await state.clear()
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.ADMINS_MANAGE
        )
        if admin is None:
            return

        await state.set_state(AdminMgmtStates.menu)
        text = (
            "👥 <b>Administrator Management</b>\n\n"
            "As OWNER, you can:\n"
            "• View all active and inactive administrators\n"
            "• Deactivate or reactivate admin accounts\n"
            "• Modify administrator roles\n"
            "• View audit logs and system settings"
        )
        await message.answer(
            text,
            reply_markup=get_admin_management_keyboard(),
        )


@router.message(F.text == "📊 Statistics", StateFilter(None, CatalogueStates.MAIN_MENU))
async def handle_admin_stats_menu(message: Message, state: FSMContext) -> None:
    """Display real-time catalogue and system statistics."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.STATS_VIEW
        )
        if admin is None:
            return

        stats = await admin_service.get_catalogue_stats(session)
        text = (
            "📊 <b>Catalogue & System Statistics</b>\n\n"
            f"🎬 <b>Total Movies:</b> {stats['total_movies']}\n"
            f"🟢 <b>Active Movies:</b> {stats['active_movies']}\n"
            f"📁 <b>Categories:</b> {stats['categories']}\n"
            f"👥 <b>Registered Users:</b> {stats['users']}\n"
            f"🛡️ <b>Active Administrators:</b> {stats['active_admins']}\n\n"
            "<i>All catalogue data is backed by MongoDB.</i>"
        )
        await message.answer(
            text,
            reply_markup=get_admin_dashboard_keyboard(admin),
        )


@router.message(F.text == "📥 Pending Uploads", StateFilter(None, CatalogueStates.MAIN_MENU))
async def handle_pending_uploads_view(message: Message, state: FSMContext) -> None:
    """Stage 2 inspection of recently detected storage-channel uploads and matching results."""
    import json
    from app.core.constants import MatchingStatus
    from app.database.models.movie import Movie

    from app.services import pending_approval_service
    from app.keyboards.admin_menu import get_pending_group_selection_keyboard
    from app.states.pending_upload import PendingApprovalStates

    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        from app.services import pending_upload_service

        items = await pending_upload_service.get_recent_pending_uploads(session, limit=10)
        counts = await pending_upload_service.get_pending_upload_counts(session)
        group_counts = await pending_upload_service.get_group_file_counts(session)
        pending_groups = await pending_approval_service.get_pending_approval_groups(
            session, limit=10
        )

        matched_ids = {i.matched_movie_id for i in items if i.matched_movie_id}
        matched_movies: dict[int, Movie] = {}
        if matched_ids:
            m_stmt = select(Movie).where(Movie.id.in_(matched_ids))
            for mv in (await session.execute(m_stmt)).scalars().all():
                matched_movies[mv.id] = mv

    if not items:
        text = (
            "📥 <b>Pending Uploads</b>\n\n"
            "No channel uploads have been detected yet.\n"
            "<i>Configure MOVIE_UPLOAD_CHANNEL_ID and upload a video or document to that channel.</i>"
        )
    else:
        total = sum(counts.values())
        lines = [f"📥 <b>Pending Uploads</b> (Showing {len(items)} of {total})\n"]
        for item in items:
            name = html.escape(item.file_name or f"Msg #{item.message_id}")
            det_title = html.escape(item.detected_title or "Unknown")
            det_year = str(item.detected_year) if item.detected_year else "Unknown"
            grp_count = group_counts.get(item.group_key or "", 1)

            m_status = item.matching_status or item.status
            if m_status == MatchingStatus.MATCHED.value:
                mv = matched_movies.get(item.matched_movie_id or 0)
                mv_label = (
                    f"{html.escape(mv.title)} ({mv.release_year})"
                    if mv and mv.release_year
                    else (html.escape(mv.title) if mv else f"Movie #{item.matched_movie_id}")
                )
                status_block = f"✅ <b>EXISTING MOVIE FOUND</b>\n   Matched Movie: {mv_label}"
            elif m_status == MatchingStatus.REVIEW_REQUIRED.value:
                cand_lines = []
                if item.candidate_matches:
                    try:
                        cands = json.loads(item.candidate_matches)
                        for c in cands[:3]:
                            c_yr = f" ({c['release_year']})" if c.get("release_year") else ""
                            cand_lines.append(f"   • {html.escape(str(c['title']))}{c_yr}")
                    except Exception:
                        pass
                c_text = "\n" + "\n".join(cand_lines) if cand_lines else ""
                status_block = f"⚠️ <b>REVIEW REQUIRED</b>{c_text}"
            else:
                status_block = "🆕 <b>NEW MOVIE</b>"

            block = (
                f"🎬 <code>{name}</code>\n"
                f"   Detected: <b>{det_title}</b> ({det_year}) | Group files: {grp_count}\n"
                f"   {status_block}"
            )
            candidate_text = "\n\n".join([*lines, block])
            if len(candidate_text) > 3900:
                lines.append("<i>...more pending uploads truncated.</i>")
                break
            lines.append(block)
        text = "\n\n".join(lines)

    if pending_groups:
        group_labels: list[str] = []
        group_map: dict[str, str] = {}
        for idx, grp in enumerate(pending_groups, 1):
            yr = f" ({grp.detected_year})" if grp.detected_year else ""
            lbl = f"📁 {idx}. {grp.display_title}{yr} [{grp.file_count}]"
            group_labels.append(lbl)
            group_map[lbl] = grp.group_token
        await state.update_data(pending_group_map=group_map)
        await state.set_state(PendingApprovalStates.selecting_group)
        reply_kb = get_pending_group_selection_keyboard(group_labels)
    else:
        reply_kb = get_admin_dashboard_keyboard(admin)

    await message.answer(
        text,
        reply_markup=reply_kb,
    )


@router.message(F.text == "🔙 BACK", StateFilter(None, CatalogueStates.MAIN_MENU))
async def handle_admin_idle_back(message: Message, state: FSMContext) -> None:
    """Handle BACK button at admin dashboard or idle admin state."""
    async with get_session() as session:
        admin = await guard_admin(message, session)
        if admin is None:
            return
        await message.answer(
            "🔐 You are at the Admin Control Panel:",
            reply_markup=get_admin_dashboard_keyboard(admin),
        )


# ==============================================================================
# Admin Management Menu & Sub-Workflows (Phase 5D Reply Keyboard)
# ==============================================================================


async def show_admin_list(message: Message, state: FSMContext, page: int = 1) -> None:
    """Display paginated administrator list via Reply Keyboard."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.ADMINS_MANAGE
        )
        if admin is None:
            return

        admins = await admin_service.list_admins(session, include_inactive=True)
        total_pages = max(1, (len(admins) + ADMIN_LIST_PAGE_SIZE - 1) // ADMIN_LIST_PAGE_SIZE)
        page = max(1, min(page, total_pages))
        start = (page - 1) * ADMIN_LIST_PAGE_SIZE
        page_admins = admins[start : start + ADMIN_LIST_PAGE_SIZE]
        _, displayed_admins = build_admin_button_map(page_admins)

        await state.set_state(AdminMgmtStates.listing)
        await state.update_data(
            admin_list_page=page,
            displayed_admins=displayed_admins,
        )

        text = (
            f"📋 <b>Registered Administrators</b> (Page {page}/{total_pages})\n\n"
            "Select an administrator to view details or manage permissions:"
        )
        await message.answer(
            text,
            reply_markup=get_admin_list_keyboard(
                admins, page=page, page_size=ADMIN_LIST_PAGE_SIZE
            ),
        )


async def show_admin_detail(
    message: Message, state: FSMContext, target: Admin, viewer: Admin
) -> None:
    """Display administrator profile with Reply Keyboard management actions."""
    await state.set_state(AdminMgmtStates.viewing)
    await state.update_data(target_admin_id=target.id)

    status_text = "Active 🟢" if target.is_active else "Deactivated 🔴"
    created_str = (
        target.created_at.strftime("%Y-%m-%d %H:%M UTC")
        if target.created_at
        else "Unknown"
    )
    username_display = html.escape(target.username) if target.username else "N/A"
    text = (
        f"👤 <b>Administrator Profile</b>\n\n"
        f"• <b>Database ID:</b> <code>{target.id}</code>\n"
        f"• <b>Telegram ID:</b> <code>{target.telegram_id}</code>\n"
        f"• <b>Username:</b> @{username_display}\n"
        f"• <b>Role:</b> <code>{html.escape(target.role)}</code>\n"
        f"• <b>Status:</b> {status_text}\n"
        f"• <b>Created:</b> {created_str}\n"
    )
    await message.answer(
        text,
        reply_markup=get_admin_detail_keyboard(
            target, viewer_is_owner=viewer.is_owner()
        ),
    )


async def show_admin_settings(message: Message, state: FSMContext) -> None:
    """Display bot configuration parameters (OWNER only)."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.SETTINGS_MANAGE
        )
        if admin is None:
            return

        await state.set_state(AdminMgmtStates.viewing_settings)
        settings = get_settings()
        owner_status = "Initialized 🟢" if settings.owner_telegram_id else "Pending ⚠️"
        text = (
            "⚙️ <b>Bot System Configuration</b>\n\n"
            f"• <b>Environment:</b> <code>{html.escape(str(settings.ENVIRONMENT))}</code>\n"
            f"• <b>Log Level:</b> <code>{html.escape(str(settings.LOG_LEVEL))}</code>\n"
            f"• <b>Catalogue Page Size:</b> <code>{settings.CATALOGUE_PAGE_SIZE}</code>\n"
            f"• <b>Movies Per Row:</b> <code>{settings.MOVIES_PER_ROW}</code>\n"
            f"• <b>Search Bot URL:</b> <code>{html.escape(str(settings.DEFAULT_SEARCH_BOT_URL))}</code>\n"
            f"• <b>Owner Initialized:</b> {owner_status}\n\n"
            "<i>Secrets and tokens are strictly hidden for security.</i>"
        )
        await message.answer(text, reply_markup=get_back_to_dashboard_keyboard())


async def show_audit_logs(message: Message, state: FSMContext, offset: int = 0) -> None:
    """Display paginated audit logs via Reply Keyboard."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.AUDIT_VIEW
        )
        if admin is None:
            return

        offset = max(0, offset)
        limit = 5
        logs = await audit_service.get_recent_audit_logs(
            session, limit=limit, offset=offset
        )
        total_count = await audit_service.get_audit_log_count(session)

        await state.set_state(AdminMgmtStates.viewing_logs)
        await state.update_data(audit_logs_offset=offset)

        lines = [
            f"📜 <b>Audit Trail Logs</b> ({min(offset + 1, total_count)}-"
            f"{min(offset + len(logs), total_count)} of {total_count})\n"
        ]

        if not logs:
            lines.append("<i>No audit log entries found.</i>")
        else:
            for item in logs:
                icon = "✅" if item.success else "⚠️"
                time_str = item.created_at.strftime("%Y-%m-%d %H:%M")
                target_str = (
                    f" ➔ <code>{item.target_telegram_id}</code>"
                    if item.target_telegram_id
                    else ""
                )
                raw_details = item.details or "N/A"
                if len(raw_details) > 400:
                    raw_details = raw_details[:397] + "..."
                details_safe = html.escape(raw_details)
                entry = (
                    f"{icon} <b>[{time_str}]</b> <code>{html.escape(item.action)}</code>\n"
                    f"   Actor: <code>{item.actor_telegram_id}</code>{target_str}\n"
                    f"   Details: <i>{details_safe}</i>"
                )
                if len("\n\n".join([*lines, entry])) > 3950:
                    lines.append("<i>...remaining entries truncated.</i>")
                    break
                lines.append(entry)

        text = "\n\n".join(lines)
        has_prev = offset > 0
        has_next = (offset + limit) < total_count

        await message.answer(
            text,
            reply_markup=get_audit_logs_keyboard(
                has_prev=has_prev, has_next=has_next
            ),
        )


@router.message(AdminMgmtStates.menu, F.text == "📋 Admin List")
async def handle_mgmt_admin_list(message: Message, state: FSMContext) -> None:
    await show_admin_list(message, state, page=1)


@router.message(AdminMgmtStates.menu, F.text == "📜 Audit Logs")
async def handle_mgmt_audit_logs(message: Message, state: FSMContext) -> None:
    await show_audit_logs(message, state, offset=0)


@router.message(AdminMgmtStates.menu, F.text == "⚙️ Settings")
async def handle_mgmt_settings(message: Message, state: FSMContext) -> None:
    await show_admin_settings(message, state)


@router.message(AdminMgmtStates.menu, F.text.in_({"🔙 BACK", "⬅️ Go Back", "🔙 Back to Admin Dashboard"}))
async def handle_mgmt_back(message: Message, state: FSMContext) -> None:
    await show_admin_panel(message, state)


# --- Admin List State Handlers ---


@router.message(
    AdminMgmtStates.listing, F.text.in_({"⬅️ Previous Page", "➡️ Next Page"})
)
async def handle_admin_list_pagination(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    page = data.get("admin_list_page", 1)
    target_page = max(1, page - 1) if message.text == "⬅️ Previous Page" else page + 1
    await show_admin_list(message, state, page=target_page)


@router.message(AdminMgmtStates.listing, F.text.in_({"🔙 BACK", "⬅️ Go Back", "🔙 Back to Admin Management"}))
async def handle_admin_list_back(message: Message, state: FSMContext) -> None:
    await handle_admin_management_menu(message, state)


@router.message(AdminMgmtStates.listing, F.text)
async def handle_admin_list_select(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    data = await state.get_data()
    displayed = data.get("displayed_admins") or {}
    target_id = displayed.get(text)

    if target_id is None:
        await message.answer("⚠️ Please select an administrator from the menu buttons below.")
        await show_admin_list(message, state, page=data.get("admin_list_page", 1))
        return

    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.ADMINS_MANAGE
        )
        if admin is None:
            return

        stmt = select(Admin).where(Admin.id == target_id)
        target = (await session.execute(stmt)).scalar_one_or_none()
        if target is None:
            await message.answer("⚠️ Administrator not found.")
            await show_admin_list(message, state, page=1)
            return

        await show_admin_detail(message, state, target, admin)


# --- Admin Detail State Handlers ---


@router.message(
    AdminMgmtStates.viewing, F.text.in_({"📋 Back to Admin List", "🔙 BACK", "⬅️ Go Back"})
)
async def handle_admin_detail_back_to_list(message: Message, state: FSMContext) -> None:
    await show_admin_list(message, state, page=1)


@router.message(
    AdminMgmtStates.viewing,
    F.text.in_({"🔴 Deactivate Admin", "🟢 Reactivate Admin"}),
)
async def handle_admin_toggle_prompt(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    target_id = data.get("target_admin_id")
    if not target_id:
        await show_admin_list(message, state, page=1)
        return

    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.ADMINS_MANAGE
        )
        if admin is None:
            return

        stmt = select(Admin).where(Admin.id == target_id)
        target = (await session.execute(stmt)).scalar_one_or_none()
        if target is None:
            await message.answer("⚠️ Administrator not found.")
            await show_admin_list(message, state, page=1)
            return

        if target.role == AdminRole.OWNER.value:
            await message.answer("🛡️ The OWNER account cannot be modified.")
            return

        action = "deactivate" if message.text == "🔴 Deactivate Admin" else "reactivate"
        await state.set_state(AdminMgmtStates.confirming_toggle)
        await state.update_data(toggle_action=action, target_admin_id=target.id)

        username_display = html.escape(target.username) if target.username else "N/A"
        confirm_text = (
            f"⚠️ <b>Confirm Action: {action.upper()}</b>\n\n"
            f"Are you sure you want to <b>{action}</b> administrator "
            f"<code>{target.telegram_id}</code> (@{username_display})?"
        )
        await message.answer(
            confirm_text,
            reply_markup=get_confirm_action_keyboard(action, target.id),
        )


@router.message(AdminMgmtStates.viewing, F.text == "🔄 Change Role")
async def handle_admin_role_prompt(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    target_id = data.get("target_admin_id")
    if not target_id:
        await show_admin_list(message, state, page=1)
        return

    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.ADMINS_MANAGE
        )
        if admin is None:
            return

        stmt = select(Admin).where(Admin.id == target_id)
        target = (await session.execute(stmt)).scalar_one_or_none()
        if target is None:
            await message.answer("⚠️ Administrator not found.")
            await show_admin_list(message, state, page=1)
            return

        if target.role == AdminRole.OWNER.value:
            await message.answer("🛡️ The OWNER role cannot be modified.")
            return

        await state.set_state(AdminMgmtStates.changing_role)
        text = (
            f"🔄 <b>Change Role for Admin {target.telegram_id}</b>\n\n"
            f"Current Role: <code>{html.escape(target.role)}</code>\n\n"
            "Select new role:"
        )
        await message.answer(text, reply_markup=get_role_select_keyboard(target.id))


# --- Confirm Toggle State Handlers ---


@router.message(
    AdminMgmtStates.confirming_toggle, F.text.in_({"❌ CANCEL", "❌ Cancel", "🔙 BACK"})
)
async def handle_admin_toggle_cancel(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    target_id = data.get("target_admin_id")
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.ADMINS_MANAGE
        )
        if admin is None:
            return
        if target_id:
            stmt = select(Admin).where(Admin.id == target_id)
            target = (await session.execute(stmt)).scalar_one_or_none()
            if target:
                await show_admin_detail(message, state, target, admin)
                return
    await show_admin_list(message, state, page=1)


@router.message(AdminMgmtStates.confirming_toggle, F.text == "✅ Confirm")
async def handle_admin_toggle_execute(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    action = data.get("toggle_action")
    target_id = data.get("target_admin_id")

    if action not in ("deactivate", "reactivate") or not target_id:
        await message.answer("⚠️ Invalid or expired confirmation state.")
        await show_admin_list(message, state, page=1)
        return

    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.ADMINS_MANAGE
        )
        if admin is None:
            return

        stmt = select(Admin).where(Admin.id == target_id)
        target = (await session.execute(stmt)).scalar_one_or_none()
        if target is None:
            await message.answer("⚠️ Administrator not found.")
            await show_admin_list(message, state, page=1)
            return

        if action == "deactivate":
            _, msg = await admin_service.deactivate_admin(
                session,
                actor_telegram_id=admin.telegram_id,
                target_telegram_id=target.telegram_id,
            )
        else:
            _, msg = await admin_service.reactivate_admin(
                session,
                actor_telegram_id=admin.telegram_id,
                target_telegram_id=target.telegram_id,
            )

        await session.commit()
        refreshed = await admin_service.get_admin(
            session, target.telegram_id, include_inactive=True
        )
        await message.answer(msg)
        await show_admin_detail(message, state, refreshed or target, admin)


# --- Change Role State Handlers ---


@router.message(
    AdminMgmtStates.changing_role, F.text.in_({"❌ CANCEL", "❌ Cancel", "🔙 BACK"})
)
async def handle_admin_role_cancel(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    target_id = data.get("target_admin_id")
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.ADMINS_MANAGE
        )
        if admin is None:
            return
        if target_id:
            stmt = select(Admin).where(Admin.id == target_id)
            target = (await session.execute(stmt)).scalar_one_or_none()
            if target:
                await show_admin_detail(message, state, target, admin)
                return
    await show_admin_list(message, state, page=1)


@router.message(
    AdminMgmtStates.changing_role,
    F.text.in_({AdminRole.ADMIN.value, AdminRole.CONTENT_ADMIN.value}),
)
async def handle_admin_role_execute(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    target_id = data.get("target_admin_id")
    new_role = (message.text or "").strip()

    if not target_id:
        await show_admin_list(message, state, page=1)
        return

    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.ADMINS_MANAGE
        )
        if admin is None:
            return

        stmt = select(Admin).where(Admin.id == target_id)
        target = (await session.execute(stmt)).scalar_one_or_none()
        if target is None:
            await message.answer("⚠️ Administrator not found.")
            await show_admin_list(message, state, page=1)
            return

        _, msg = await admin_service.change_admin_role(
            session,
            actor_telegram_id=admin.telegram_id,
            target_telegram_id=target.telegram_id,
            new_role=new_role,
        )
        await session.commit()
        refreshed = await admin_service.get_admin(
            session, target.telegram_id, include_inactive=True
        )
        await message.answer(msg)
        await show_admin_detail(message, state, refreshed or target, admin)


# --- Audit Logs & Settings Navigation Handlers ---


@router.message(
    AdminMgmtStates.viewing_logs, F.text.in_({"⬅️ Newer", "Older ➡️"})
)
async def handle_audit_logs_pagination(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    offset = data.get("audit_logs_offset", 0)
    limit = 5
    new_offset = max(0, offset - limit) if message.text == "⬅️ Newer" else offset + limit
    await show_audit_logs(message, state, offset=new_offset)


@router.message(
    StateFilter(AdminMgmtStates.viewing_logs, AdminMgmtStates.viewing_settings),
    F.text.in_({"🔙 BACK", "⬅️ Go Back", "🔙 Back to Admin Management"}),
)
async def handle_mgmt_subview_back(message: Message, state: FSMContext) -> None:
    await handle_admin_management_menu(message, state)
