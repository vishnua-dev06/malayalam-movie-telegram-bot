"""Stage 3 Admin Approval & Movie Publishing Handlers (Reply Keyboard Only)."""

from __future__ import annotations

import html
from typing import Any

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import Message
from sqlalchemy import select

from app.core.constants import AdminPermission, MatchingStatus
from app.core.logging import get_logger
from app.database.connection import get_session
from app.database.models import Movie
from app.handlers.admin import guard_admin
from app.keyboards.admin_menu import (
    get_admin_dashboard_keyboard,
    get_approval_category_keyboard,
    get_approval_input_cancel_keyboard,
    get_candidate_movie_keyboard,
    get_confirm_candidate_association_keyboard,
    get_confirm_movie_name_keyboard,
    get_confirm_release_year_keyboard,
    get_duplicate_movie_decision_keyboard,
    get_existing_movie_action_keyboard,
    get_movie_review_publish_keyboard,
    get_new_movie_action_keyboard,
    get_pending_group_selection_keyboard,
    get_reject_confirmation_keyboard,
    get_review_required_action_keyboard,
)
from app.services import catalogue_service, pending_approval_service
from app.services.pending_approval_service import PendingUploadGroupSummary
from app.states.admin import AdminMgmtStates
from app.states.catalogue import CatalogueStates
from app.states.movie import MovieAddStates
from app.states.pending_upload import PendingApprovalStates
from app.utils.validators import is_valid_release_year

_PENDING_APPROVAL_ENTRY_STATES = StateFilter(
    None,
    PendingApprovalStates,
    CatalogueStates.MAIN_MENU,
    CatalogueStates.BROWSING_YEAR,
    CatalogueStates.BROWSING_MOVIES,
    CatalogueStates.HOW_TO_DOWNLOAD,
    AdminMgmtStates,
    MovieAddStates.waiting_for_files,
)

logger = get_logger(__name__)
router = Router(name="admin_pending_approval")


def _format_group_decision_prompt(
    group: PendingUploadGroupSummary,
    matched_movie: Movie | None = None,
) -> tuple[str, Any]:
    """Render the Workflow A/B/C decision screen and ReplyKeyboardMarkup for a pending group."""
    title = html.escape(group.detected_title or group.display_title or "Unknown")
    year_str = str(group.detected_year) if group.detected_year else "Unknown"
    count = group.file_count

    if group.matching_status == MatchingStatus.MATCHED.value and matched_movie is not None:
        mv_name = html.escape(matched_movie.title)
        text = (
            "🎬 <b>MOVIE DETECTED</b>\n\n"
            f"<b>Detected title:</b> {title}\n"
            f"<b>Year:</b> {year_str}\n"
            "<b>Status:</b> EXISTING MOVIE FOUND\n"
            f"<b>Matched movie:</b> {mv_name}\n"
            f"<b>Files received:</b> {count}"
        )
        return text, get_existing_movie_action_keyboard()

    if group.matching_status == MatchingStatus.REVIEW_REQUIRED.value:
        lines = [
            "⚠️ <b>MOVIE NEEDS REVIEW</b>\n",
            f"<b>Detected title:</b> {title}\n",
            "<b>Possible matches:</b>",
        ]
        if group.candidate_matches:
            for idx, cand in enumerate(group.candidate_matches[:5], 1):
                c_title = html.escape(str(cand.get("title") or "Unknown"))
                c_year = cand.get("release_year") or "Unknown"
                lines.append(f"{idx}. {c_title} — {c_year}")
        else:
            lines.append("1. No exact match (ambiguous or missing title)")
        return "\n".join(lines), get_review_required_action_keyboard()

    quality_str = html.escape(group.detected_quality or "Unknown")
    lang_str = html.escape(group.detected_language or "Unknown")
    text = (
        "🆕 <b>NEW MOVIE DETECTED</b>\n\n"
        f"<b>Detected title:</b> {title}\n"
        f"<b>Detected year:</b> {year_str}\n"
        f"<b>Quality:</b> {quality_str}\n"
        f"<b>Language:</b> {lang_str}\n"
        f"<b>Files received:</b> {count}"
    )
    return text, get_new_movie_action_keyboard()


async def _get_selected_pending_group(
    session: Any,
    state: FSMContext,
) -> tuple[PendingUploadGroupSummary | None, bool]:
    """Return ``(group, had_token_in_state)`` strictly from FSM state; never guesses latest."""
    data = await state.get_data()
    token = data.get("pending_group_token")
    if not token:
        return None, False

    groups = await pending_approval_service.get_pending_approval_groups(session, limit=25)
    for grp in groups:
        if grp.group_token == token:
            return grp, True

    await state.clear()
    return None, True


def _normalize_btn_text(text: str | None) -> str:
    if not text:
        return ""
    return " ".join(text.strip().split())


def _is_add_movie_action(text: str | None) -> bool:
    norm = _normalize_btn_text(text)
    return norm in {
        "✅ Add Movie",
        "➕ Add as New Movie",
        "✏️ Edit Movie Details",
    }


def _is_confirm_existing_action(text: str | None) -> bool:
    return _normalize_btn_text(text) == "✅ Confirm Existing Movie"


def _is_review_movie_action(text: str | None) -> bool:
    return _normalize_btn_text(text) == "🔍 Review Movie"


def _is_select_existing_action(text: str | None) -> bool:
    return _normalize_btn_text(text) == "🔍 Select Existing Movie"


def _is_reject_upload_action(text: str | None) -> bool:
    return _normalize_btn_text(text) == "❌ Reject Upload"


_ACTION_VERBS: dict[str, str] = {
    "✅ Confirm Existing Movie": "confirm as an existing movie",
    "Confirm Existing Movie": "confirm as an existing movie",
    "🔍 Review Movie": "review",
    "Review Movie": "review",
    "✅ Add Movie": "add as a new movie",
    "Add Movie": "add as a new movie",
    "✏️ Edit Movie Details": "edit details for",
    "Edit Movie Details": "edit details for",
    "➕ Add as New Movie": "add as a new movie",
    "Add as New Movie": "add as a new movie",
    "🔍 Select Existing Movie": "select an existing movie for",
    "Select Existing Movie": "select an existing movie for",
    "❌ Reject Upload": "reject",
    "Reject Upload": "reject",
}


async def _prompt_group_selection_for_action(
    message: Message,
    state: FSMContext,
    session: Any,
    admin: Any,
    requested_action: str,
    groups: list[PendingUploadGroupSummary] | None = None,
) -> None:
    """Ask the admin to explicitly select which pending group to act on."""
    if groups is None:
        groups = await pending_approval_service.get_pending_approval_groups(session, limit=15)
    if not groups:
        await state.clear()
        await message.answer(
            "ℹ️ No pending upload groups found (already processed or rejected).",
            reply_markup=get_admin_dashboard_keyboard(admin),
        )
        return

    group_labels: list[str] = []
    group_map: dict[str, str] = {}
    for idx, grp in enumerate(groups[:10], 1):
        yr = f" ({grp.detected_year})" if grp.detected_year else ""
        unit = "file" if grp.file_count == 1 else "files"
        lbl = f"📁 {idx}. {grp.display_title}{yr} [{grp.file_count} {unit}]"
        group_labels.append(lbl)
        group_map[lbl] = grp.group_token

    await state.update_data(
        pending_group_map=group_map,
        requested_action=requested_action,
    )
    await state.set_state(PendingApprovalStates.selecting_group)
    verb = _ACTION_VERBS.get(requested_action, "process")
    await message.answer(
        f"📂 Select which upload group you want to <b>{html.escape(verb)}</b>:",
        reply_markup=get_pending_group_selection_keyboard(
            group_labels, cancel_text="⬅️ Cancel"
        ),
    )


async def _execute_action_for_group(
    message: Message,
    state: FSMContext,
    session: Any,
    admin: Any,
    group: PendingUploadGroupSummary,
    action_text: str | None,
) -> None:
    """Execute a specific Stage 3 action strictly on the explicitly selected ``group``."""
    norm_action = _normalize_btn_text(action_text)
    user_id = message.from_user.id if message.from_user else (admin.telegram_id if admin else 0)
    logger.info(
        "Executing approval action on group: admin_id=%s action='%s' token=%s title='%s' file_count=%s",
        user_id,
        norm_action,
        group.group_token,
        group.display_title,
        group.file_count,
    )
    await state.update_data(pending_group_token=group.group_token, requested_action=None)

    if _is_confirm_existing_action(norm_action):
        if not group.matched_movie_id:
            matched_movie = None
            await state.set_state(PendingApprovalStates.awaiting_action)
            prompt_text, kb = _format_group_decision_prompt(group, matched_movie)
            await message.answer(
                "ℹ️ This group does not have a single matched movie. Please choose an action:\n\n"
                + prompt_text,
                reply_markup=kb,
            )
            return

        result = await pending_approval_service.approve_existing_movie_uploads(
            session=session,
            actor_telegram_id=user_id,
            group_token=group.group_token,
            target_movie_id=group.matched_movie_id,
        )
        await state.clear()
        if result.success:
            mv_title = html.escape(result.movie.title) if result.movie else "Movie"
            await message.answer(
                f"✅ <b>Existing Movie Confirmed</b>\n\n"
                f"<b>Movie:</b> {mv_title}\n"
                f"<b>Result:</b> {html.escape(result.message)}",
                reply_markup=get_admin_dashboard_keyboard(admin),
            )
        else:
            await message.answer(
                f"❌ {html.escape(result.message)}",
                reply_markup=get_admin_dashboard_keyboard(admin),
            )
        return

    if _is_review_movie_action(norm_action):
        matched_movie = (
            await session.get(Movie, group.matched_movie_id)
            if group.matched_movie_id
            else None
        )
        await state.set_state(PendingApprovalStates.awaiting_action)
        if matched_movie is not None:
            yr = f" ({matched_movie.release_year})" if matched_movie.release_year else ""
            file_list = "\n".join(
                f"• {html.escape(u.file_name or f'Msg #{u.message_id}')}"
                for u in group.uploads[:15]
            )
            await message.answer(
                f"🔍 <b>Movie Review</b>\n\n"
                f"<b>Matched Catalogue Movie:</b> {html.escape(matched_movie.title)}{yr}\n"
                f"<b>Pending Files ({group.file_count}):</b>\n{file_list}",
                reply_markup=get_existing_movie_action_keyboard(),
            )
        else:
            prompt_text, kb = _format_group_decision_prompt(group, None)
            await message.answer(prompt_text, reply_markup=kb)
        return

    if _is_add_movie_action(norm_action):
        await _start_new_movie_step1(message, state, group)
        return

    if _is_select_existing_action(norm_action):
        candidates = list(group.candidate_matches)
        if not candidates:
            active_movies = list(
                (
                    await session.execute(
                        select(Movie).where(Movie.is_active == True).order_by(Movie.id.desc()).limit(8)
                    )
                )
                .scalars()
                .all()
            )
            candidates = [
                {"id": m.id, "title": m.title, "release_year": m.release_year}
                for m in active_movies
            ]

        if not candidates:
            await state.set_state(PendingApprovalStates.awaiting_action)
            await message.answer(
                "ℹ️ No candidate movies found in the catalogue. You can add this as a new movie.",
                reply_markup=get_review_required_action_keyboard(),
            )
            return

        cand_map: dict[str, dict[str, Any]] = {}
        for idx, cand in enumerate(candidates[:8], 1):
            c_title = str(cand.get("title") or "Movie")
            c_year = cand.get("release_year")
            label = f"🎬 {idx}. {c_title} ({c_year})" if c_year else f"🎬 {idx}. {c_title}"
            cand_map[label] = cand

        await state.update_data(
            pending_group_token=group.group_token,
            candidate_movie_map=cand_map,
        )
        await state.set_state(PendingApprovalStates.selecting_existing_movie)
        await message.answer(
            "🔍 <b>Select Existing Movie</b>\n\nChoose the matching movie from the list below:",
            reply_markup=get_candidate_movie_keyboard(candidates),
        )
        return

    if _is_reject_upload_action(norm_action):
        await state.set_state(PendingApprovalStates.confirming_rejection)
        await message.answer(
            f"⚠️ Are you sure you want to reject these uploads?\n\n"
            f"<b>Group:</b> {html.escape(group.display_title)}\n"
            f"<b>Files:</b> {group.file_count}",
            reply_markup=get_reject_confirmation_keyboard(),
        )
        return

    # Default: entered from Pending Uploads inspection menu without a preset action
    matched_movie = (
        await session.get(Movie, group.matched_movie_id)
        if group.matched_movie_id
        else None
    )
    await state.set_state(PendingApprovalStates.awaiting_action)
    prompt_text, kb = _format_group_decision_prompt(group, matched_movie)
    await message.answer(prompt_text, reply_markup=kb)


async def _cancel_to_dashboard(message: Message, state: FSMContext, admin: Any) -> None:
    await state.clear()
    await message.answer(
        "❌ Approval workflow cancelled. Returned to Admin Dashboard.",
        reply_markup=get_admin_dashboard_keyboard(admin),
    )


async def _start_new_movie_step1(
    message: Message,
    state: FSMContext,
    group: PendingUploadGroupSummary,
) -> None:
    detected_title = group.detected_title or group.display_title
    await state.update_data(
        pending_group_token=group.group_token,
        approval_title=detected_title,
        approval_year=group.detected_year,
        approval_category_id=None,
        approval_category_name=None,
    )
    await state.set_state(PendingApprovalStates.confirming_movie_name)
    await message.answer(
        f"📝 <b>Step 1 — Confirm Movie Name</b>\n\n"
        f"Detected movie title: <b>{html.escape(detected_title)}</b>\n\n"
        "Is this movie name correct?",
        reply_markup=get_confirm_movie_name_keyboard(),
    )


async def _prompt_step2_year(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    det_year = data.get("approval_year")
    year_display = str(det_year) if det_year else "Not detected"
    await state.set_state(PendingApprovalStates.confirming_release_year)
    await message.answer(
        f"📅 <b>Step 2 — Confirm Release Year</b>\n\n"
        f"Detected year: <b>{html.escape(year_display)}</b>",
        reply_markup=get_confirm_release_year_keyboard(),
    )


async def _prompt_step3_category(
    message: Message,
    state: FSMContext,
    session: Any,
) -> None:
    categories = await catalogue_service.get_active_categories(session)
    if not categories:
        await state.clear()
        await message.answer(
            "⚠️ No active categories found in the database. Cannot publish movie.",
        )
        return
    await state.update_data(
        approval_category_map={cat.name: {"id": cat.id, "name": cat.name} for cat in categories}
    )
    await state.set_state(PendingApprovalStates.selecting_category)
    await message.answer(
        "📂 <b>Step 3 — Select Movie Category</b>\n\n"
        "Please choose a category for this movie:",
        reply_markup=get_approval_category_keyboard(categories),
    )


async def _prompt_step4_review(
    message: Message,
    state: FSMContext,
    session: Any,
) -> None:
    data = await state.get_data()
    token = data.get("pending_group_token", "")
    title = data.get("approval_title") or "Unknown"
    year = data.get("approval_year")
    category_name = data.get("approval_category_name") or "Unknown"

    uploads = await pending_approval_service.get_uploads_for_group_token(
        session, token, only_pending=True
    )
    file_lines = []
    for idx, up in enumerate(uploads[:20], 1):
        fname = html.escape(up.file_name or f"Message #{up.message_id}")
        file_lines.append(f"- {fname}")
    if len(uploads) > 20:
        file_lines.append(f"- ...and {len(uploads) - 20} more")

    files_block = "\n".join(file_lines) if file_lines else "- (No pending files)"
    year_display = str(year) if year else "Skipped"

    await state.set_state(PendingApprovalStates.reviewing_movie)
    await message.answer(
        "📋 <b>MOVIE REVIEW</b>\n\n"
        f"<b>Title:</b> {html.escape(str(title))}\n"
        f"<b>Year:</b> {html.escape(year_display)}\n"
        f"<b>Category:</b> {html.escape(str(category_name))}\n\n"
        f"<b>Files:</b>\n{files_block}\n\n"
        f"<b>Total files:</b> {len(uploads)}\n\n"
        "Publish this movie to the catalogue?",
        reply_markup=get_movie_review_publish_keyboard(),
    )


# ==============================================================================
# Selecting a Pending Group from Pending Uploads Inspection
# ==============================================================================


@router.message(PendingApprovalStates.selecting_group)
async def handle_select_pending_group(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    async with get_session() as session:
        admin = await guard_admin(message, session, AdminPermission.MOVIES_MANAGE)
        if admin is None:
            await state.clear()
            return

        if text in {"🔙 Back to Admin Dashboard", "🏠 Admin Dashboard", "🏠 ADMIN DASHBOARD", "⬅️ Go Back", "⬅️ Cancel", "❌ Cancel"}:
            await _cancel_to_dashboard(message, state, admin)
            return

        data = await state.get_data()
        group_map: dict[str, str] = data.get("pending_group_map", {})
        requested_action: str | None = data.get("requested_action")
        token = group_map.get(text)
        if not token:
            await message.answer(
                "❌ Invalid selection. Please select one of the pending upload groups from the keyboard, or tap ⬅️ Cancel."
            )
            return

        groups = await pending_approval_service.get_pending_approval_groups(session, limit=25)
        target = next((g for g in groups if g.group_token == token), None)
        if target is None:
            await state.clear()
            await message.answer(
                "ℹ️ That upload group is no longer pending (already processed or rejected).",
                reply_markup=get_admin_dashboard_keyboard(admin),
            )
            return

        await _execute_action_for_group(
            message, state, session, admin, target, requested_action
        )


# ==============================================================================
# Workflow A / B / C Initial Action Handlers (require explicit group selection)
# ==============================================================================


async def _handle_initial_action(
    message: Message,
    state: FSMContext,
    action_text: str,
) -> None:
    user_id = message.from_user.id if message.from_user else 0
    current_state = await state.get_state()
    logger.info(
        "Initial approval action received: admin_id=%s action='%s' current_state=%s",
        user_id,
        action_text,
        current_state,
    )

    async with get_session() as session:
        admin = await guard_admin(message, session, AdminPermission.MOVIES_MANAGE)
        if admin is None:
            await state.clear()
            await message.answer(
                "⛔ Unauthorized: You do not have permission to manage movies or approve uploads.",
                reply_markup=get_admin_dashboard_keyboard(role="USER"),
            )
            return

        is_pending_approval_state = bool(
            current_state and current_state.startswith("PendingApprovalStates:")
        )

        group: PendingUploadGroupSummary | None = None
        if is_pending_approval_state:
            group, had_token = await _get_selected_pending_group(session, state)
            if had_token and group is None:
                await state.clear()
                await message.answer(
                    "ℹ️ Your previous approval workflow expired or that upload group is no longer pending (already processed or rejected). Please start again.",
                    reply_markup=get_admin_dashboard_keyboard(admin),
                )
                return
        else:
            if current_state is not None:
                logger.info(
                    "Admin %s interrupted active state '%s' with approval action '%s'; resetting for pending approval",
                    user_id,
                    current_state,
                    action_text,
                )
                await state.clear()

        if group is None:
            groups = await pending_approval_service.get_pending_approval_groups(session, limit=25)
            if not groups:
                await state.clear()
                await message.answer(
                    "ℹ️ No pending upload groups found (already processed or rejected).",
                    reply_markup=get_admin_dashboard_keyboard(admin),
                )
                return

            if len(groups) == 1:
                group = groups[0]
                logger.info(
                    "Single pending group resolved for '%s': group_token=%s title='%s' files=%s",
                    action_text,
                    group.group_token,
                    group.display_title,
                    group.file_count,
                )
            else:
                logger.info(
                    "Multiple (%s) pending groups found for '%s'; prompting explicit group selection",
                    len(groups),
                    action_text,
                )
                await _prompt_group_selection_for_action(
                    message, state, session, admin, action_text, groups=groups
                )
                return

        await _execute_action_for_group(
            message, state, session, admin, group, action_text
        )


@router.message(
    F.text.func(_is_confirm_existing_action),
    _PENDING_APPROVAL_ENTRY_STATES,
)
async def handle_confirm_existing_movie(message: Message, state: FSMContext) -> None:
    await _handle_initial_action(message, state, "✅ Confirm Existing Movie")


@router.message(
    F.text.func(_is_review_movie_action),
    _PENDING_APPROVAL_ENTRY_STATES,
)
async def handle_review_existing_movie(message: Message, state: FSMContext) -> None:
    await _handle_initial_action(message, state, "🔍 Review Movie")


@router.message(
    F.text.func(_is_add_movie_action),
    _PENDING_APPROVAL_ENTRY_STATES,
)
async def handle_start_add_new_movie(message: Message, state: FSMContext) -> None:
    norm_txt = _normalize_btn_text(message.text)
    canonical = (
        "➕ Add as New Movie"
        if "Add as New Movie" in norm_txt
        else ("✏️ Edit Movie Details" if "Edit Movie Details" in norm_txt else "✅ Add Movie")
    )
    await _handle_initial_action(message, state, canonical)


@router.message(
    F.text.func(_is_select_existing_action),
    _PENDING_APPROVAL_ENTRY_STATES,
)
async def handle_start_select_existing_movie(message: Message, state: FSMContext) -> None:
    await _handle_initial_action(message, state, "🔍 Select Existing Movie")


@router.message(
    F.text.func(_is_reject_upload_action),
    _PENDING_APPROVAL_ENTRY_STATES,
)
async def handle_start_reject_upload(message: Message, state: FSMContext) -> None:
    await _handle_initial_action(message, state, "❌ Reject Upload")


# ==============================================================================
# Step 1 — Confirm / Edit Movie Name
# ==============================================================================


@router.message(PendingApprovalStates.confirming_movie_name)
async def handle_confirm_movie_name(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    async with get_session() as session:
        admin = await guard_admin(message, session, AdminPermission.MOVIES_MANAGE)
        if admin is None:
            await state.clear()
            return

        if text in {"⬅️ Cancel", "❌ Cancel"}:
            await _cancel_to_dashboard(message, state, admin)
            return

    if text == "✅ Confirm Name":
        await _prompt_step2_year(message, state)
        return

    if text == "✏️ Enter Correct Name":
        await state.set_state(PendingApprovalStates.entering_movie_name)
        await message.answer(
            "✏️ Please send the correct movie title:",
            reply_markup=get_approval_input_cancel_keyboard(),
        )
        return

    await message.answer(
        "Please use the Reply Keyboard buttons: ✅ Confirm Name, ✏️ Enter Correct Name, or ⬅️ Cancel.",
        reply_markup=get_confirm_movie_name_keyboard(),
    )


@router.message(PendingApprovalStates.entering_movie_name)
async def handle_enter_movie_name(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    async with get_session() as session:
        admin = await guard_admin(message, session, AdminPermission.MOVIES_MANAGE)
        if admin is None:
            await state.clear()
            return

        if text in {"⬅️ Cancel", "❌ Cancel"}:
            await _cancel_to_dashboard(message, state, admin)
            return

    if not text or len(text) > 256:
        await message.answer(
            "❌ Invalid title. Please enter a non-empty movie title (up to 256 characters):",
            reply_markup=get_approval_input_cancel_keyboard(),
        )
        return

    await state.update_data(approval_title=text)
    await _prompt_step2_year(message, state)


# ==============================================================================
# Step 2 — Confirm / Edit / Skip Release Year
# ==============================================================================


@router.message(PendingApprovalStates.confirming_release_year)
async def handle_confirm_release_year(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    async with get_session() as session:
        admin = await guard_admin(message, session, AdminPermission.MOVIES_MANAGE)
        if admin is None:
            await state.clear()
            return

        if text in {"⬅️ Cancel", "❌ Cancel"}:
            await _cancel_to_dashboard(message, state, admin)
            return

        if text == "✅ Confirm Year":
            await _prompt_step3_category(message, state, session)
            return

        if text == "⏭ Skip Year":
            await state.update_data(approval_year=None)
            await _prompt_step3_category(message, state, session)
            return

        if text == "✏️ Enter Correct Year":
            await state.set_state(PendingApprovalStates.entering_release_year)
            await message.answer(
                "✏️ Please enter the 4-digit release year (1900–2100):",
                reply_markup=get_approval_input_cancel_keyboard(),
            )
            return

    await message.answer(
        "Please choose ✅ Confirm Year, ✏️ Enter Correct Year, ⏭ Skip Year, or ⬅️ Cancel.",
        reply_markup=get_confirm_release_year_keyboard(),
    )


@router.message(PendingApprovalStates.entering_release_year)
async def handle_enter_release_year(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    async with get_session() as session:
        admin = await guard_admin(message, session, AdminPermission.MOVIES_MANAGE)
        if admin is None:
            await state.clear()
            return

        if text in {"⬅️ Cancel", "❌ Cancel"}:
            await _cancel_to_dashboard(message, state, admin)
            return

        if not (text.isascii() and text.isdigit()) or not is_valid_release_year(int(text)):
            await message.answer(
                "❌ Invalid release year. Please enter a valid 4-digit year between 1900 and 2100:",
                reply_markup=get_approval_input_cancel_keyboard(),
            )
            return

        await state.update_data(approval_year=int(text))
        await _prompt_step3_category(message, state, session)


# ==============================================================================
# Step 3 — Select Movie Category
# ==============================================================================


@router.message(PendingApprovalStates.selecting_category)
async def handle_select_category(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    async with get_session() as session:
        admin = await guard_admin(message, session, AdminPermission.MOVIES_MANAGE)
        if admin is None:
            await state.clear()
            return

        if text in {"⬅️ Cancel", "❌ Cancel"}:
            await _cancel_to_dashboard(message, state, admin)
            return

        data = await state.get_data()
        cat_map: dict[str, dict[str, Any]] = data.get("approval_category_map", {})
        selected = cat_map.get(text)
        if not selected:
            categories = await catalogue_service.get_active_categories(session)
            await message.answer(
                "❌ Please select a valid category from the Reply Keyboard:",
                reply_markup=get_approval_category_keyboard(categories),
            )
            return

        await state.update_data(
            approval_category_id=selected["id"],
            approval_category_name=selected["name"],
        )
        await _prompt_step4_review(message, state, session)


# ==============================================================================
# Step 4 — Review & Publish Movie (with Duplicate Protection)
# ==============================================================================


@router.message(PendingApprovalStates.reviewing_movie)
async def handle_review_movie(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    async with get_session() as session:
        admin = await guard_admin(message, session, AdminPermission.MOVIES_MANAGE)
        if admin is None:
            await state.clear()
            return

        if text in {"❌ Cancel", "⬅️ Cancel"}:
            await _cancel_to_dashboard(message, state, admin)
            return

        data = await state.get_data()
        token = data.get("pending_group_token", "")

        if text == "✏️ Edit Details":
            groups = await pending_approval_service.get_pending_approval_groups(session, limit=25)
            grp = next((g for g in groups if g.group_token == token), None)
            if grp is None:
                await state.clear()
                await message.answer(
                    "ℹ️ This upload group is no longer pending.",
                    reply_markup=get_admin_dashboard_keyboard(admin),
                )
                return
            await _start_new_movie_step1(message, state, grp)
            return

        if text != "🚀 Publish Movie":
            await message.answer(
                "Please choose 🚀 Publish Movie, ✏️ Edit Details, or ❌ Cancel.",
                reply_markup=get_movie_review_publish_keyboard(),
            )
            return

        title = str(data.get("approval_title") or "").strip()
        release_year = data.get("approval_year")
        category_id = data.get("approval_category_id")
        category_name = str(data.get("approval_category_name") or "Unknown")

        if not category_id:
            await _prompt_step3_category(message, state, session)
            return

        try:
            result = await pending_approval_service.publish_new_movie_from_uploads(
                session=session,
                actor_telegram_id=message.from_user.id,
                group_token=token,
                title=title,
                release_year=release_year,
                category_id=int(category_id),
                force_duplicate_check=True,
            )
        except Exception as exc:
            logger.error(
                "Exception publishing movie (group_token=%s title='%s'): %s",
                token,
                title,
                exc,
                exc_info=True,
            )
            await message.answer(
                "❌ An error occurred while publishing. Your uploads were not discarded.",
                reply_markup=get_movie_review_publish_keyboard(),
            )
            return

    if result.duplicate_movie is not None:
        dup = result.duplicate_movie
        yr = f" ({dup.release_year})" if dup.release_year else ""
        await state.update_data(selected_existing_movie_id=dup.id)
        await state.set_state(PendingApprovalStates.confirming_existing_movie)
        await message.answer(
            "⚠️ <b>Duplicate Movie Detected</b>\n\n"
            f"A matching movie already exists in the catalogue:\n"
            f"<b>{html.escape(dup.title)}{yr}</b>\n\n"
            "Would you like to associate these pending uploads with the existing movie instead?",
            reply_markup=get_duplicate_movie_decision_keyboard(),
        )
        return

    if result.duplicate_candidates:
        candidates = [
            {"id": m.id, "title": m.title, "release_year": m.release_year}
            for m in result.duplicate_candidates[:8]
        ]
        cand_map: dict[str, dict[str, Any]] = {}
        for idx, cand in enumerate(candidates, 1):
            c_title = str(cand.get("title") or "Movie")
            c_year = cand.get("release_year")
            label = f"🎬 {idx}. {c_title} ({c_year})" if c_year else f"🎬 {idx}. {c_title}"
            cand_map[label] = cand

        await state.update_data(candidate_movie_map=cand_map)
        await state.set_state(PendingApprovalStates.selecting_existing_movie)
        await message.answer(
            "⚠️ <b>Multiple Matching Movies Found</b>\n\n"
            "Multiple active movies in the catalogue match this title without a year.\n"
            "Please select the intended existing movie to associate these uploads with, or tap ⬅️ Cancel:",
            reply_markup=get_candidate_movie_keyboard(candidates),
        )
        return

    await state.clear()
    if result.success:
        mv = result.movie
        final_title = html.escape(mv.title if mv else title)
        final_year = str(mv.release_year) if (mv and mv.release_year) else "N/A"
        file_count = result.attached_count or result.processed_count
        logger.info(
            "Successfully published movie from pending uploads: admin_id=%s movie_id=%s title='%s' files=%s",
            message.from_user.id if message.from_user else None,
            mv.id if mv else None,
            final_title,
            file_count,
        )
        await message.answer(
            "✅ <b>MOVIE SUCCESSFULLY ADDED</b>\n\n"
            f"<b>Movie:</b> {final_title}\n"
            f"<b>Year:</b> {html.escape(final_year)}\n"
            f"<b>Category:</b> {html.escape(category_name)}\n"
            f"<b>Files attached:</b> {file_count}",
            reply_markup=get_admin_dashboard_keyboard(admin),
        )
    else:
        await message.answer(
            f"❌ {html.escape(result.message)}",
            reply_markup=get_admin_dashboard_keyboard(admin),
        )


# ==============================================================================
# Workflow C — Candidate Selection & Confirmation (+ Duplicate Association)
# ==============================================================================


@router.message(PendingApprovalStates.selecting_existing_movie)
async def handle_select_candidate_movie(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    async with get_session() as session:
        admin = await guard_admin(message, session, AdminPermission.MOVIES_MANAGE)
        if admin is None:
            await state.clear()
            return

        if text in {"⬅️ Cancel", "❌ Cancel"}:
            await _cancel_to_dashboard(message, state, admin)
            return

        data = await state.get_data()
        cand_map: dict[str, dict[str, Any]] = data.get("candidate_movie_map", {})
        selected = cand_map.get(text)
        if not selected:
            await message.answer(
                "Please select a candidate movie from the Reply Keyboard, tap ➕ Add as New Movie, or ⬅️ Cancel."
            )
            return

        mv = await session.get(Movie, int(selected["id"]))
        if mv is None or not mv.is_active:
            await state.clear()
            await message.answer(
                "❌ Selected movie is no longer active.",
                reply_markup=get_admin_dashboard_keyboard(admin),
            )
            return

    yr = f" ({mv.release_year})" if mv.release_year else ""
    await state.update_data(selected_existing_movie_id=mv.id)
    await state.set_state(PendingApprovalStates.confirming_existing_movie)
    await message.answer(
        f"🔍 <b>Confirm Existing Movie Association</b>\n\n"
        f"Associate all pending uploads in this group with:\n"
        f"<b>{html.escape(mv.title)}{yr}</b>?",
        reply_markup=get_confirm_candidate_association_keyboard(),
    )


@router.message(PendingApprovalStates.confirming_existing_movie)
async def handle_confirm_candidate_association(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    async with get_session() as session:
        admin = await guard_admin(message, session, AdminPermission.MOVIES_MANAGE)
        if admin is None:
            await state.clear()
            return

        if text in {"⬅️ Cancel", "❌ Cancel"}:
            await _cancel_to_dashboard(message, state, admin)
            return

        if text not in {"✅ Confirm Association", "🔗 Associate with Existing Movie"}:
            await message.answer(
                "Please tap ✅ Confirm Association (or 🔗 Associate with Existing Movie) or ⬅️ Cancel."
            )
            return

        data = await state.get_data()
        token = data.get("pending_group_token", "")
        target_movie_id = data.get("selected_existing_movie_id")
        if not token or not target_movie_id:
            await _cancel_to_dashboard(message, state, admin)
            return

        result = await pending_approval_service.approve_existing_movie_uploads(
            session=session,
            actor_telegram_id=message.from_user.id,
            group_token=token,
            target_movie_id=int(target_movie_id),
        )

    await state.clear()
    if result.success:
        mv_name = html.escape(result.movie.title) if result.movie else "Movie"
        await message.answer(
            f"✅ <b>Uploads Associated with Existing Movie</b>\n\n"
            f"<b>Movie:</b> {mv_name}\n"
            f"<b>Result:</b> {html.escape(result.message)}",
            reply_markup=get_admin_dashboard_keyboard(admin),
        )
    else:
        await message.answer(
            f"❌ {html.escape(result.message)}",
            reply_markup=get_admin_dashboard_keyboard(admin),
        )


# ==============================================================================
# Workflow D — Reject Upload Confirmation
# ==============================================================================


@router.message(PendingApprovalStates.confirming_rejection)
async def handle_confirm_rejection(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    async with get_session() as session:
        admin = await guard_admin(message, session, AdminPermission.MOVIES_MANAGE)
        if admin is None:
            await state.clear()
            return

        data = await state.get_data()
        token = data.get("pending_group_token", "")

        if text in {"↩️ Go Back", "⬅️ Go Back", "⬅️ Cancel", "❌ Cancel"}:
            groups = await pending_approval_service.get_pending_approval_groups(session, limit=25)
            grp = next((g for g in groups if g.group_token == token), None)
            if grp is None:
                await _cancel_to_dashboard(message, state, admin)
                return
            matched_movie = (
                await session.get(Movie, grp.matched_movie_id)
                if grp.matched_movie_id
                else None
            )
            await state.set_state(PendingApprovalStates.awaiting_action)
            prompt_text, kb = _format_group_decision_prompt(grp, matched_movie)
            await message.answer(prompt_text, reply_markup=kb)
            return

        if text != "❌ Confirm Rejection":
            await message.answer(
                "Please choose ❌ Confirm Rejection or ↩️ Go Back.",
                reply_markup=get_reject_confirmation_keyboard(),
            )
            return

        result = await pending_approval_service.reject_pending_uploads(
            session=session,
            actor_telegram_id=message.from_user.id,
            group_token=token,
        )

    await state.clear()
    if result.success:
        await message.answer(
            f"🗑 <b>Uploads Rejected</b>\n\n{html.escape(result.message)}",
            reply_markup=get_admin_dashboard_keyboard(admin),
        )
    else:
        await message.answer(
            f"❌ {html.escape(result.message)}",
            reply_markup=get_admin_dashboard_keyboard(admin),
        )
