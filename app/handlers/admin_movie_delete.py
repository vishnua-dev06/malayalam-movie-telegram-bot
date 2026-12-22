"""Admin Delete Movie (Soft Delete) handlers for Phase 4B.3.

Implements the conversational workflow for soft-deleting existing movies
using Telegram ReplyKeyboardMarkup buttons exclusively:
1. Search screen with ❌ CANCEL reply button.
2. Paginated search results (up to 6 movies per page) with readable,
   unambiguous button labels (title, year, database ID).
3. Pagination controls (⬅️ PREVIOUS, ➡️ NEXT, 🔍 NEW SEARCH, ❌ CANCEL).
4. Secure movie selection verified against FSM-stored `displayed_movie_ids`.
5. Confirmation screen with 🗑 CONFIRM DELETE, 🔙 BACK, ❌ CANCEL.
6. Authoritative confirmation validation against FSM-stored `selected_movie_id`.
7. Post-deletion success screen with 🗑 DELETE ANOTHER MOVIE, 🏠 ADMIN DASHBOARD.
8. Race-condition / double-click protection via transient deleting state.
9. Atomic service-level soft deletion and associated links deactivation.
10. Full structured audit trail.
"""

from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import Message
from sqlalchemy import func, select

from app.core.constants import AdminPermission
from app.core.guards import guard_admin
from app.core.logging import get_logger
from app.database.connection import get_session
from app.database.models import Category, Movie, MovieLink
from app.keyboards.admin_menu import (
    get_admin_dashboard_keyboard,
    get_movie_delete_button_label,
    get_movie_delete_confirm_keyboard,
    get_movie_delete_search_keyboard,
    get_movie_delete_search_results_keyboard,
    get_movie_delete_success_keyboard,
)
from app.services import audit_service, movie_admin_service
from app.states.admin import AdminMgmtStates
from app.states.catalogue import CatalogueStates
from app.states.movie import MovieDeleteStates

logger = get_logger(__name__)
router = Router(name="admin_movie_delete")

# Navigation button constants for exact matching
BTN_CANCEL = "❌ CANCEL"
BTN_BACK = "🔙 BACK"
BTN_CONFIRM_DELETE = "🗑 CONFIRM DELETE"
BTN_PREV = "⬅️ PREVIOUS"
BTN_NEXT = "➡️ NEXT"
BTN_NEW_SEARCH = "🔍 NEW SEARCH"
BTN_DELETE_ANOTHER = "🗑 DELETE ANOTHER MOVIE"
BTN_ADMIN_DASHBOARD = "🏠 ADMIN DASHBOARD"

NAVIGATION_BUTTONS = {
    BTN_CANCEL,
    BTN_BACK,
    BTN_CONFIRM_DELETE,
    BTN_PREV,
    BTN_NEXT,
    BTN_NEW_SEARCH,
    BTN_DELETE_ANOTHER,
    BTN_ADMIN_DASHBOARD,
}


# --- Helpers: Safe Text Truncation & Preview Formatter ---


def _safe_escape_prefix(raw_text: str, max_escaped_len: int, suffix: str = "") -> str:
    """Return the largest prefix of raw_text such that html.escape(prefix) + suffix <= max_escaped_len.

    Truncates raw text first before escaping with html.escape.
    Never truncates inside an HTML entity or tag. Returns valid HTML.
    """
    if max_escaped_len <= 0:
        return ""
    if max_escaped_len <= len(suffix):
        return suffix[:max_escaped_len] if not any(c in suffix for c in "<>&") else ""
    avail = max_escaped_len - len(suffix)
    low = 0
    high = len(raw_text)
    best = 0
    while low <= high:
        mid = (low + high) // 2
        escaped = html.escape(raw_text[:mid])
        if len(escaped) <= avail:
            best = mid
            low = mid + 1
        else:
            high = mid - 1
    if best == len(raw_text) and len(html.escape(raw_text)) <= max_escaped_len:
        return html.escape(raw_text)
    return html.escape(raw_text[:best]) + suffix


def format_delete_confirmation_text(
    movie: Movie,
    category_name: str | None = None,
    links_count: int = 0,
    max_length: int = 3900,
) -> str:
    """Format the delete confirmation message safely within Telegram limits.

    Ensures valid HTML, bounds lengths, escapes all dynamic fields,
    and displays a clear warning that the movie will be soft-deleted.
    """
    if max_length <= 0:
        return ""
    if max_length < 30:
        return "🗑 <b>Delete Movie</b>"[:max_length]

    title_escaped = html.escape(movie.title)
    if len(title_escaped) > 100:
        title_escaped = _safe_escape_prefix(movie.title, 100, "...")

    year_str = str(movie.release_year) if movie.release_year else "N/A"
    cat_str = html.escape(category_name) if category_name else "<i>Uncategorized</i>"

    header = (
        "🗑 <b>DELETE MOVIE — CONFIRMATION</b>\n\n"
        f"• <b>Title:</b> {title_escaped}\n"
        f"• <b>Year:</b> {year_str}\n"
        f"• <b>Category:</b> {cat_str}\n"
        f"• <b>Active Links:</b> {links_count}\n"
    )

    warning = (
        "\n⚠️ <b>Warning:</b> This movie will be removed from the public catalogue "
        "and will no longer appear in search, categories, or listings.\n\n"
        "<i>(The movie record and audit history will be preserved in the database.)</i>"
    )

    # Budget remaining length for description
    fixed_len = len(header) + len(warning) + len("• <b>Description:</b> \n")
    avail_for_desc = max_length - fixed_len

    if not movie.description:
        desc_line = "• <b>Description:</b> <i>Not provided</i>\n"
    elif avail_for_desc > 30:
        raw_desc = movie.description
        if len(html.escape(raw_desc)) <= avail_for_desc:
            desc_escaped = html.escape(raw_desc)
        else:
            desc_escaped = _safe_escape_prefix(
                raw_desc, avail_for_desc, "... <i>(truncated)</i>"
            )
        desc_line = f"• <b>Description:</b> {desc_escaped}\n"
    else:
        desc_line = ""

    full_text = f"{header}{desc_line}{warning}"
    if len(full_text) <= max_length:
        return full_text

    compact_text = (
        f"🗑 <b>DELETE MOVIE</b>\n\n"
        f"• <b>Title:</b> {title_escaped}\n"
        f"• <b>Year:</b> {year_str}\n\n"
        f"⚠️ Remove this movie from the public catalogue?"
    )
    if len(compact_text) <= max_length:
        return compact_text

    return "🗑 <b>Confirm Delete Movie</b>"[:max_length]


# --- Helper: Render Search Results Page ---


async def _render_search_results_page(
    message: Message,
    state: FSMContext,
    query: str,
    target_page: int,
) -> None:
    """Execute search query, store displayed movie IDs in FSM, and render reply keyboard."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        result = await movie_admin_service.search_movies_for_admin(
            session=session,
            query=query,
            page=target_page,
            page_size=6,
        )

        if result.total_count == 0:
            await state.set_state(MovieDeleteStates.waiting_for_search_query)
            await message.answer(
                f"🔍 No active movies found matching '<b>{html.escape(query)}</b>'.\n\n"
                "Please enter a different search query or tap ❌ CANCEL:",
                reply_markup=get_movie_delete_search_keyboard(),
            )
            return

        if target_page > result.total_pages and result.total_pages > 0:
            await message.answer("⚠️ You are already on the last page.")
            return

        # Up to 6 movies per page
        displayed_items = result.items[:6]
        displayed_movie_ids = [m.id for m in displayed_items]
        displayed_movie_buttons = {
            get_movie_delete_button_label(m): m.id for m in displayed_items
        }

        # Store in FSM data
        await state.update_data(
            search_query=query,
            search_page=result.page,
            displayed_movie_ids=displayed_movie_ids,
            displayed_movie_buttons=displayed_movie_buttons,
            selected_movie_id=None,
        )
        await state.set_state(MovieDeleteStates.selecting_movie)

        text = (
            f"🗑 <b>Delete Movie — Select Movie</b>\n\n"
            f"Found <b>{result.total_count}</b> movie(s) matching '<b>{html.escape(query)}</b>'.\n"
            f"<b>Page {result.page} of {result.total_pages}</b>\n\n"
            "Please select the movie you wish to delete from the keyboard below:"
        )
        keyboard = get_movie_delete_search_results_keyboard(
            movies=displayed_items,
            page=result.page,
            total_pages=result.total_pages,
        )
        await message.answer(text, reply_markup=keyboard)


# --- 1. Entrypoints ---


@router.message(
    Command("deletemovie"),
    StateFilter(
        None,
        CatalogueStates.MAIN_MENU,
        CatalogueStates.BROWSING_YEAR,
        CatalogueStates.BROWSING_MOVIES,
        CatalogueStates.HOW_TO_DOWNLOAD,
        AdminMgmtStates,
    ),
)
@router.message(
    F.text == "🗑 Delete Movie",
    StateFilter(
        None,
        CatalogueStates.MAIN_MENU,
        CatalogueStates.BROWSING_YEAR,
        CatalogueStates.BROWSING_MOVIES,
        CatalogueStates.HOW_TO_DOWNLOAD,
        AdminMgmtStates,
    ),
)
async def start_delete_movie(message: Message, state: FSMContext) -> None:
    """Initiate Delete Movie search workflow using ReplyKeyboardMarkup."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return
        await state.clear()

        # Audit event
        await audit_service.log_audit_event(
            session=session,
            actor_telegram_id=admin.telegram_id,
            action="movie.delete_started",
            success=True,
            details="Started Delete Movie workflow",
        )
        await session.commit()

        await state.set_state(MovieDeleteStates.waiting_for_search_query)
        prompt_text = (
            "🗑 <b>Delete Movie — Search</b>\n\n"
            "Please enter the title (or partial title) of the movie you want to delete:\n\n"
            "<i>(Or tap ❌ CANCEL below)</i>"
        )
        keyboard = get_movie_delete_search_keyboard()
        await message.answer(prompt_text, reply_markup=keyboard)


# --- 2. Cancellation Handler ---


@router.message(Command("cancel"), StateFilter(MovieDeleteStates))
@router.message(F.text == BTN_CANCEL, StateFilter(MovieDeleteStates))
async def cancel_delete_movie(message: Message, state: FSMContext) -> None:
    """Cancel Delete Movie workflow, clear FSM state, and return to dashboard."""
    current_state = await state.get_state()
    data = await state.get_data()
    movie_id = data.get("selected_movie_id")
    await state.clear()

    async with get_session() as session:
        admin = await guard_admin(message, session)
        if admin:
            details = f"Cancelled Delete Movie workflow (last_state={current_state}, movie_id={movie_id})"
            await audit_service.log_audit_event(
                session=session,
                actor_telegram_id=admin.telegram_id,
                action="movie.delete_cancelled",
                success=True,
                details=details,
            )
            await session.commit()
            dashboard_kb = get_admin_dashboard_keyboard(admin)
        else:
            dashboard_kb = None

        text = (
            "❌ <b>Delete Movie workflow cancelled.</b> Returning to Admin Dashboard:"
        )
        await message.answer(text, reply_markup=dashboard_kb)


# --- 3. Search Query Handler ---


@router.message(MovieDeleteStates.waiting_for_search_query)
async def process_delete_search_query(message: Message, state: FSMContext) -> None:
    """Process search text and display paginated matching movies with reply keyboard."""
    clean_query = (message.text or "").strip()
    if not clean_query:
        await message.answer(
            "⚠️ Search query cannot be empty. Please enter a movie title:\n\n"
            "<i>(Or tap ❌ CANCEL to abort)</i>",
            reply_markup=get_movie_delete_search_keyboard(),
        )
        return

    await _render_search_results_page(message, state, clean_query, target_page=1)


# --- 4. Navigation Handlers in selecting_movie / confirming ---


@router.message(MovieDeleteStates.selecting_movie, F.text == BTN_PREV)
async def process_delete_page_previous(message: Message, state: FSMContext) -> None:
    """Navigate to previous search results page."""
    data = await state.get_data()
    query = (data.get("search_query") or "").strip()
    if not query:
        await state.set_state(MovieDeleteStates.waiting_for_search_query)
        await message.answer(
            "⚠️ Search session expired. Please enter the movie title to search again:",
            reply_markup=get_movie_delete_search_keyboard(),
        )
        return
    page = data.get("search_page", 1)
    if not isinstance(page, int) or page <= 1:
        await message.answer("⚠️ You are already on the first page.")
        return

    await _render_search_results_page(message, state, query, page - 1)


@router.message(MovieDeleteStates.selecting_movie, F.text == BTN_NEXT)
async def process_delete_page_next(message: Message, state: FSMContext) -> None:
    """Navigate to next search results page."""
    data = await state.get_data()
    query = (data.get("search_query") or "").strip()
    if not query:
        await state.set_state(MovieDeleteStates.waiting_for_search_query)
        await message.answer(
            "⚠️ Search session expired. Please enter the movie title to search again:",
            reply_markup=get_movie_delete_search_keyboard(),
        )
        return
    page = data.get("search_page", 1)
    if not isinstance(page, int) or page < 1:
        page = 1

    await _render_search_results_page(message, state, query, page + 1)


@router.message(
    StateFilter(MovieDeleteStates.selecting_movie, MovieDeleteStates.confirming),
    F.text == BTN_NEW_SEARCH,
)
async def process_delete_new_search(message: Message, state: FSMContext) -> None:
    """Reset movie selection and return to search input state."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        # Clear old selection and page result data
        await state.update_data(
            search_query=None,
            search_page=1,
            displayed_movie_ids=[],
            displayed_movie_buttons={},
            selected_movie_id=None,
        )
        await state.set_state(MovieDeleteStates.waiting_for_search_query)

        prompt_text = (
            "🗑 <b>Delete Movie — Search</b>\n\n"
            "Please enter the title (or partial title) of the movie you want to delete:\n\n"
            "<i>(Or tap ❌ CANCEL below)</i>"
        )
        await message.answer(prompt_text, reply_markup=get_movie_delete_search_keyboard())


@router.message(MovieDeleteStates.confirming, F.text.in_({BTN_BACK, "⬅️ Go Back"}))
async def process_delete_back_search(message: Message, state: FSMContext) -> None:
    """Return to movie selection list from confirmation preview, preserving state."""
    data = await state.get_data()
    query = data.get("search_query", "")
    page = data.get("search_page", 1)

    # Return to selecting_movie state; preserve query and page; do not delete anything
    await state.set_state(MovieDeleteStates.selecting_movie)
    await _render_search_results_page(message, state, query, page)


# --- 5. Movie Selection Handler ---


@router.message(MovieDeleteStates.selecting_movie)
async def process_delete_movie_selection(message: Message, state: FSMContext) -> None:
    """Secure movie selection using FSM-stored displayed_movie_ids and buttons.

    CRITICAL RULES:
    1. Match incoming button text against current page's stored result list.
    2. Reject unknown / stale buttons.
    3. Confirm selected movie ID belongs to displayed_movie_ids.
    4. Re-fetch the movie from the database.
    5. Confirm the movie exists and is active.
    6. Only then enter confirming state.
    7. Store selected_movie_id in FSM.
    8. Does NOT delete the movie at this stage.
    """
    btn_text = (message.text or "").strip()
    data = await state.get_data()
    displayed_buttons: dict[str, int] = data.get("displayed_movie_buttons", {})
    displayed_ids: list[int] = data.get("displayed_movie_ids", [])

    # 1. Match the incoming button text against the current page's stored result list
    movie_id = displayed_buttons.get(btn_text)

    # 2. Reject unknown / stale buttons & 3. Confirm movie ID in displayed_movie_ids
    if movie_id is None or movie_id not in displayed_ids:
        await message.answer(
            "⚠️ Unrecognized or stale movie selection.\n\n"
            "Please tap one of the movie buttons currently shown on this page, "
            "or use the navigation buttons below:"
        )
        return

    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        # 4. Re-fetch the movie from the database
        movie = await session.get(Movie, movie_id)

        # 5. Confirm the movie exists and is active
        if movie is None or not movie.is_active:
            await message.answer(
                "⚠️ The selected movie is no longer active or does not exist.\n\n"
                "Please tap 🔍 NEW SEARCH to refresh.",
                reply_markup=get_movie_delete_search_keyboard(),
            )
            return

        # Fetch category and link count
        cat_name = None
        if movie.category_id:
            cat = await session.get(Category, movie.category_id)
            if cat:
                cat_name = cat.name

        links_count_result = await session.execute(
            select(func.count(MovieLink.id)).where(
                MovieLink.movie_id == movie.id, MovieLink.is_active == True
            )
        )
        links_count = links_count_result.scalar() or 0

        # 6. Only then enter the confirmation state
        # 7. Store selected_movie_id in FSM
        await state.update_data(
            selected_movie_id=movie.id,
            movie_title=movie.title,
            movie_year=movie.release_year,
        )
        await state.set_state(MovieDeleteStates.confirming)

        confirm_text = format_delete_confirmation_text(
            movie=movie,
            category_name=cat_name,
            links_count=links_count,
        )
        keyboard = get_movie_delete_confirm_keyboard()
        await message.answer(confirm_text, reply_markup=keyboard)


# --- 6. Confirmation Execution Handler ---


@router.message(
    F.text == BTN_CONFIRM_DELETE,
    StateFilter(MovieDeleteStates.confirming, MovieDeleteStates.deleting),
)
async def process_confirm_delete_movie(message: Message, state: FSMContext) -> None:
    """Execute soft-delete after explicit admin confirmation.

    Validation rules:
    - Reject if already deleting (duplicate protection).
    - Reject if FSM state is not confirming.
    - Reject if selected_movie_id is missing from FSM.
    - Reject if movie does not exist or is inactive in database.
    - Uses FSM-stored selected_movie_id as authoritative target.
    """
    current_state = await state.get_state()

    # Reject if double-click or already deleting
    if current_state == MovieDeleteStates.deleting.state:
        await message.answer("⏳ Deletion already in progress. Please wait...")
        return

    # 1. Reject if FSM confirmation state is not correct
    if current_state != MovieDeleteStates.confirming.state:
        await message.answer(
            "⚠️ No movie is currently selected for deletion. Please search and select a movie first."
        )
        return

    data = await state.get_data()
    selected_movie_id = data.get("selected_movie_id")

    # 2. Reject if selected_movie_id is missing or invalid
    if not selected_movie_id or not isinstance(selected_movie_id, int):
        await message.answer(
            "⚠️ Selection data is missing or invalid. Please select a movie again."
        )
        return

    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        # 3. Re-verify the movie from database
        movie = await session.get(Movie, selected_movie_id)
        if movie is None:
            await message.answer("⚠️ The selected movie does not exist in the database.")
            return

        # 4. Reject if the movie is no longer active
        if not movie.is_active:
            await message.answer("⚠️ The selected movie is already inactive/deleted.")
            return

        # Set transient deleting state (race condition / double-click protection)
        await state.set_state(MovieDeleteStates.deleting)

        try:
            success, msg, deleted_movie = await movie_admin_service.soft_delete_movie(
                session=session,
                actor_telegram_id=admin.telegram_id,
                movie_id=selected_movie_id,
            )
        except Exception as exc:
            logger.exception("Unexpected error soft-deleting movie %s: %s", selected_movie_id, exc)
            await state.set_state(MovieDeleteStates.confirming)
            await message.answer(
                "❌ Deletion failed due to an unexpected error. Please try again or cancel.",
                reply_markup=get_movie_delete_confirm_keyboard(),
            )
            return

        if not success:
            # Failure recovery: restore confirmation state
            await state.set_state(MovieDeleteStates.confirming)
            await message.answer(
                f"❌ Deletion failed: {html.escape(msg)}\n\nYou may try again or cancel:",
                reply_markup=get_movie_delete_confirm_keyboard(),
            )
            return

        # Deletion succeeded: clear FSM state completely
        await state.clear()

        movie_title = (
            deleted_movie.title if deleted_movie else data.get("movie_title", "Unknown")
        )
        movie_year = (
            deleted_movie.release_year if deleted_movie else data.get("movie_year")
        )
        year_str = f" ({movie_year})" if movie_year else ""

        success_text = (
            "✅ <b>Movie Deleted Successfully</b>\n\n"
            f"<b>{html.escape(movie_title)}{year_str}</b> has been removed from the public catalogue.\n\n"
            f"• <b>Database ID:</b> <code>{selected_movie_id}</code>\n"
            "• <b>Status:</b> Soft-deleted (is_active=False)\n\n"
            "ℹ️ <i>The database record and audit history remain safely preserved.</i>"
        )
        keyboard = get_movie_delete_success_keyboard()
        await message.answer(success_text, reply_markup=keyboard)


# --- 7. Success Screen Actions ---


@router.message(
    F.text == BTN_DELETE_ANOTHER,
    StateFilter(None, CatalogueStates.MAIN_MENU),
)
async def process_delete_another_movie(message: Message, state: FSMContext) -> None:
    """Restart Delete Movie workflow from success screen."""
    await start_delete_movie(message, state)


# --- 8. Fallback for Unhandled Input in confirming ---


@router.message(MovieDeleteStates.confirming)
async def process_unhandled_in_confirming(message: Message) -> None:
    """Prompt user to use explicit buttons when in confirmation state."""
    await message.answer(
        "⚠️ Please use the buttons below to confirm or cancel the deletion:",
        reply_markup=get_movie_delete_confirm_keyboard(),
    )
