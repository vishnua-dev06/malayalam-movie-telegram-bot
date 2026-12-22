"""Admin Add Movie FSM handlers for Phase 4B.1.

Implements the multi-step conversational workflow for adding movies:
1. Title validation (non-empty, trimmed, <= 256 chars)
2. Description entry or skip (trimmed, <= 3000 chars)
3. Release year validation (numeric, 1900-2100)
4. Category selection (from existing database categories)
5. Poster upload or skip (Telegram photo file_id)
6. Movie links entry (WATCH, DOWNLOAD, TELEGRAM, SEARCH_BOT, OTHER)
7. Complete preview & confirmation
8. Atomic database persistence with audit logging
"""

from __future__ import annotations

import asyncio
import html
import weakref
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from app.core.config import get_settings
from app.core.constants import AdminPermission, MAX_FILES_PER_MOVIE
from app.core.guards import guard_admin
from app.core.logging import get_logger
from app.database.connection import get_session
from app.database.models import Category
from app.keyboards.admin_menu import (
    build_admin_category_button_map,
    get_admin_dashboard_keyboard,
    get_movie_cancel_keyboard,
    get_movie_category_keyboard,
    get_movie_confirm_keyboard,
    get_movie_created_keyboard,
    get_movie_files_menu_keyboard,
    get_movie_post_poster_keyboard,
    get_movie_skip_cancel_keyboard,
)
from app.services import audit_service, catalogue_service, movie_admin_service
from app.states.admin import AdminMgmtStates
from app.states.catalogue import CatalogueStates
from app.states.movie import MovieAddStates
from app.utils.validators import is_valid_release_year

logger = get_logger(__name__)
router = Router(name="admin_movie")

# Per-(chat_id, user_id) async locks to serialize concurrent album/media-group uploads
# without blocking other admins or leaking memory once no coroutine holds the lock.
_upload_locks: weakref.WeakValueDictionary[tuple[int, int], asyncio.Lock] = (
    weakref.WeakValueDictionary()
)


def _get_upload_lock(message: Message) -> asyncio.Lock:
    chat_id = message.chat.id if getattr(message, "chat", None) else 0
    user_id = message.from_user.id if getattr(message, "from_user", None) else 0
    key = (chat_id, user_id)
    lock = _upload_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _upload_locks[key] = lock
    return lock


# --- Helper: Render Review / Confirmation Preview ---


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


def _build_fallback_preview(data: dict[str, Any], max_length: int) -> str:
    """Construct a guaranteed valid-HTML fallback preview when normal preview exceeds max_length.

    - Never truncates an already-rendered HTML string arbitrarily.
    - Truncates raw text first, then HTML-escapes.
    - Preserves matched HTML tags and valid entities.
    - Returns a static valid fallback if max_length is extremely small.
    - Strictly guarantees len(result) <= max_length.
    """
    if max_length <= 0:
        return ""
    if max_length < 7:
        return "Movie"[:max_length]
    if max_length < 24:
        return "🎬 Movie"[:max_length]
    if max_length < 80:
        return "🎬 <b>Movie Preview</b>"

    raw_title = str(data.get("title", "Untitled"))
    raw_desc = data.get("description")
    raw_year = data.get("release_year")
    raw_cat = data.get("category_name")
    poster_id = data.get("poster_file_id")
    links = data.get("links", [])

    if max_length >= 300:
        header = "🎬 <b>Movie Preview</b>\n\n"
        footer = "\n\n⚠️ Please review details before confirming."
    elif max_length >= 160:
        header = "🎬 <b>Movie Preview</b>\n\n"
        footer = "\n\n⚠️ Please review."
    else:
        header = "🎬 <b>Preview</b>\n"
        footer = ""

    year_line = f"\n• <b>Year:</b> {html.escape(str(raw_year))}" if raw_year else ""
    poster_line = "\n• <b>Poster:</b> Attached 🖼️" if poster_id else ""
    links_line = f"\n• <b>Links:</b> {len(links)} link(s) attached" if links else ""

    title_label = "• <b>Title:</b> "
    fixed_parts = header + title_label

    if len(fixed_parts) + 15 > max_length:
        header = "🎬 <b>Preview:</b> "
        title_label = ""
        fixed_parts = header
        footer = ""
        year_line = ""
        poster_line = ""
        links_line = ""

    avail = max_length - len(fixed_parts) - len(footer)

    if year_line and avail - len(year_line) >= 20:
        avail -= len(year_line)
    else:
        year_line = ""

    if poster_line and avail - len(poster_line) >= 20:
        avail -= len(poster_line)
    else:
        poster_line = ""

    if links_line and avail - len(links_line) >= 20:
        avail -= len(links_line)
    else:
        links_line = ""

    cat_line = ""
    desc_line = ""

    if avail <= 40:
        title_budget = avail
    else:
        title_budget = min(avail, max(40, int(avail * 0.6)))

    title_escaped = _safe_escape_prefix(raw_title, title_budget, suffix="...")
    avail -= len(title_escaped)

    if raw_cat and avail >= 25:
        cat_label = "\n• <b>Category:</b> "
        cat_budget = min(avail - len(cat_label), 60)
        cat_esc = _safe_escape_prefix(str(raw_cat), cat_budget, suffix="...")
        cat_line = f"{cat_label}{cat_esc}"
        avail -= len(cat_line)

    if raw_desc and avail >= 30:
        desc_label = "\n• <b>Description:</b> "
        desc_budget = avail - len(desc_label)
        desc_esc = _safe_escape_prefix(str(raw_desc), desc_budget, suffix="...")
        desc_line = f"{desc_label}{desc_esc}"
        avail -= len(desc_line)

    result = f"{header}{title_label}{title_escaped}{year_line}{cat_line}{poster_line}{desc_line}{links_line}{footer}"

    if len(result) > max_length:
        return "🎬 <b>Movie Preview</b>"[:max_length] if max_length >= 24 else "🎬 Movie"[:max_length]

    return result


def format_movie_preview_text(
    data: dict[str, Any],
    max_length: int = 3900,
) -> str:
    """Format the review preview text for a movie, guaranteeing total length <= max_length.

    - Escapes dynamic text before measuring rendered length.
    - Preserves title, year, category, and poster status in the header.
    - Prioritizes link information; compacts or summarizes links if links alone exceed budget.
    - Safely truncates description to fit remaining budget.
    - Guarantees final rendered preview string length <= max_length.
    - Never mutates the input `data` dictionary.
    """
    raw_title = data.get("title", "Untitled")
    raw_desc = data.get("description")
    raw_year = data.get("release_year")
    raw_cat_name = data.get("category_name")
    poster_file_id = data.get("poster_file_id")
    poster_status = "Attached 🖼️" if poster_file_id else "Not provided"
    media_files = data.get("media_files", [])
    files_status = f"{len(media_files)} file(s) attached 📦" if media_files else "None"
    links = data.get("links", [])

    title_escaped = html.escape(str(raw_title))
    year_escaped = html.escape(str(raw_year)) if raw_year else "<i>Not provided</i>"
    cat_name_escaped = (
        html.escape(str(raw_cat_name)) if raw_cat_name else "<i>Not provided</i>"
    )

    header_text = (
        "🎬 <b>Movie Preview</b>\n\n"
        f"• <b>Title:</b> {title_escaped}\n"
        f"• <b>Year:</b> {year_escaped}\n"
        f"• <b>Category:</b> {cat_name_escaped}\n"
        f"• <b>Poster:</b> {poster_status}\n"
        f"• <b>Files:</b> {files_status}"
    )
    footer_text = "\n\n⚠️ Please review the details above before confirming."

    # Format link tiers to safely adapt if links exceed limit
    if not links:
        chosen_links = "\n\n<b>Links:</b> <i>None</i>"
    else:
        # Tier 1: Full links (Full type, label, and full URL)
        lines_full = [f"\n\n<b>Links ({len(links)}):</b>"]
        for lk in links:
            l_type = html.escape(str(lk.get("link_type", "WATCH")))
            l_label = html.escape(str(lk.get("label", "Link")))
            l_url = html.escape(str(lk.get("url", "")))
            lines_full.append(f"• [{l_type}] {l_label}: <code>{l_url}</code>")
        links_full = "\n".join(lines_full)

        # Tier 2: Compact URLs (URLs shortened to 40 chars)
        lines_compact = [
            f"\n\n<b>Links ({len(links)}):</b>\n"
            "<i>(URLs shortened for preview — full URLs saved to database)</i>"
        ]
        for lk in links:
            l_type = html.escape(str(lk.get("link_type", "WATCH")))
            l_label = html.escape(str(lk.get("label", "Link")))
            raw_url = str(lk.get("url", ""))
            disp_url = raw_url[:40] + "..." if len(raw_url) > 40 else raw_url
            lines_compact.append(
                f"• [{l_type}] {l_label}: <code>{html.escape(disp_url)}</code>"
            )
        links_compact = "\n".join(lines_compact)

        # Tier 3: Summary (Labels only, no URLs)
        lines_summary = [
            f"\n\n<b>Links ({len(links)}):</b>\n"
            "<i>(Full URLs saved to database — omitted in preview to fit message limit)</i>"
        ]
        for lk in links:
            l_type = html.escape(str(lk.get("link_type", "WATCH")))
            raw_label = str(lk.get("label", "Link"))
            disp_label = raw_label[:40] + "..." if len(raw_label) > 40 else raw_label
            lines_summary.append(f"• [{l_type}] {html.escape(disp_label)}")
        links_summary = "\n".join(lines_summary)

        # Tier 4: Minimal count
        links_minimal = (
            f"\n\n<b>Links:</b> {len(links)} link(s) attached\n"
            "<i>(Details omitted in preview to fit message limits; full links saved to database)</i>"
        )

        min_desc_budget = 80 if raw_desc else 25
        base_cost = (
            len(header_text)
            + len(footer_text)
            + len("\n• <b>Description:</b> ")
            + min_desc_budget
        )

        if len(links_full) + base_cost <= max_length:
            chosen_links = links_full
        elif len(links_compact) + base_cost <= max_length:
            chosen_links = links_compact
        elif len(links_summary) + base_cost <= max_length:
            chosen_links = links_summary
        else:
            chosen_links = links_minimal

    current_overhead = (
        len(header_text)
        + len("\n• <b>Description:</b> ")
        + len(chosen_links)
        + len(footer_text)
    )
    avail_for_desc = max_length - current_overhead

    if not raw_desc:
        desc_escaped = "<i>Not provided</i>"
        if len(desc_escaped) > avail_for_desc:
            desc_escaped = "None"
    else:
        full_desc_escaped = html.escape(str(raw_desc))
        if len(full_desc_escaped) <= avail_for_desc:
            desc_escaped = full_desc_escaped
        else:
            s_long = "... <i>(truncated for preview — full description saved)</i>"
            s_short = "... <i>(truncated for preview)</i>"
            s_min = "..."

            if avail_for_desc >= len(s_long) + 10:
                suffix = s_long
            elif avail_for_desc >= len(s_short) + 5:
                suffix = s_short
            elif avail_for_desc >= len(s_min):
                suffix = s_min
            else:
                suffix = ""

            budget_for_prefix = max(0, avail_for_desc - len(suffix))
            low = 0
            high = len(raw_desc)
            best_k = 0
            while low <= high:
                mid = (low + high) // 2
                if len(html.escape(raw_desc[:mid])) <= budget_for_prefix:
                    best_k = mid
                    low = mid + 1
                else:
                    high = mid - 1
            desc_escaped = f"{html.escape(raw_desc[:best_k])}{suffix}"

    media_files = data.get("media_files", [])
    if media_files:
        f_lines = [f"\n\n📁 <b>Files ({len(media_files)}):</b>"]
        for idx, mf in enumerate(media_files, 1):
            lbl = html.escape(str(mf.get("label") or mf.get("file_name") or f"File {idx}"))
            f_lines.append(f"{idx}. {lbl}")
        files_block = "\n".join(f_lines)
    else:
        files_block = ""

    desc_line = f"\n• <b>Description:</b> {desc_escaped}"
    preview_text = f"{header_text}{desc_line}{files_block}{chosen_links}{footer_text}"
    if len(preview_text) > max_length and media_files:
        files_block = f"\n\n📁 <b>Files ({len(media_files)}):</b> {len(media_files)} file(s) attached"
        preview_text = f"{header_text}{desc_line}{files_block}{chosen_links}{footer_text}"

    # Safe fallback strategy if preview exceeds max_length:
    # Never truncate already-rendered HTML string arbitrarily.
    if len(preview_text) > max_length:
        return _build_fallback_preview(data, max_length)

    return preview_text


async def show_movie_preview(
    message: Message,
    state: FSMContext,
) -> None:
    """Render full movie preview with poster (if present) and confirmation actions."""
    await state.set_state(MovieAddStates.waiting_for_confirmation)
    data = await state.get_data()

    preview_text = format_movie_preview_text(data, max_length=3900)
    reply_markup = get_movie_confirm_keyboard()
    poster_file_id = data.get("poster_file_id")

    if poster_file_id:
        short_caption = "🖼️ <b>Poster attached</b>"
        await message.answer_photo(
            photo=poster_file_id,
            caption=short_caption,
        )
        await message.answer(
            preview_text,
            reply_markup=reply_markup,
        )
    else:
        await message.answer(
            preview_text,
            reply_markup=reply_markup,
        )


# --- Workflow Entrypoint ---


_RESERVED_NAV_BUTTONS = frozenset({
    "⬅️ Go Back",
    "🔙 BACK",
    "❌ CANCEL",
    "❌ Cancel",
    "🏠 Main Menu",
    "🏠 User Menu",
    "🏠 Admin Dashboard",
    "🏠 ADMIN DASHBOARD",
    "🔐 Admin Panel",
    "🎬 Add Movie",
    "✏️ Edit Movie",
    "🗑 Delete Movie",
    "🎬 Malayalam Latest Movies",
    "🌍 Malayalam Dubbed Movies",
    "📩 Movie Request",
    "📥 How to Download",
})


@router.message(
    Command("addmovie"),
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
    F.text == "🎬 Add Movie",
    StateFilter(
        None,
        CatalogueStates.MAIN_MENU,
        CatalogueStates.BROWSING_YEAR,
        CatalogueStates.BROWSING_MOVIES,
        CatalogueStates.HOW_TO_DOWNLOAD,
        AdminMgmtStates,
    ),
)
async def start_add_movie(message: Message, state: FSMContext) -> None:
    """Initiate Add Movie workflow with permission guard and audit logging."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return
        await state.clear()

        await audit_service.log_audit_event(
            session=session,
            actor_telegram_id=admin.telegram_id,
            action="movie.add_started",
            success=True,
            details="Started Add Movie workflow",
        )
        await session.commit()

        await state.set_state(MovieAddStates.waiting_for_title)
        await state.set_data({"links": []})

        prompt_text = (
            "🎬 <b>Add New Movie — Step 1/6: Title</b>\n\n"
            "Please enter the title of the movie:"
        )
        await message.answer(prompt_text, reply_markup=get_movie_cancel_keyboard())


# --- Cancellation & Restart Handlers ---


@router.message(Command("cancel"), StateFilter(MovieAddStates))
@router.message(F.text == "❌ CANCEL", StateFilter(MovieAddStates))
async def cancel_add_movie(message: Message, state: FSMContext) -> None:
    """Cancel Add Movie workflow at any stage and return to admin dashboard."""
    await state.clear()
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        await audit_service.log_audit_event(
            session=session,
            actor_telegram_id=admin.telegram_id,
            action="movie.add_cancelled",
            success=True,
            details="Cancelled Add Movie workflow",
        )
        await session.commit()

        cancel_text = (
            "❌ <b>Add Movie Cancelled</b>\n\n"
            "The workflow has been cancelled. Returning to the admin dashboard:"
        )
        await message.answer(
            cancel_text,
            reply_markup=get_admin_dashboard_keyboard(role=admin.role),
        )


@router.message(MovieAddStates.waiting_for_confirmation, F.text == "🔄 Start Over")
async def restart_add_movie(message: Message, state: FSMContext) -> None:
    """Reset data and restart Add Movie workflow from Step 1."""
    await state.clear()
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        await audit_service.log_audit_event(
            session=session,
            actor_telegram_id=admin.telegram_id,
            action="movie.add_cancelled",
            success=True,
            details="Restarted Add Movie workflow",
        )
        await session.commit()

        await state.set_state(MovieAddStates.waiting_for_title)
        await state.set_data({"links": []})

        prompt_text = (
            "🎬 <b>Add New Movie — Step 1/6: Title</b>\n\n"
            "Please enter the title of the movie:"
        )
        await message.answer(prompt_text, reply_markup=get_movie_cancel_keyboard())


# --- Step 1: Movie Title ---


@router.message(MovieAddStates.waiting_for_title, F.text)
async def process_movie_title(message: Message, state: FSMContext) -> None:
    """Validate and store movie title."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        raw_title = (message.text or "").strip()
        if not raw_title:
            await message.answer(
                "⚠️ Movie title cannot be empty. Please enter a valid movie title:",
                reply_markup=get_movie_cancel_keyboard(),
            )
            return

        if raw_title in _RESERVED_NAV_BUTTONS:
            await message.answer(
                "⚠️ That is a menu button, not a movie title. Please enter the movie title (or tap <b>❌ CANCEL</b>):",
                reply_markup=get_movie_cancel_keyboard(),
            )
            return

        if len(raw_title) > 256:
            await message.answer(
                "⚠️ Movie title cannot exceed 256 characters. Please enter a shorter title:",
                reply_markup=get_movie_cancel_keyboard(),
            )
            return

        await state.update_data(title=raw_title)
        await state.set_state(MovieAddStates.waiting_for_description)

        prompt_text = (
            f"📝 <b>Add New Movie — Step 2/6: Description</b>\n\n"
            f"Enter a synopsis or description for <b>{html.escape(raw_title)}</b>:\n\n"
            "<i>(Tap Skip below if no description is available.)</i>"
        )
        await message.answer(
            prompt_text,
            reply_markup=get_movie_skip_cancel_keyboard(
                skip_text="⏭ Skip Description",
            ),
        )


# --- Step 2: Description ---


@router.message(
    MovieAddStates.waiting_for_description,
    F.text.in_({"⏭ Skip Description", "⏭ Skip"}),
)
async def skip_movie_description(message: Message, state: FSMContext) -> None:
    """Skip movie description."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        await state.update_data(description=None)
        await state.set_state(MovieAddStates.waiting_for_year)

        prompt_text = (
            "📅 <b>Add New Movie — Step 3/6: Release Year</b>\n\n"
            "Enter the release year for the movie (e.g., 2024):"
        )
        await message.answer(prompt_text, reply_markup=get_movie_cancel_keyboard())


@router.message(MovieAddStates.waiting_for_description, F.text)
async def process_movie_description(message: Message, state: FSMContext) -> None:
    """Validate and store movie description."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        desc = (message.text or "").strip()
        if desc in _RESERVED_NAV_BUTTONS:
            await message.answer(
                "⚠️ That is a menu button, not a description. Enter a description, tap <b>⏭ Skip Description</b>, or tap <b>❌ CANCEL</b>:",
                reply_markup=get_movie_skip_cancel_keyboard(
                    skip_text="⏭ Skip Description",
                ),
            )
            return
        if len(desc) > 3000:
            await message.answer(
                "⚠️ Description is too long (maximum 3000 characters). Please enter a shorter description:",
                reply_markup=get_movie_skip_cancel_keyboard(
                    skip_text="⏭ Skip Description",
                ),
            )
            return

        await state.update_data(description=desc if desc else None)
        await state.set_state(MovieAddStates.waiting_for_year)

        prompt_text = (
            "📅 <b>Add New Movie — Step 3/6: Release Year</b>\n\n"
            "Enter the release year for the movie (e.g., 2024):"
        )
        await message.answer(prompt_text, reply_markup=get_movie_cancel_keyboard())


# --- Step 3: Release Year ---


@router.message(MovieAddStates.waiting_for_year, F.text)
async def process_movie_year(message: Message, state: FSMContext) -> None:
    """Validate and store release year."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        raw_year = (message.text or "").strip()
        if not (raw_year.isascii() and raw_year.isdigit()):
            await message.answer(
                "⚠️ Invalid release year. Please enter a valid 4-digit numeric year (e.g. 2024):",
                reply_markup=get_movie_cancel_keyboard(),
            )
            return

        year = int(raw_year)
        if not is_valid_release_year(year):
            await message.answer(
                "⚠️ Release year out of range. Year must be between 1900 and 2100 (e.g. 2024):",
                reply_markup=get_movie_cancel_keyboard(),
            )
            return

        await state.update_data(release_year=year)

        categories = await catalogue_service.get_active_categories(session)
        if not categories:
            await state.update_data(category_id=None, category_name="None")
            await state.set_state(MovieAddStates.waiting_for_poster)
            await message.answer(
                "🖼️ <b>Add New Movie — Step 5/6: Poster</b>\n\n"
                "Please upload a poster photo for the movie:\n\n"
                "<i>(Tap Skip below if no poster is available.)</i>",
                reply_markup=get_movie_skip_cancel_keyboard(
                    skip_text="⏭ Skip Poster",
                ),
            )
            return

        _, displayed_categories = build_admin_category_button_map(categories)
        await state.update_data(displayed_categories=displayed_categories)
        await state.set_state(MovieAddStates.waiting_for_category)
        prompt_text = (
            "📁 <b>Add New Movie — Step 4/6: Category</b>\n\n"
            "Select the catalogue category for this movie:"
        )
        await message.answer(
            prompt_text, reply_markup=get_movie_category_keyboard(categories)
        )


# --- Step 4: Category Selection ---


@router.message(MovieAddStates.waiting_for_category, F.text)
async def process_movie_category(message: Message, state: FSMContext) -> None:
    """Handle category selection from Reply Keyboard buttons."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        text = (message.text or "").strip()
        data = await state.get_data()
        displayed_categories = data.get("displayed_categories") or {}
        cat_id = displayed_categories.get(text)

        if cat_id is None:
            categories = await catalogue_service.get_active_categories(session)
            await message.answer(
                "⚠️ Please select a category from the menu buttons below:",
                reply_markup=get_movie_category_keyboard(categories),
            )
            return

        category = await session.get(Category, cat_id)
        if category is None or not category.is_active:
            categories = await catalogue_service.get_active_categories(session)
            _, new_map = build_admin_category_button_map(categories)
            await state.update_data(displayed_categories=new_map)
            await message.answer(
                "⚠️ Selected category does not exist or is inactive. Please choose another:",
                reply_markup=get_movie_category_keyboard(categories),
            )
            return

        await state.update_data(
            category_id=category.id, category_name=category.name
        )
        await state.set_state(MovieAddStates.waiting_for_poster)

        prompt_text = (
            "🖼️ <b>Add New Movie — Step 5/6: Poster</b>\n\n"
            "Upload or send a poster photo for this movie:\n\n"
            "<i>(Tap Skip below if no poster is available.)</i>"
        )
        await message.answer(
            prompt_text,
            reply_markup=get_movie_skip_cancel_keyboard(
                skip_text="⏭ Skip Poster",
            ),
        )


# --- Step 5: Poster Upload or Skip ---


@router.message(
    MovieAddStates.waiting_for_poster,
    F.text.in_({"⏭ Skip Poster", "⏭ Skip"}),
)
async def skip_movie_poster(message: Message, state: FSMContext) -> None:
    """Skip poster upload and display Upload Movie Files button."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        await state.update_data(poster_file_id=None)
        await state.set_state(MovieAddStates.waiting_for_upload_choice)
        await message.answer(
            "⏭ <b>Poster skipped.</b>\n\n"
            "Tap <b>📁 Upload Movie Files</b> below to upload videos or documents, or tap <b>⏭ Skip Files</b> to review and save:",
            reply_markup=get_movie_post_poster_keyboard(),
        )


@router.message(MovieAddStates.waiting_for_poster, F.photo)
async def process_movie_poster_photo(message: Message, state: FSMContext) -> None:
    """Accept and store Telegram photo file_id for the poster, then offer Upload Movie Files."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        if not message.photo:
            await message.answer(
                "⚠️ No photo detected. Please upload a photo image, or tap '⏭ Skip Poster':",
                reply_markup=get_movie_skip_cancel_keyboard(
                    skip_text="⏭ Skip Poster",
                ),
            )
            return

        photo = message.photo[-1]
        await state.update_data(poster_file_id=photo.file_id)
        await state.set_state(MovieAddStates.waiting_for_upload_choice)
        await message.answer(
            "🖼️ <b>Poster saved!</b>\n\n"
            "Tap <b>📁 Upload Movie Files</b> below to upload videos or documents, or tap <b>⏭ Skip Files</b> to review and save:",
            reply_markup=get_movie_post_poster_keyboard(),
        )


@router.message(MovieAddStates.waiting_for_poster)
async def process_invalid_poster(message: Message, state: FSMContext) -> None:
    """Handle non-photo input when poster upload is expected."""
    await message.answer(
        "⚠️ Please upload a valid photo image for the poster, or tap '⏭ Skip Poster':",
        reply_markup=get_movie_skip_cancel_keyboard(
            skip_text="⏭ Skip Poster",
        ),
    )


@router.message(
    MovieAddStates.waiting_for_upload_choice,
    F.text == "📁 Upload Movie Files",
)
async def enter_upload_files_step(message: Message, state: FSMContext) -> None:
    """Enter the Upload Movie Files step after poster."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        await _prompt_movie_files_step(message, state)


@router.message(
    MovieAddStates.waiting_for_upload_choice,
    F.text == "⏭ Skip Files",
)
async def skip_files_from_choice(message: Message, state: FSMContext) -> None:
    """Skip file upload and go straight to Review/Confirmation."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        await show_movie_preview(message, state)


@router.message(MovieAddStates.waiting_for_upload_choice)
async def invalid_upload_choice(message: Message, state: FSMContext) -> None:
    """Prompt admin to choose Upload Movie Files, Skip Files, or Cancel."""
    await message.answer(
        "⚠️ Tap <b>📁 Upload Movie Files</b> to upload files, or <b>⏭ Skip Files</b> to continue:",
        reply_markup=get_movie_post_poster_keyboard(),
    )


# --- Step 6: Upload Movie Files (Video / Document) ---


async def _prompt_movie_files_step(
    message: Message,
    state: FSMContext,
    prefix: str = "",
) -> None:
    """Transition to Upload Movie Files step and display uploaded file summary."""
    data = await state.get_data()
    media_files = list(data.get("media_files", []))
    await state.set_state(MovieAddStates.waiting_for_files)

    if not media_files:
        files_summary = "<b>📁 Files Uploaded: 0</b>"
    else:
        lines = [f"<b>📁 Files Uploaded: {len(media_files)}</b>\n"]
        for idx, mf in enumerate(media_files, 1):
            label = html.escape(str(mf.get("label") or mf.get("file_name") or f"File {idx}"))
            lines.append(f"{idx}. {label}")
        files_summary = "\n".join(lines)

    prompt_text = (
        f"{prefix}"
        "📦 <b>Upload Movie Files</b>\n\n"
        "Send Telegram <b>videos</b> or <b>documents</b> continuously (File 1 → File 2 → File 3...).\n\n"
        f"{files_summary}\n\n"
        "Tap <b>✅ DONE UPLOADING</b> when finished:"
    )
    await message.answer(
        prompt_text,
        reply_markup=get_movie_files_menu_keyboard(len(media_files)),
    )


@router.message(
    MovieAddStates.waiting_for_files,
    F.text.in_({"⏭ Skip Files", "✅ DONE UPLOADING", "✅ Done Uploading Files"}),
)
async def done_or_skip_movie_files(message: Message, state: FSMContext) -> None:
    """Finish file uploads and proceed directly to Review/Confirmation."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        lock = _get_upload_lock(message)
        async with lock:
            await show_movie_preview(message, state)


@router.message(
    MovieAddStates.waiting_for_files,
    F.text.in_({"🗑 REMOVE LAST FILE", "🗑 Remove Last File"}),
)
async def remove_last_movie_file(message: Message, state: FSMContext) -> None:
    """Remove the most recently uploaded movie file from FSM."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        lock = _get_upload_lock(message)
        async with lock:
            data = await state.get_data()
            media_files = list(data.get("media_files", []))
            if media_files:
                removed = media_files.pop()
                await state.update_data(media_files=media_files)
                lbl = html.escape(str(removed.get("label") or removed.get("file_name") or "file"))
                await _prompt_movie_files_step(
                    message, state, prefix=f"🗑️ Removed <b>{lbl}</b>.\n\n"
                )
            else:
                await _prompt_movie_files_step(message, state)


@router.message(MovieAddStates.waiting_for_files, F.video | F.document)
async def process_movie_file_upload(message: Message, state: FSMContext) -> None:
    """Accept a Telegram video or document, serialize FSM updates per-user, copy to STORAGE_CHANNEL_ID, and stay in upload screen."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        if message.video:
            media_type = "video"
            file_id = message.video.file_id
            file_unique_id = message.video.file_unique_id
            orig_name = (message.video.file_name or "").strip()
            file_name = orig_name or None
            file_size = message.video.file_size
        elif message.document:
            media_type = "document"
            file_id = message.document.file_id
            file_unique_id = message.document.file_unique_id
            orig_name = (message.document.file_name or "").strip()
            file_name = orig_name or None
            file_size = message.document.file_size
        else:
            data = await state.get_data()
            media_files = list(data.get("media_files", []))
            await message.answer(
                "⚠️ Unsupported file. Please send a Telegram video or document:",
                reply_markup=get_movie_files_menu_keyboard(len(media_files)),
            )
            return

        lock = _get_upload_lock(message)
        async with lock:
            data = await state.get_data()
            media_files = list(data.get("media_files", []))

            # Duplicate protection for Telegram retries or identical file_unique_id
            is_dup_msg = any(
                m.get("source_message_id") == message.message_id for m in media_files
            )
            is_dup_file = bool(
                file_unique_id
                and any(m.get("telegram_file_unique_id") == file_unique_id for m in media_files)
            )
            if is_dup_msg or is_dup_file:
                logger.info(
                    "Duplicate private-chat movie file upload skipped: user_id=%s msg_id=%s file_unique_id=%s",
                    message.from_user.id if message.from_user else None,
                    message.message_id,
                    file_unique_id,
                )
                return

            if len(media_files) >= MAX_FILES_PER_MOVIE:
                await message.answer(
                    f"⚠️ Maximum limit of {MAX_FILES_PER_MOVIE} files reached. Tap <b>✅ DONE UPLOADING</b> to continue.",
                    reply_markup=get_movie_files_menu_keyboard(len(media_files)),
                )
                return

            next_index = len(media_files) + 1
            # Auto-label priority: 1. original filename -> 2. original caption -> 3. "File N"
            raw_caption = (message.caption or "").strip()
            if file_name:
                auto_label = file_name[:128]
            elif raw_caption:
                auto_label = raw_caption[:128]
            else:
                auto_label = f"File {next_index}"

            storage_channel_id: int | None = None
            storage_message_id: int | None = None
            storage_copy_failed = False
            try:
                configured_channel = get_settings().STORAGE_CHANNEL_ID
            except Exception:
                configured_channel = 0

            if configured_channel and getattr(message, "bot", None) and getattr(message, "chat", None):
                try:
                    copied = await message.bot.copy_message(
                        chat_id=configured_channel,
                        from_chat_id=message.chat.id,
                        message_id=message.message_id,
                    )
                    storage_channel_id = configured_channel
                    storage_message_id = copied.message_id
                except Exception as exc:
                    storage_copy_failed = True
                    logger.warning(
                        "Failed to copy uploaded file '%s' (%s) to storage channel %s: %s",
                        auto_label,
                        media_type,
                        configured_channel,
                        exc,
                    )

            media_files.append({
                "media_type": media_type,
                "telegram_file_id": file_id,
                "telegram_file_unique_id": file_unique_id,
                "storage_channel_id": storage_channel_id,
                "storage_message_id": storage_message_id,
                "source_message_id": message.message_id,
                "caption": message.caption,
                "file_name": file_name or auto_label,
                "file_size": file_size,
                "label": auto_label,
            })
            await state.update_data(media_files=media_files)

            prefix = f"✅ Added <b>{html.escape(auto_label)}</b>.\n"
            if storage_copy_failed:
                prefix += "⚠️ Storage channel copy failed; original Telegram file ID preserved.\n"
            prefix += "\n"
            await _prompt_movie_files_step(
                message,
                state,
                prefix=prefix,
            )


@router.message(MovieAddStates.waiting_for_files)
async def process_invalid_movie_file(message: Message, state: FSMContext) -> None:
    """Reject non-media messages during Upload Movie Files step."""
    data = await state.get_data()
    media_files = list(data.get("media_files", []))
    await message.answer(
        "⚠️ Please send a Telegram <b>video</b> or <b>document</b> file, or tap <b>✅ DONE UPLOADING</b>:",
        reply_markup=get_movie_files_menu_keyboard(len(media_files)),
    )


# --- Step 7: Confirmation & Database Insertion ---


@router.message(MovieAddStates.waiting_for_confirmation, F.text == "✅ Confirm & Save")
async def confirm_and_save_movie(message: Message, state: FSMContext) -> None:
    """Final confirmation: rechecks permissions, validates data, and saves to database."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        current_state = await state.get_state()
        if current_state != MovieAddStates.waiting_for_confirmation.state:
            await message.answer("This action has expired or already completed.")
            return

        data = await state.get_data()
        await state.clear()

        success, msg, movie = await movie_admin_service.create_movie(
            session=session,
            actor_telegram_id=admin.telegram_id,
            data=data,
        )

        if not success or movie is None:
            err_text = (
                f"❌ <b>Failed to Add Movie</b>\n\n"
                f"Error: {html.escape(msg)}\n\n"
                "Please check the details and try again."
            )
            await message.answer(
                err_text,
                reply_markup=get_admin_dashboard_keyboard(role=admin.role),
            )
            return

        success_text = (
            "🎉 <b>Movie Successfully Added!</b>\n\n"
            f"🎬 <b>Title:</b> {html.escape(movie.title)}\n"
            f"📅 <b>Year:</b> {html.escape(str(movie.release_year or 'N/A'))}\n"
            f"🆔 <b>Database ID:</b> <code>{html.escape(str(movie.id))}</code>\n"
            f"📦 <b>Files:</b> {len(data.get('media_files', []))} attached\n"
            f"🟢 <b>Status:</b> Active in catalogue\n\n"
            "The movie is now visible in the catalogue."
        )

        await message.answer(
            success_text,
            reply_markup=get_movie_created_keyboard(movie.id),
        )


@router.message(MovieAddStates.waiting_for_confirmation)
async def invalid_confirm_choice(message: Message, state: FSMContext) -> None:
    await message.answer(
        "⚠️ Please choose <b>✅ Confirm & Save</b>, <b>🔄 Start Over</b>, or <b>❌ CANCEL</b>:",
        reply_markup=get_movie_confirm_keyboard(),
    )
