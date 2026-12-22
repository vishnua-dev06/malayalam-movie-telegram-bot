"""Movie Request handlers — user submission FSM and Admin Panel request management."""

from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from app.core.constants import AdminPermission, MovieRequestStatus
from app.core.guards import guard_admin
from app.core.logging import get_logger
from app.database.connection import get_session
from app.keyboards.admin_menu import (
    get_admin_dashboard_keyboard,
    get_admin_request_detail_keyboard,
    get_admin_request_list_keyboard,
)
from app.keyboards.movie_request import (
    BTN_REQ_CANCEL,
    BTN_REQ_SKIP,
    BTN_REQ_SKIP_SUBMIT,
    get_request_cancel_keyboard,
    get_request_details_keyboard,
    get_request_language_keyboard,
    get_request_year_keyboard,
)
from app.keyboards.navigation import BTN_BACK, BTN_GO_BACK, BTN_MAIN_MENU, BTN_MOVIE_REQUESTS_ADMIN
from app.services import movie_request_service
from app.states.admin import AdminMgmtStates
from app.states.catalogue import CatalogueStates
from app.states.movie_request import AdminMovieRequestStates, MovieRequestStates
from app.utils.validators import is_valid_release_year

logger = get_logger(__name__)
router = Router(name="movie_request")
admin_router = Router(name="movie_request_admin")

ADMIN_REQUEST_PAGE_SIZE = 8


# ==============================================================================
# User Flow — Submit Movie Request
# ==============================================================================


async def start_movie_request(message: Message, state: FSMContext) -> None:
    """Entry point for 📩 Movie Request from Main Menu."""
    await state.clear()
    await state.set_state(MovieRequestStates.waiting_for_title)
    await message.answer(
        "🎬 <b>Enter the movie name you want to request.</b>",
        reply_markup=get_request_cancel_keyboard(),
    )


@router.message(
    StateFilter(MovieRequestStates),
    F.text.in_({BTN_REQ_CANCEL, BTN_GO_BACK, BTN_BACK, BTN_MAIN_MENU}),
)
async def handle_request_cancel(message: Message, state: FSMContext) -> None:
    """Cancel Movie Request or jump straight to Main Menu from any step."""
    from app.handlers.menu import return_to_main_menu

    if (message.text or "").strip() == BTN_MAIN_MENU:
        await return_to_main_menu(message, state)
    else:
        await return_to_main_menu(message, state, text="❌ Movie request cancelled.")


@router.message(MovieRequestStates.waiting_for_title)
async def handle_request_title(message: Message, state: FSMContext) -> None:
    title = " ".join((message.text or "").strip().split())
    if title in {
        "⬅️ Go Back",
        "🔙 BACK",
        "🎬 Malayalam Latest Movies",
        "🌍 Malayalam Dubbed Movies",
        "📩 Movie Request",
        "📥 How to Download",
        "🏠 Main Menu",
    }:
        await message.answer(
            "⚠️ That is a menu button, not a movie name. Please enter the movie name (or tap ❌ Cancel):",
            reply_markup=get_request_cancel_keyboard(),
        )
        return
    if not title:
        await message.answer(
            "⚠️ Please enter a valid movie name (or tap ❌ Cancel):",
            reply_markup=get_request_cancel_keyboard(),
        )
        return
    if len(title) > 256:
        await message.answer(
            "⚠️ Movie name cannot exceed 256 characters. Please enter a shorter title:",
            reply_markup=get_request_cancel_keyboard(),
        )
        return

    await state.update_data(req_title=title)
    await state.set_state(MovieRequestStates.waiting_for_year)
    await message.answer(
        f"📅 <b>Release Year (Optional)</b>\n\n"
        f"Movie: <b>{html.escape(title)}</b>\n"
        "Enter the 4-digit release year (e.g. 2026), or tap <b>⏭ Skip</b>:",
        reply_markup=get_request_year_keyboard(),
    )


@router.message(MovieRequestStates.waiting_for_year)
async def handle_request_year(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    if text == BTN_REQ_SKIP:
        await state.update_data(req_year=None)
    else:
        if not text.isdigit() or not is_valid_release_year(int(text)):
            await message.answer(
                "⚠️ Please enter a valid 4-digit year (1900–2100), or tap <b>⏭ Skip</b>:",
                reply_markup=get_request_year_keyboard(),
            )
            return
        await state.update_data(req_year=int(text))

    await state.set_state(MovieRequestStates.waiting_for_language)
    await message.answer(
        "🌍 <b>Language (Optional)</b>\n\n"
        "Select or type the language (e.g. Malayalam, Malayalam Dubbed), or tap <b>⏭ Skip</b>:",
        reply_markup=get_request_language_keyboard(),
    )


@router.message(MovieRequestStates.waiting_for_language)
async def handle_request_language(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    if text == BTN_REQ_SKIP:
        await state.update_data(req_language=None)
    elif not text or len(text) > 64:
        await message.answer(
            "⚠️ Please enter a valid language (up to 64 characters) or tap <b>⏭ Skip</b>:",
            reply_markup=get_request_language_keyboard(),
        )
        return
    else:
        await state.update_data(req_language=text)

    await state.set_state(MovieRequestStates.waiting_for_details)
    await message.answer(
        "📝 <b>Additional Details (Optional)</b>\n\n"
        "Any extra note (e.g. quality, part, or actor), or tap <b>⏭ Skip & Submit</b>:",
        reply_markup=get_request_details_keyboard(),
    )


@router.message(MovieRequestStates.waiting_for_details)
async def handle_request_details_and_submit(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    details = None if text in {BTN_REQ_SKIP_SUBMIT, BTN_REQ_SKIP, ""} else text[:1000]

    data = await state.get_data()
    title = str(data.get("req_title") or "").strip()
    year = data.get("req_year")
    language = data.get("req_language")

    if not title or message.from_user is None:
        from app.handlers.menu import return_to_main_menu

        await return_to_main_menu(message, state, text="⚠️ Request session expired. Please try again.")
        return

    admin_ids: list[int] = []
    try:
        async with get_session() as session:
            ok, msg, req = await movie_request_service.create_movie_request(
                session,
                user_telegram_id=message.from_user.id,
                username=message.from_user.username,
                movie_title=title,
                release_year=year,
                language=language,
                additional_details=details,
            )
            if ok and req is not None:
                admin_ids = await movie_request_service.get_active_admin_telegram_ids(session)
    except Exception as exc:
        logger.error("Failed saving MovieRequest for user=%s: %s", message.from_user.id, exc, exc_info=True)
        from app.handlers.menu import return_to_main_menu

        await return_to_main_menu(
            message,
            state,
            text="❌ Failed to submit your movie request due to a server error. Please try again later.",
        )
        return

    from app.handlers.menu import return_to_main_menu

    if not ok or req is None:
        await return_to_main_menu(
            message,
            state,
            text=f"⚠️ {html.escape(msg)}",
        )
        return

    # Notify active admins safely (never fail user confirmation if notification fails)
    bot = getattr(message, "bot", None)
    if bot and admin_ids:
        yr_str = str(req.release_year) if req.release_year else "N/A"
        lang_str = html.escape(req.language) if req.language else "N/A"
        user_str = f"@{html.escape(req.username)}" if req.username else f"<code>{req.user_telegram_id}</code>"
        notify_text = (
            f"📩 <b>New Movie Request #{req.id}</b>\n\n"
            f"<b>Movie:</b> {html.escape(req.movie_title)}\n"
            f"<b>Year:</b> {yr_str}\n"
            f"<b>Language:</b> {lang_str}\n"
            f"<b>From:</b> {user_str}"
        )
        if req.additional_details:
            notify_text += f"\n<b>Note:</b> {html.escape(req.additional_details)}"

        for adm_id in admin_ids:
            try:
                await bot.send_message(chat_id=adm_id, text=notify_text)
            except Exception as notify_exc:
                logger.warning("Failed notifying admin %s of request #%s: %s", adm_id, req.id, notify_exc)

    await return_to_main_menu(
        message,
        state,
        text=(
            "✅ <b>Your movie request has been submitted successfully!</b>\n\n"
            "We will try to add it to the catalogue."
        ),
    )


# ==============================================================================
# Admin Panel — Manage Movie Requests
# ==============================================================================


async def show_admin_requests(message: Message, state: FSMContext, page: int = 1) -> None:
    """List pending movie requests in Admin Panel."""
    async with get_session() as session:
        admin = await guard_admin(message, session, required_permission=AdminPermission.MOVIES_MANAGE)
        if admin is None:
            return

        requests, total_count = await movie_request_service.list_movie_requests(
            session,
            status=MovieRequestStatus.PENDING.value,
            page=page,
            page_size=ADMIN_REQUEST_PAGE_SIZE,
        )

    total_pages = max(1, (total_count + ADMIN_REQUEST_PAGE_SIZE - 1) // ADMIN_REQUEST_PAGE_SIZE)
    page = max(1, min(page, total_pages))

    if not requests:
        await state.clear()
        await message.answer(
            "📩 <b>Movie Requests</b>\n\nℹ️ No pending movie requests at the moment.",
            reply_markup=get_admin_dashboard_keyboard(admin),
        )
        return

    req_map: dict[str, int] = {}
    labels: list[str] = []
    for req in requests:
        yr = f" ({req.release_year})" if req.release_year else ""
        lbl = f"📩 #{req.id} {req.movie_title[:32]}{yr}"
        labels.append(lbl)
        req_map[lbl] = req.id

    await state.update_data(admin_req_map=req_map, admin_req_page=page)
    await state.set_state(AdminMovieRequestStates.listing)

    await message.answer(
        f"📩 <b>Pending Movie Requests</b> (Page {page}/{total_pages} — {total_count} total)\n\n"
        "Select a request below to manage it:",
        reply_markup=get_admin_request_list_keyboard(labels, page=page, total_pages=total_pages),
    )


@admin_router.message(
    F.text == BTN_MOVIE_REQUESTS_ADMIN,
    StateFilter(None, CatalogueStates.MAIN_MENU, AdminMgmtStates),
)
async def handle_admin_movie_requests_entry(message: Message, state: FSMContext) -> None:
    await show_admin_requests(message, state, page=1)


@admin_router.message(
    AdminMovieRequestStates.listing,
    F.text.in_({"⬅️ Previous Page", "➡️ Next Page"}),
)
async def handle_admin_requests_pagination(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    page = data.get("admin_req_page", 1)
    target = max(1, page - 1) if message.text == "⬅️ Previous Page" else page + 1
    await show_admin_requests(message, state, page=target)


@admin_router.message(
    StateFilter(AdminMovieRequestStates.listing, AdminMovieRequestStates.viewing),
    F.text.in_({"🔙 Back to Admin Dashboard", "🏠 Admin Dashboard", "🏠 ADMIN DASHBOARD"}),
)
@admin_router.message(
    AdminMovieRequestStates.listing,
    F.text.in_({BTN_GO_BACK, BTN_BACK}),
)
async def handle_admin_requests_back_dashboard(message: Message, state: FSMContext) -> None:
    from app.handlers.admin import show_admin_panel

    await show_admin_panel(message, state)


@admin_router.message(AdminMovieRequestStates.listing, F.text)
async def handle_admin_request_select(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    data = await state.get_data()
    req_map: dict[str, int] = data.get("admin_req_map", {})
    req_id = req_map.get(text)

    if req_id is None:
        await message.answer("⚠️ Please select a request from the buttons below.")
        return

    async with get_session() as session:
        admin = await guard_admin(message, session, required_permission=AdminPermission.MOVIES_MANAGE)
        if admin is None:
            return
        req = await movie_request_service.get_movie_request_by_id(session, req_id)

    if req is None:
        await message.answer("⚠️ Movie request not found.")
        await show_admin_requests(message, state, page=1)
        return

    await state.update_data(selected_request_id=req.id)
    await state.set_state(AdminMovieRequestStates.viewing)

    yr = str(req.release_year) if req.release_year else "N/A"
    lang = html.escape(req.language) if req.language else "N/A"
    user_str = f"@{html.escape(req.username)}" if req.username else f"<code>{req.user_telegram_id}</code>"
    details = html.escape(req.additional_details) if req.additional_details else "None"
    await message.answer(
        f"📩 <b>Movie Request #{req.id}</b>\n\n"
        f"<b>Title:</b> {html.escape(req.movie_title)}\n"
        f"<b>Year:</b> {yr}\n"
        f"<b>Language:</b> {lang}\n"
        f"<b>Details:</b> {details}\n"
        f"<b>User:</b> {user_str}\n"
        f"<b>Status:</b> <code>{html.escape(req.status)}</code>",
        reply_markup=get_admin_request_detail_keyboard(),
    )


@admin_router.message(
    AdminMovieRequestStates.viewing,
    F.text.in_({"⬅️ Back to Requests", BTN_GO_BACK, BTN_BACK}),
)
async def handle_admin_request_back_to_list(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    await show_admin_requests(message, state, page=data.get("admin_req_page", 1))


@admin_router.message(
    AdminMovieRequestStates.viewing,
    F.text.in_({"🎉 Mark Completed", "✅ Approve Request", "❌ Reject Request"}),
)
async def handle_admin_request_status_update(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    status_map = {
        "🎉 Mark Completed": MovieRequestStatus.COMPLETED,
        "✅ Approve Request": MovieRequestStatus.APPROVED,
        "❌ Reject Request": MovieRequestStatus.REJECTED,
    }
    new_status = status_map[text]
    data = await state.get_data()
    req_id = data.get("selected_request_id")
    if not req_id:
        await show_admin_requests(message, state, page=1)
        return

    async with get_session() as session:
        admin = await guard_admin(message, session, required_permission=AdminPermission.MOVIES_MANAGE)
        if admin is None:
            return
        ok, msg, _ = await movie_request_service.update_movie_request_status(
            session,
            request_id=int(req_id),
            actor_telegram_id=admin.telegram_id,
            new_status=new_status,
        )

    await message.answer(("✅ " if ok else "❌ ") + html.escape(msg))
    await show_admin_requests(message, state, page=1)


@admin_router.message(AdminMovieRequestStates.viewing, F.text)
async def handle_admin_request_viewing_invalid(message: Message, state: FSMContext) -> None:
    await message.answer(
        "⚠️ Please use the action buttons below:",
        reply_markup=get_admin_request_detail_keyboard(),
    )
