"""Admin Edit Movie FSM handlers for Phase 4B.2.

Implements the conversational workflow for editing existing movies:
1. Search & selection by title with pagination.
2. Edit Menu Hub displaying current values and field selection.
3. Editing individual fields:
   - Title (required, trimmed, <= 256 chars)
   - Description (optional, <= 3000 chars, clear option)
   - Release year (numeric, 1900-2100)
   - Category (select from active categories)
   - Poster (replace with photo, remove, keep)
   - Links (add, edit, remove, change type/label/url, capped at MAX_LINKS_PER_MOVIE)
4. Review & Confirmation preview with changed field highlights.
5. Transactional service persistence via `movie_admin_service.update_movie`.
6. Structured audit logging (`movie.edit_started`, `movie.edit_cancelled`, `movie.edit_failed`, `movie.edit_success`).
"""

from __future__ import annotations

import html
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from app.core.constants import AdminPermission, MAX_LINKS_PER_MOVIE
from app.core.guards import guard_admin
from app.core.logging import get_logger
from app.database.connection import get_session
from app.database.models import Category
from app.database.models.movie_link import VALID_LINK_TYPES, validate_url
from app.keyboards.admin_menu import (
    build_admin_category_button_map,
    build_edit_link_button_map,
    build_edit_movie_button_map,
    get_admin_dashboard_keyboard,
    get_movie_edit_category_keyboard,
    get_movie_edit_confirm_keyboard,
    get_movie_edit_field_keyboard,
    get_movie_edit_link_type_keyboard,
    get_movie_edit_links_menu_keyboard,
    get_movie_edit_menu_keyboard,
    get_movie_edit_poster_keyboard,
    get_movie_edit_search_keyboard,
    get_movie_edit_search_results_keyboard,
    get_movie_edit_single_link_keyboard,
    get_movie_edit_success_keyboard,
)
from app.services import audit_service, catalogue_service, movie_admin_service
from app.states.admin import AdminMgmtStates
from app.states.catalogue import CatalogueStates
from app.states.movie import MovieEditStates
from app.utils.validators import is_valid_release_year

logger = get_logger(__name__)
router = Router(name="admin_movie_edit")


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


def _build_fallback_edit_preview(data: dict[str, Any], max_length: int) -> str:
    """Construct a guaranteed valid-HTML fallback preview for Edit Movie."""
    if max_length <= 0:
        return ""
    if max_length < 7:
        return "Movie"[:max_length]
    if max_length < 24:
        return "🎬 Movie"[:max_length]
    if max_length < 80:
        return "✏️ <b>Movie Edit</b>"

    raw_title = str(data.get("title", "Untitled"))
    raw_desc = data.get("description")
    raw_year = data.get("release_year")
    raw_cat = data.get("category_name")
    poster_id = data.get("poster_file_id")
    poster_action = data.get("poster_action", "keep")
    links = data.get("links", [])

    if max_length >= 300:
        header = "✏️ <b>Movie Edit Review</b>\n\n"
        footer = "\n\n⚠️ Please review modifications before confirming."
    elif max_length >= 160:
        header = "✏️ <b>Movie Edit</b>\n\n"
        footer = "\n\n⚠️ Please review."
    else:
        header = "✏️ <b>Edit</b>\n"
        footer = ""

    year_line = f"\n• <b>Year:</b> {html.escape(str(raw_year))}" if raw_year else ""
    poster_line = (
        f"\n• <b>Poster:</b> {poster_action.title()} 🖼️" if (poster_id or poster_action == "remove") else ""
    )
    links_line = f"\n• <b>Links:</b> {len(links)} link(s)" if links else ""

    title_label = "• <b>Title:</b> "
    fixed_parts = header + title_label

    if len(fixed_parts) + 15 > max_length:
        header = "✏️ <b>Edit:</b> "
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
        return "✏️ <b>Movie Edit</b>"[:max_length] if max_length >= 24 else "🎬 Movie"[:max_length]

    return result


def format_movie_edit_preview_text(
    data: dict[str, Any],
    max_length: int = 3900,
) -> str:
    """Format full preview text for Edit Movie review with change tags."""
    raw_title = data.get("title", "Untitled")
    orig_title = data.get("orig_title")
    title_changed = orig_title is not None and raw_title != orig_title

    raw_year = data.get("release_year")
    orig_year = data.get("orig_release_year")
    year_changed = orig_year != raw_year

    raw_cat_name = data.get("category_name")
    orig_cat_name = data.get("orig_category_name")
    cat_changed = orig_cat_name != raw_cat_name

    poster_action = data.get("poster_action", "keep")
    poster_id = data.get("poster_file_id")

    links = data.get("links", [])
    orig_links = data.get("orig_links", [])
    links_changed = len(links) != len(orig_links) or links != orig_links

    raw_desc = data.get("description")
    orig_desc = data.get("orig_description")
    desc_changed = orig_desc != raw_desc

    title_tag = " <i>[CHANGED]</i>" if title_changed else ""
    year_tag = " <i>[CHANGED]</i>" if year_changed else ""
    cat_tag = " <i>[CHANGED]</i>" if cat_changed else ""
    desc_tag = " <i>[CHANGED]</i>" if desc_changed else ""
    links_tag = " <i>[CHANGED]</i>" if links_changed else ""

    if poster_action == "replace":
        poster_status = "Replaced 🖼️ <i>[CHANGED]</i>"
    elif poster_action == "remove":
        poster_status = "Removed 🗑️ <i>[CHANGED]</i>"
    elif poster_id:
        poster_status = "Attached 🖼️"
    else:
        poster_status = "Not provided"

    title_escaped = html.escape(str(raw_title))
    year_escaped = html.escape(str(raw_year)) if raw_year else "<i>Not provided</i>"
    cat_name_escaped = (
        html.escape(str(raw_cat_name)) if raw_cat_name else "<i>Not provided</i>"
    )

    header_text = (
        "✏️ <b>Movie Edit Review</b>\n\n"
        f"• <b>Title:</b> {title_escaped}{title_tag}\n"
        f"• <b>Year:</b> {year_escaped}{year_tag}\n"
        f"• <b>Category:</b> {cat_name_escaped}{cat_tag}\n"
        f"• <b>Poster:</b> {poster_status}"
    )
    footer_text = "\n\n⚠️ Please review the modifications above before confirming."

    # Links formatting
    if not links:
        chosen_links = f"\n\n<b>Links:</b> <i>None</i>{links_tag}"
    else:
        lines_full = [f"\n\n<b>Links ({len(links)}):</b>{links_tag}"]
        for lk in links:
            l_type = html.escape(str(lk.get("link_type", "WATCH")))
            l_label = html.escape(str(lk.get("label", "Link")))
            l_url = html.escape(str(lk.get("url", "")))
            lines_full.append(f"• [{l_type}] {l_label}: <code>{l_url}</code>")
        links_full = "\n".join(lines_full)

        lines_compact = [
            f"\n\n<b>Links ({len(links)}):</b>{links_tag}\n"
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

        lines_summary = [
            f"\n\n<b>Links ({len(links)}):</b>{links_tag}\n"
            "<i>(Full URLs saved to database — omitted in preview to fit message limit)</i>"
        ]
        for lk in links:
            l_type = html.escape(str(lk.get("link_type", "WATCH")))
            raw_label = str(lk.get("label", "Link"))
            disp_label = raw_label[:40] + "..." if len(raw_label) > 40 else raw_label
            lines_summary.append(f"• [{l_type}] {html.escape(disp_label)}")
        links_summary = "\n".join(lines_summary)

        links_minimal = (
            f"\n\n<b>Links:</b> {len(links)} link(s) attached{links_tag}\n"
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
        desc_escaped = f"<i>Not provided</i>{desc_tag}"
        if len(desc_escaped) > avail_for_desc:
            desc_escaped = "None"
    else:
        full_desc_escaped = f"{html.escape(str(raw_desc))}{desc_tag}"
        if len(full_desc_escaped) <= avail_for_desc:
            desc_escaped = full_desc_escaped
        else:
            s_long = f"... <i>(truncated for preview — full description saved)</i>{desc_tag}"
            s_short = f"... <i>(truncated for preview)</i>{desc_tag}"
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

    desc_line = f"\n• <b>Description:</b> {desc_escaped}"
    preview_text = f"{header_text}{desc_line}{chosen_links}{footer_text}"

    if len(preview_text) > max_length:
        return _build_fallback_edit_preview(data, max_length)

    return preview_text


def format_manage_links_text(
    links: list[dict[str, Any]], max_length: int = 3900
) -> str:
    """Format the manage links menu text safely within Telegram message limits.

    Displays:
    - Link number
    - Type
    - Label (safely escaped, bounded)
    - Shortened URL (full URL is shown when inspecting an individual link)

    Guarantees that the final rendered message length <= max_length and is valid HTML.
    """
    if max_length <= 0:
        return ""
    if max_length < 30:
        return "🔗 Links"[:max_length]

    header = f"🔗 <b>Manage Movie Links</b> ({len(links)}/{MAX_LINKS_PER_MOVIE})\n\n"
    if not links:
        empty_msg = header + "<i>No links currently configured.</i>\n\nClick below to add a link:"
        return empty_msg if len(empty_msg) <= max_length else "🔗 <b>Manage Movie Links</b>"

    footer = "\nClick a link below to edit/delete it, or add a new link:"

    base_len = len(header) + len(footer)
    if base_len >= max_length:
        header = "🔗 <b>Manage Links</b>\n\n"
        footer = ""
        base_len = len(header)

    avail_for_items = max(0, max_length - base_len)
    item_lines: list[str] = []
    per_item_budget = max(40, avail_for_items // max(1, len(links)))

    for idx, lk in enumerate(links, 1):
        l_type = html.escape(str(lk.get("link_type", "WATCH")).strip())
        raw_label = str(lk.get("label", "Link")).strip()
        raw_url = str(lk.get("url", "")).strip()

        if len(raw_url) > 35:
            short_url = _safe_escape_prefix(raw_url, 32, suffix="...")
        else:
            short_url = html.escape(raw_url)

        safe_label = _safe_escape_prefix(raw_label, 40, suffix="...")
        line = f"{idx}. [{l_type}] {safe_label}: <code>{short_url}</code>"

        if len(line) > per_item_budget:
            safe_label = _safe_escape_prefix(raw_label, 20, suffix="...")
            short_url = _safe_escape_prefix(raw_url, 20, suffix="...")
            line = f"{idx}. [{l_type}] {safe_label}: <code>{short_url}</code>"

        item_lines.append(line)

    full_text = header + "\n".join(item_lines) + footer
    if len(full_text) <= max_length:
        return full_text

    kept_lines: list[str] = list(item_lines)
    notice = ""
    full_text = header + "\n".join(kept_lines) + footer

    while len(full_text) > max_length and kept_lines:
        kept_lines.pop()
        notice = (
            f"\n<i>... and {len(links) - len(kept_lines)} more link(s)</i>"
            if len(kept_lines) < len(links)
            else ""
        )
        full_text = header + "\n".join(kept_lines) + notice + footer

    if len(full_text) <= max_length:
        return full_text

    # Tiny limit fallback
    if max_length >= 24:
        return "🔗 <b>Links</b>"[:max_length]
    return "Links"[:max_length]


_LINK_TYPE_TEXT_MAP = {
    "👁️ Watch": "WATCH",
    "📥 Download": "DOWNLOAD",
    "📱 Telegram": "TELEGRAM",
    "🔍 Search Bot": "SEARCH_BOT",
    "🌐 Other": "OTHER",
}


# --- Edit Movie Entrypoint ---


@router.message(
    Command("editmovie"),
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
    F.text == "✏️ Edit Movie",
    StateFilter(
        None,
        CatalogueStates.MAIN_MENU,
        CatalogueStates.BROWSING_YEAR,
        CatalogueStates.BROWSING_MOVIES,
        CatalogueStates.HOW_TO_DOWNLOAD,
        AdminMgmtStates,
    ),
)
async def start_edit_movie(message: Message, state: FSMContext) -> None:
    """Initiate Edit Movie search workflow."""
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
            action="movie.edit_started",
            success=True,
            details="Started Edit Movie workflow",
        )
        await session.commit()

        await state.set_state(MovieEditStates.waiting_for_search_query)
        prompt_text = (
            "✏️ <b>Edit Movie — Search</b>\n\n"
            "Please enter the title (or partial title) of the movie you want to edit:"
        )
        await message.answer(prompt_text, reply_markup=get_movie_edit_search_keyboard())


# --- Cancellation Handler ---


@router.message(Command("cancel"), StateFilter(MovieEditStates))
@router.message(F.text == "❌ CANCEL", StateFilter(MovieEditStates))
async def cancel_edit_movie(message: Message, state: FSMContext) -> None:
    """Cancel Edit Movie workflow, clear FSM state, and return to dashboard."""
    current_state = await state.get_state()
    data = await state.get_data()
    movie_id = data.get("movie_id")
    await state.clear()

    async with get_session() as session:
        admin = await guard_admin(message, session)
        if admin:
            details = f"Cancelled Edit Movie workflow (last_state={current_state}, movie_id={movie_id})"
            await audit_service.log_audit_event(
                session=session,
                actor_telegram_id=admin.telegram_id,
                action="movie.edit_cancelled",
                success=True,
                details=details,
            )
            await session.commit()
            dashboard_kb = get_admin_dashboard_keyboard(admin.role)
        else:
            dashboard_kb = None

        text = "❌ <b>Edit Movie workflow cancelled.</b> Returning to Admin Dashboard."
        await message.answer(text, reply_markup=dashboard_kb)


# --- Step 1: Search & Pagination ---


async def _send_edit_search_results(
    message: Message, state: FSMContext, query: str, page: int
) -> None:
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        res = await movie_admin_service.search_movies_for_admin(
            session=session,
            query=query,
            page=page,
            page_size=6,
        )

        if res.total_count == 0:
            await state.update_data(search_query=query, current_page=1, displayed_edit_movies={})
            await state.set_state(MovieEditStates.waiting_for_search_query)
            prompt = (
                f"🔍 <b>No movies found matching</b> '<code>{html.escape(query)}</code>'.\n\n"
                "Please try another search title or tap ❌ CANCEL:"
            )
            await message.answer(prompt, reply_markup=get_movie_edit_search_keyboard())
            return

        _, displayed_movies = build_edit_movie_button_map(res.items)
        await state.update_data(
            search_query=query,
            current_page=res.page,
            displayed_edit_movies=displayed_movies,
        )
        await state.set_state(MovieEditStates.selecting_movie)
        reply_markup = get_movie_edit_search_results_keyboard(
            movies=res.items,
            page=res.page,
            total_pages=res.total_pages,
        )
        text = (
            f"🎬 <b>Select a Movie to Edit</b> (Page {res.page}/{res.total_pages})\n"
            f"Found <b>{res.total_count}</b> result(s) for '<code>{html.escape(query)}</code>':\n\n"
            "Tap a movie button below to edit its details:"
        )
        await message.answer(text, reply_markup=reply_markup)


@router.message(MovieEditStates.waiting_for_search_query)
async def process_search_query(message: Message, state: FSMContext) -> None:
    """Process search text and display paginated matching movies."""
    clean_query = (message.text or "").strip()
    if not clean_query:
        await message.answer(
            "⚠️ Search query cannot be empty. Please enter a movie title to search:",
            reply_markup=get_movie_edit_search_keyboard(),
        )
        return
    await _send_edit_search_results(message, state, clean_query, page=1)


@router.message(
    MovieEditStates.selecting_movie,
    F.text.in_({"⬅️ Previous", "➡️ Next"}),
)
async def process_search_pagination(message: Message, state: FSMContext) -> None:
    """Handle pagination across search results."""
    data = await state.get_data()
    query = (data.get("search_query") or "").strip()
    if not query:
        await state.set_state(MovieEditStates.waiting_for_search_query)
        await message.answer(
            "⚠️ Search session expired. Please enter the movie title to search again:",
            reply_markup=get_movie_edit_search_keyboard(),
        )
        return
    current_page = data.get("current_page", 1)
    if not isinstance(current_page, int) or current_page < 1:
        current_page = 1
    target_page = max(1, current_page - 1) if message.text == "⬅️ Previous" else current_page + 1
    await _send_edit_search_results(message, state, query, page=target_page)


@router.message(MovieEditStates.selecting_movie, F.text == "🔍 New Search")
async def process_new_search(message: Message, state: FSMContext) -> None:
    """Prompt for a fresh search query."""
    await state.set_state(MovieEditStates.waiting_for_search_query)
    prompt_text = (
        "✏️ <b>Edit Movie — Search</b>\n\n"
        "Please enter the title (or partial title) of the movie you want to edit:"
    )
    await message.answer(prompt_text, reply_markup=get_movie_edit_search_keyboard())


# --- Step 2: Movie Selection & Loading ---


@router.message(MovieEditStates.selecting_movie, F.text)
async def process_movie_selection(message: Message, state: FSMContext) -> None:
    """Load the selected movie into FSM state and display the Edit Menu Hub."""
    text = (message.text or "").strip()
    data = await state.get_data()
    displayed = data.get("displayed_edit_movies") or {}
    movie_id = displayed.get(text)

    if movie_id is None:
        await message.answer("⚠️ Please select a movie from the menu buttons below.")
        await _send_edit_search_results(
            message, state, data.get("search_query", ""), page=data.get("current_page", 1)
        )
        return

    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        movie, links, category = await movie_admin_service.get_movie_for_edit(
            session=session,
            movie_id=movie_id,
        )

        if movie is None:
            await message.answer(
                "⚠️ The selected movie is not available. Please search again:",
                reply_markup=get_movie_edit_search_keyboard(),
            )
            await state.set_state(MovieEditStates.waiting_for_search_query)
            return

        links_data = [
            {
                "id": lk.id,
                "link_type": lk.link_type,
                "label": lk.label,
                "url": lk.url,
            }
            for lk in links
        ]

        await state.set_state(MovieEditStates.editing_menu)
        await state.set_data({
            "movie_id": movie.id,
            "orig_title": movie.title,
            "title": movie.title,
            "orig_description": movie.description,
            "description": movie.description,
            "orig_release_year": movie.release_year,
            "release_year": movie.release_year,
            "orig_category_id": movie.category_id,
            "category_id": movie.category_id,
            "orig_category_name": category.name if category else None,
            "category_name": category.name if category else None,
            "orig_poster_file_id": movie.poster_file_id,
            "poster_file_id": movie.poster_file_id,
            "poster_action": "keep",
            "orig_links": [dict(lk) for lk in links_data],
            "links": [dict(lk) for lk in links_data],
        })

        await show_movie_edit_menu(message, state)


# --- Step 3: Edit Menu Hub ---


async def show_movie_edit_menu(message: Message, state: FSMContext) -> None:
    """Render the central Edit Menu Hub with current values and modification options."""
    await state.set_state(MovieEditStates.editing_menu)
    data = await state.get_data()

    movie_id = data.get("movie_id", "N/A")
    raw_title = data.get("title", "Untitled")
    orig_title = data.get("orig_title")
    title_changed = orig_title is not None and raw_title != orig_title

    raw_year = data.get("release_year")
    orig_year = data.get("orig_release_year")
    year_changed = orig_year != raw_year

    raw_cat_name = data.get("category_name")
    orig_cat_name = data.get("orig_category_name")
    cat_changed = orig_cat_name != raw_cat_name

    poster_action = data.get("poster_action", "keep")
    poster_id = data.get("poster_file_id")

    links = data.get("links", [])
    orig_links = data.get("orig_links", [])
    links_changed = len(links) != len(orig_links) or links != orig_links

    raw_desc = data.get("description")
    orig_desc = data.get("orig_description")
    desc_changed = orig_desc != raw_desc

    title_mark = " 🟢 (Modified)" if title_changed else ""
    year_mark = " 🟢 (Modified)" if year_changed else ""
    cat_mark = " 🟢 (Modified)" if cat_changed else ""
    desc_mark = " 🟢 (Modified)" if desc_changed else ""
    links_mark = " 🟢 (Modified)" if links_changed else ""

    if poster_action == "replace":
        poster_status = "Replaced 🖼️ 🟢 (Modified)"
    elif poster_action == "remove":
        poster_status = "Removed 🗑️ 🟢 (Modified)"
    elif poster_id:
        poster_status = "Attached 🖼️"
    else:
        poster_status = "Not provided"

    desc_display = (
        f"{html.escape(raw_desc[:40])}..." if raw_desc and len(raw_desc) > 40
        else (html.escape(raw_desc) if raw_desc else "<i>None</i>")
    )

    text = (
        f"✏️ <b>Edit Movie:</b> <b>{html.escape(str(raw_title))}</b> (ID: <code>{movie_id}</code>)\n\n"
        f"• <b>Title:</b> {html.escape(str(raw_title))}{title_mark}\n"
        f"• <b>Year:</b> {html.escape(str(raw_year or 'N/A'))}{year_mark}\n"
        f"• <b>Category:</b> {html.escape(str(raw_cat_name or 'N/A'))}{cat_mark}\n"
        f"• <b>Description:</b> {desc_display}{desc_mark}\n"
        f"• <b>Poster:</b> {poster_status}\n"
        f"• <b>Links:</b> {len(links)} link(s){links_mark}\n\n"
        "Select a field to edit, or proceed to Review & Save:"
    )

    await message.answer(text, reply_markup=get_movie_edit_menu_keyboard(str(raw_title)))


# --- Step 4: Field Editing Handlers ---


# 1. Title
@router.message(MovieEditStates.editing_menu, F.text == "📝 Title")
async def start_edit_field_title(message: Message, state: FSMContext) -> None:
    """Prompt to edit movie title."""
    await state.set_state(MovieEditStates.editing_title)
    data = await state.get_data()
    current = data.get("title", "Untitled")

    text = (
        "📝 <b>Edit Movie Title</b>\n\n"
        f"<b>Current Title:</b> {html.escape(str(current))}\n\n"
        "Please enter the new movie title (or tap Keep Current):"
    )
    await message.answer(text, reply_markup=get_movie_edit_field_keyboard("title"))


@router.message(
    MovieEditStates.editing_title,
    F.text.in_({"⏭ Keep Current", "🔙 Back to Edit Menu"}),
)
async def keep_edit_title(message: Message, state: FSMContext) -> None:
    await show_movie_edit_menu(message, state)


@router.message(MovieEditStates.editing_title)
async def process_edit_title(message: Message, state: FSMContext) -> None:
    """Process updated movie title with strict validation."""
    clean_title = (message.text or "").strip()
    if clean_title in {
        "⬅️ Go Back",
        "🔙 BACK",
        "🏠 Main Menu",
        "🏠 User Menu",
        "🏠 Admin Dashboard",
        "🏠 ADMIN DASHBOARD",
        "🎬 Add Movie",
        "✏️ Edit Movie",
        "🗑 Delete Movie",
    }:
        await message.answer(
            "⚠️ That is a menu button, not a movie title. Please enter a valid title or tap Keep Current:",
            reply_markup=get_movie_edit_field_keyboard("title"),
        )
        return
    if not clean_title:
        await message.answer(
            "⚠️ Movie title cannot be empty. Please enter a valid title:",
            reply_markup=get_movie_edit_field_keyboard("title"),
        )
        return
    if len(clean_title) > 256:
        await message.answer(
            "⚠️ Movie title cannot exceed 256 characters. Please enter a shorter title:",
            reply_markup=get_movie_edit_field_keyboard("title"),
        )
        return

    await state.update_data(title=clean_title)
    await show_movie_edit_menu(message, state)


# 2. Description
@router.message(MovieEditStates.editing_menu, F.text == "📄 Description")
async def start_edit_field_description(message: Message, state: FSMContext) -> None:
    """Prompt to edit movie description."""
    await state.set_state(MovieEditStates.editing_description)
    data = await state.get_data()
    current = data.get("description")
    current_desc = html.escape(current) if current else "<i>Not set</i>"

    text = (
        "📄 <b>Edit Movie Description</b>\n\n"
        f"<b>Current Description:</b>\n{current_desc}\n\n"
        "Please enter the new description (max 3000 chars), or choose an action:"
    )
    await message.answer(
        text,
        reply_markup=get_movie_edit_field_keyboard(
            "description", allow_clear=bool(current)
        ),
    )


@router.message(
    MovieEditStates.editing_description,
    F.text.in_({"⏭ Keep Current", "🔙 Back to Edit Menu"}),
)
async def keep_edit_description(message: Message, state: FSMContext) -> None:
    await show_movie_edit_menu(message, state)


@router.message(MovieEditStates.editing_description, F.text == "🗑️ Clear")
async def clear_edit_description(message: Message, state: FSMContext) -> None:
    await state.update_data(description=None)
    await message.answer("✅ Description cleared.")
    await show_movie_edit_menu(message, state)


@router.message(MovieEditStates.editing_description)
async def process_edit_description(message: Message, state: FSMContext) -> None:
    """Process updated movie description with strict non-text protection."""
    if message.text is None:
        await message.answer(
            "⚠️ Please send a text description, or tap <b>⏭ Keep Current</b> / <b>🗑️ Clear</b>:",
            reply_markup=get_movie_edit_field_keyboard("description", allow_clear=True),
        )
        return

    clean_desc = message.text.strip()
    if not clean_desc:
        await message.answer(
            "⚠️ Description text cannot be only whitespace. To remove it, tap <b>🗑️ Clear</b>:",
            reply_markup=get_movie_edit_field_keyboard("description", allow_clear=True),
        )
        return

    if len(clean_desc) > 3000:
        await message.answer(
            f"⚠️ Description is too long ({len(clean_desc)} chars). Limit is 3000 characters:",
            reply_markup=get_movie_edit_field_keyboard("description", allow_clear=True),
        )
        return

    await state.update_data(description=clean_desc)
    await show_movie_edit_menu(message, state)


# 3. Release Year
@router.message(MovieEditStates.editing_menu, F.text == "📅 Year")
async def start_edit_field_year(message: Message, state: FSMContext) -> None:
    """Prompt to edit release year."""
    await state.set_state(MovieEditStates.editing_year)
    data = await state.get_data()
    current = data.get("release_year", "Not set")

    text = (
        "📅 <b>Edit Release Year</b>\n\n"
        f"<b>Current Year:</b> {html.escape(str(current))}\n\n"
        "Please enter the new release year (e.g. 2024), or tap Keep Current:"
    )
    await message.answer(text, reply_markup=get_movie_edit_field_keyboard("year"))


@router.message(
    MovieEditStates.editing_year,
    F.text.in_({"⏭ Keep Current", "🔙 Back to Edit Menu"}),
)
async def keep_edit_year(message: Message, state: FSMContext) -> None:
    await show_movie_edit_menu(message, state)


@router.message(MovieEditStates.editing_year)
async def process_edit_year(message: Message, state: FSMContext) -> None:
    """Process updated release year with integer & range validation."""
    text = (message.text or "").strip()
    if not (text.isascii() and text.isdigit()):
        await message.answer(
            "⚠️ Please enter a valid 4-digit numeric year (e.g. 2024):",
            reply_markup=get_movie_edit_field_keyboard("year"),
        )
        return

    year = int(text)
    if not is_valid_release_year(year):
        await message.answer(
            f"⚠️ Release year must be between 1900 and 2100. Entered: {year}:",
            reply_markup=get_movie_edit_field_keyboard("year"),
        )
        return

    await state.update_data(release_year=year)
    await show_movie_edit_menu(message, state)


# 4. Category
@router.message(MovieEditStates.editing_menu, F.text == "📁 Category")
async def start_edit_field_category(message: Message, state: FSMContext) -> None:
    """Prompt to select a new category."""
    await state.set_state(MovieEditStates.editing_category)
    data = await state.get_data()
    current_cat_name = data.get("category_name", "None")

    async with get_session() as session:
        categories = await catalogue_service.get_active_categories(session)
        _, displayed_categories = build_admin_category_button_map(categories)
        await state.update_data(displayed_categories=displayed_categories)
        text = (
            "📁 <b>Edit Movie Category</b>\n\n"
            f"<b>Current Category:</b> {html.escape(str(current_cat_name))}\n\n"
            "Select a new category below, or tap Keep Current:"
        )
        await message.answer(
            text, reply_markup=get_movie_edit_category_keyboard(categories)
        )


@router.message(
    MovieEditStates.editing_category,
    F.text.in_({"⏭ Keep Current", "🔙 Back to Edit Menu"}),
)
async def keep_edit_category(message: Message, state: FSMContext) -> None:
    await show_movie_edit_menu(message, state)


@router.message(MovieEditStates.editing_category, F.text)
async def process_edit_category(message: Message, state: FSMContext) -> None:
    """Apply newly selected category."""
    text = (message.text or "").strip()
    data = await state.get_data()
    displayed_categories = data.get("displayed_categories") or {}
    cat_id = displayed_categories.get(text)

    async with get_session() as session:
        if cat_id is None:
            categories = await catalogue_service.get_active_categories(session)
            await message.answer(
                "⚠️ Please select a category from the buttons below:",
                reply_markup=get_movie_edit_category_keyboard(categories),
            )
            return

        cat = await session.get(Category, cat_id)
        if cat is None or not cat.is_active:
            categories = await catalogue_service.get_active_categories(session)
            _, new_map = build_admin_category_button_map(categories)
            await state.update_data(displayed_categories=new_map)
            await message.answer(
                "⚠️ Selected category does not exist or is inactive:",
                reply_markup=get_movie_edit_category_keyboard(categories),
            )
            return

        await state.update_data(category_id=cat.id, category_name=cat.name)
        await message.answer(f"✅ Category set to {html.escape(cat.name)}!")
        await show_movie_edit_menu(message, state)


# 5. Poster
@router.message(MovieEditStates.editing_menu, F.text == "🖼️ Poster")
async def start_edit_field_poster(message: Message, state: FSMContext) -> None:
    """Prompt to replace or remove movie poster."""
    await state.set_state(MovieEditStates.editing_poster)
    data = await state.get_data()
    poster_id = data.get("poster_file_id")
    poster_action = data.get("poster_action", "keep")

    status = (
        "Replaced 🖼️" if poster_action == "replace"
        else ("Removed 🗑️" if poster_action == "remove"
              else ("Attached 🖼️" if poster_id else "None"))
    )

    text = (
        "🖼️ <b>Edit Movie Poster</b>\n\n"
        f"<b>Current Poster Status:</b> {status}\n\n"
        "Please send a new photo to replace the poster, or choose an action:"
    )
    await message.answer(
        text, reply_markup=get_movie_edit_poster_keyboard(has_poster=bool(poster_id))
    )


@router.message(
    MovieEditStates.editing_poster,
    F.text.in_({"⏭ Keep Current", "🔙 Back to Edit Menu"}),
)
async def keep_edit_poster(message: Message, state: FSMContext) -> None:
    await show_movie_edit_menu(message, state)


@router.message(MovieEditStates.editing_poster, F.text == "🗑️ Remove Poster")
async def remove_edit_poster(message: Message, state: FSMContext) -> None:
    await state.update_data(poster_file_id=None, poster_action="remove")
    await message.answer("✅ Poster marked for removal.")
    await show_movie_edit_menu(message, state)


@router.message(MovieEditStates.editing_poster, F.photo)
async def process_edit_poster_photo(message: Message, state: FSMContext) -> None:
    """Capture replacement poster photo."""
    photo = message.photo[-1]
    await state.update_data(poster_file_id=photo.file_id, poster_action="replace")
    await message.answer("✅ Poster photo captured!")
    await show_movie_edit_menu(message, state)


@router.message(MovieEditStates.editing_poster)
async def process_edit_poster_invalid(message: Message, state: FSMContext) -> None:
    """Handle non-photo messages during poster editing."""
    data = await state.get_data()
    keyboard = get_movie_edit_poster_keyboard(has_poster=bool(data.get("poster_file_id")))
    await message.answer(
        "⚠️ Please send an image photo file to replace the poster, or use the buttons below:",
        reply_markup=keyboard,
    )


# 6. Links Management
async def show_edit_links_menu(message: Message, state: FSMContext) -> None:
    """Display links management menu via Reply Keyboard."""
    await state.set_state(MovieEditStates.managing_links)
    data = await state.get_data()
    links = data.get("links", [])
    _, displayed_links = build_edit_link_button_map(links)
    await state.update_data(displayed_edit_links=displayed_links)

    text = format_manage_links_text(links)
    await message.answer(text, reply_markup=get_movie_edit_links_menu_keyboard(links))


@router.message(MovieEditStates.editing_menu, F.text == "🔗 Links")
async def start_manage_links_menu(message: Message, state: FSMContext) -> None:
    await show_edit_links_menu(message, state)


@router.message(
    MovieEditStates.managing_links,
    F.text.in_({"✅ Keep / Done", "🔙 Back to Edit Menu"}),
)
async def done_manage_links(message: Message, state: FSMContext) -> None:
    await show_movie_edit_menu(message, state)


@router.message(MovieEditStates.managing_links, F.text == "➕ Add Link")
async def start_add_link_in_edit(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    links = data.get("links", [])
    if len(links) >= MAX_LINKS_PER_MOVIE:
        await message.answer(
            f"⚠️ Maximum link limit reached ({MAX_LINKS_PER_MOVIE} links).",
            reply_markup=get_movie_edit_links_menu_keyboard(links),
        )
        return

    await state.set_state(MovieEditStates.adding_link_type)
    await message.answer(
        "🔗 <b>Add New Link — Step 1/3: Type</b>\n\nPlease select the link type:",
        reply_markup=get_movie_edit_link_type_keyboard(),
    )


@router.message(MovieEditStates.managing_links, F.text)
async def select_link_in_edit(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    data = await state.get_data()
    displayed = data.get("displayed_edit_links") or {}
    idx = displayed.get(text)
    links = data.get("links", [])

    if idx is None or idx < 0 or idx >= len(links):
        await message.answer(
            "⚠️ Please select a link or action from the buttons below:",
            reply_markup=get_movie_edit_links_menu_keyboard(links),
        )
        return

    await state.set_state(MovieEditStates.managing_single_link)
    await state.update_data(editing_link_idx=idx)
    await show_single_link_detail(message, state, idx)


async def show_single_link_detail(
    message: Message, state: FSMContext, idx: int
) -> None:
    data = await state.get_data()
    links = data.get("links", [])
    if idx < 0 or idx >= len(links):
        await show_edit_links_menu(message, state)
        return

    lk = links[idx]
    text = (
        f"🔗 <b>Edit Link #{idx + 1}</b>\n\n"
        f"• <b>Type:</b> {html.escape(lk['link_type'])}\n"
        f"• <b>Label:</b> {html.escape(lk['label'])}\n"
        f"• <b>URL:</b> <code>{html.escape(lk['url'])}</code>\n\n"
        "Choose an action below:"
    )
    await state.set_state(MovieEditStates.managing_single_link)
    await message.answer(text, reply_markup=get_movie_edit_single_link_keyboard(idx))


@router.message(MovieEditStates.managing_single_link, F.text == "🔙 Back to Links")
async def back_from_single_link(message: Message, state: FSMContext) -> None:
    await show_edit_links_menu(message, state)


@router.message(MovieEditStates.managing_single_link, F.text == "🗑️ Remove Link")
async def delete_single_link(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    idx = data.get("editing_link_idx")
    links = list(data.get("links", []))
    if idx is not None and 0 <= idx < len(links):
        removed = links.pop(idx)
        await state.update_data(links=links, editing_link_idx=None)
        await message.answer(
            f"🗑️ Deleted link '{html.escape(str(removed.get('label', '')))}'."
        )
    await show_edit_links_menu(message, state)


@router.message(MovieEditStates.managing_single_link, F.text == "🏷️ Edit Type")
async def start_edit_link_type(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    idx = data.get("editing_link_idx", 0)
    await state.set_state(MovieEditStates.editing_link_type)
    await message.answer(
        f"🔄 <b>Change Link Type for Link #{idx + 1}</b>\n\nSelect a new type:",
        reply_markup=get_movie_edit_link_type_keyboard(),
    )


@router.message(MovieEditStates.editing_link_type, F.text == "🔙 Back to Links")
async def cancel_edit_link_type(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    await show_single_link_detail(message, state, data.get("editing_link_idx", 0))


@router.message(MovieEditStates.editing_link_type, F.text)
async def process_edit_link_type(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    new_type = _LINK_TYPE_TEXT_MAP.get(text) or (
        text.upper() if text.upper() in VALID_LINK_TYPES else None
    )
    if not new_type:
        await message.answer(
            "⚠️ Invalid link type. Please select from the buttons below:",
            reply_markup=get_movie_edit_link_type_keyboard(),
        )
        return

    data = await state.get_data()
    idx = data.get("editing_link_idx")
    links = list(data.get("links", []))
    if idx is not None and 0 <= idx < len(links):
        links[idx]["link_type"] = new_type
        await state.update_data(links=links)
        await message.answer(f"✅ Updated link type to {html.escape(new_type)}.")
        await show_single_link_detail(message, state, idx)
        return
    await show_edit_links_menu(message, state)


@router.message(MovieEditStates.managing_single_link, F.text == "✏️ Edit Label")
async def start_edit_link_label(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    idx = data.get("editing_link_idx", 0)
    links = data.get("links", [])
    current_label = links[idx]["label"] if 0 <= idx < len(links) else ""

    await state.set_state(MovieEditStates.editing_link_label)
    await message.answer(
        f"🏷️ <b>Change Label for Link #{idx + 1}</b>\n\n"
        f"<b>Current Label:</b> {html.escape(current_label)}\n\n"
        "Please enter the new label:",
        reply_markup=get_movie_edit_field_keyboard("links"),
    )


@router.message(
    MovieEditStates.editing_link_label,
    F.text.in_({"⏭ Keep Current", "🔙 Back to Edit Menu"}),
)
async def keep_edit_link_label(message: Message, state: FSMContext) -> None:
    if (message.text or "").strip() == "🔙 Back to Edit Menu":
        await show_movie_edit_menu(message, state)
        return
    data = await state.get_data()
    await show_single_link_detail(message, state, data.get("editing_link_idx", 0))


@router.message(MovieEditStates.editing_link_label)
async def process_edit_link_label(message: Message, state: FSMContext) -> None:
    """Process updated label for existing link."""
    clean_label = (message.text or "").strip()
    if not clean_label:
        await message.answer("⚠️ Link label cannot be empty. Please enter a label:")
        return
    if len(clean_label) > 128:
        await message.answer("⚠️ Link label cannot exceed 128 characters. Please enter a shorter label:")
        return

    data = await state.get_data()
    idx = data.get("editing_link_idx")
    links = list(data.get("links", []))
    if idx is not None and 0 <= idx < len(links):
        links[idx]["label"] = clean_label
        await state.update_data(links=links)
        await message.answer(f"✅ Updated label to '{html.escape(clean_label)}'!")
    await show_edit_links_menu(message, state)


@router.message(MovieEditStates.managing_single_link, F.text == "🔗 Edit URL")
async def start_edit_link_url(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    idx = data.get("editing_link_idx", 0)
    links = data.get("links", [])
    current_url = links[idx]["url"] if 0 <= idx < len(links) else ""

    await state.set_state(MovieEditStates.editing_link_url)
    await message.answer(
        f"🌐 <b>Change URL for Link #{idx + 1}</b>\n\n"
        f"<b>Current URL:</b> <code>{html.escape(current_url)}</code>\n\n"
        "Please enter the new URL (must start with https://):",
        reply_markup=get_movie_edit_field_keyboard("links"),
    )


@router.message(
    MovieEditStates.editing_link_url,
    F.text.in_({"⏭ Keep Current", "🔙 Back to Edit Menu"}),
)
async def keep_edit_link_url(message: Message, state: FSMContext) -> None:
    if (message.text or "").strip() == "🔙 Back to Edit Menu":
        await show_movie_edit_menu(message, state)
        return
    data = await state.get_data()
    await show_single_link_detail(message, state, data.get("editing_link_idx", 0))


@router.message(MovieEditStates.editing_link_url)
async def process_edit_link_url(message: Message, state: FSMContext) -> None:
    """Process updated URL for existing link."""
    clean_url = (message.text or "").strip()
    try:
        validate_url(clean_url)
    except ValueError as ve:
        await message.answer(
            f"⚠️ {html.escape(str(ve))}\nPlease enter a valid URL starting with https://:"
        )
        return

    if len(clean_url) > 1024:
        await message.answer("⚠️ URL cannot exceed 1024 characters. Please enter a shorter URL:")
        return

    data = await state.get_data()
    idx = data.get("editing_link_idx")
    links = list(data.get("links", []))
    if idx is not None and 0 <= idx < len(links):
        links[idx]["url"] = clean_url
        await state.update_data(links=links)
        await message.answer("✅ Updated URL!")
    await show_edit_links_menu(message, state)


# Add New Link sub-flow
@router.message(MovieEditStates.adding_link_type, F.text == "🔙 Back to Links")
async def back_from_add_link_type(message: Message, state: FSMContext) -> None:
    await show_edit_links_menu(message, state)


@router.message(MovieEditStates.adding_link_type, F.text)
async def process_add_link_type(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    link_type = _LINK_TYPE_TEXT_MAP.get(text) or (
        text.upper() if text.upper() in VALID_LINK_TYPES else None
    )
    if not link_type:
        await message.answer(
            "⚠️ Invalid link type. Please select from the buttons below:",
            reply_markup=get_movie_edit_link_type_keyboard(),
        )
        return

    await state.update_data(new_link_type=link_type)
    await state.set_state(MovieEditStates.adding_link_label)
    await message.answer(
        f"🔗 <b>Add New Link — Step 2/3: Label</b>\n\n"
        f"Type: <b>{html.escape(link_type)}</b>\n\n"
        "Please enter a descriptive label (e.g. <i>Hotstar 1080p</i> or <i>Telegram Channel</i>):",
        reply_markup=get_movie_edit_search_keyboard(),
    )


@router.message(MovieEditStates.adding_link_label)
async def process_add_link_label(message: Message, state: FSMContext) -> None:
    clean_label = (message.text or "").strip()
    if not clean_label:
        await message.answer("⚠️ Link label cannot be empty. Please enter a label:")
        return
    if len(clean_label) > 128:
        await message.answer("⚠️ Link label cannot exceed 128 characters. Please enter a shorter label:")
        return

    await state.update_data(new_link_label=clean_label)
    await state.set_state(MovieEditStates.adding_link_url)
    await message.answer(
        f"🔗 <b>Add New Link — Step 3/3: URL</b>\n\n"
        f"Label: <b>{html.escape(clean_label)}</b>\n\n"
        "Please enter the complete URL (must start with <code>https://</code>):",
        reply_markup=get_movie_edit_search_keyboard(),
    )


@router.message(MovieEditStates.adding_link_url)
async def process_add_link_url(message: Message, state: FSMContext) -> None:
    clean_url = (message.text or "").strip()
    try:
        validate_url(clean_url)
    except ValueError as ve:
        await message.answer(
            f"⚠️ {html.escape(str(ve))}\nPlease enter a valid URL starting with https://:"
        )
        return

    if len(clean_url) > 1024:
        await message.answer("⚠️ URL cannot exceed 1024 characters. Please enter a shorter URL:")
        return

    data = await state.get_data()
    links = list(data.get("links", []))
    if len(links) >= MAX_LINKS_PER_MOVIE:
        await message.answer(f"⚠️ Maximum of {MAX_LINKS_PER_MOVIE} links reached.")
        await show_edit_links_menu(message, state)
        return
    links.append({
        "link_type": data["new_link_type"],
        "label": data["new_link_label"],
        "url": clean_url,
    })
    await state.update_data(links=links)
    await message.answer("✅ New link added!")
    await show_edit_links_menu(message, state)


# --- Step 5: Review & Confirmation ---


@router.message(MovieEditStates.editing_menu, F.text == "👁️ Review & Save")
async def show_movie_edit_review(message: Message, state: FSMContext) -> None:
    """Display confirmation preview with change indicators and actions."""
    await state.set_state(MovieEditStates.waiting_for_confirmation)
    data = await state.get_data()

    preview_text = format_movie_edit_preview_text(data, max_length=3900)
    reply_markup = get_movie_edit_confirm_keyboard()

    poster_action = data.get("poster_action", "keep")
    poster_id = data.get("poster_file_id")

    if poster_action != "remove" and poster_id:
        short_caption = "🖼️ <b>Poster attached</b>"
        await message.answer_photo(photo=poster_id, caption=short_caption)
        await message.answer(preview_text, reply_markup=reply_markup)
    else:
        await message.answer(preview_text, reply_markup=reply_markup)


@router.message(MovieEditStates.waiting_for_confirmation, F.text == "✏️ Continue Editing")
async def continue_editing(message: Message, state: FSMContext) -> None:
    await show_movie_edit_menu(message, state)


# --- Step 6: Confirmation & Persistence ---


@router.message(MovieEditStates.waiting_for_confirmation, F.text == "✅ Confirm Save")
async def confirm_and_save_movie_edits(message: Message, state: FSMContext) -> None:
    """Persist movie changes to database atomically and log audit event."""
    current_state = await state.get_state()
    if current_state == MovieEditStates.saving.state:
        await message.answer("⏳ Saving in progress, please wait...")
        return
    if current_state != MovieEditStates.waiting_for_confirmation.state:
        await message.answer("⚠️ Please review details before saving.")
        return

    data = await state.get_data()
    movie_id = data.get("movie_id")
    if not movie_id:
        await message.answer("⚠️ Invalid movie state. Please start over.")
        await state.clear()
        return

    await state.set_state(MovieEditStates.saving)

    try:
        async with get_session() as session:
            admin = await guard_admin(
                message, session, required_permission=AdminPermission.MOVIES_MANAGE
            )
            if admin is None:
                await state.set_state(MovieEditStates.waiting_for_confirmation)
                return

            success, msg, movie, changed_fields = await movie_admin_service.update_movie(
                session=session,
                actor_telegram_id=admin.telegram_id,
                movie_id=movie_id,
                data=data,
            )

            if not success or movie is None:
                await state.set_state(MovieEditStates.waiting_for_confirmation)
                await message.answer(
                    f"⚠️ <b>Error saving changes:</b> {html.escape(msg)}\n\nPlease try again:",
                    reply_markup=get_movie_edit_confirm_keyboard(),
                )
                return

            await state.clear()

            changed_names = list(changed_fields.keys())
            changed_summary = (
                ", ".join(c.replace("_", " ").title() for c in changed_names)
                if changed_names else "No modifications made"
            )

            success_text = (
                "✅ <b>Movie Updated Successfully!</b>\n\n"
                f"🎬 <b>Title:</b> {html.escape(movie.title)}\n"
                f"📅 <b>Year:</b> {html.escape(str(movie.release_year or 'N/A'))}\n"
                f"🆔 <b>Database ID:</b> <code>{html.escape(str(movie.id))}</code>\n"
                f"📝 <b>Modified Fields:</b> {html.escape(changed_summary)}\n\n"
                "Changes are now live in the catalogue."
            )

            await message.answer(success_text, reply_markup=get_movie_edit_success_keyboard())
            return

    except Exception as exc:
        logger.error("Unexpected error in confirm_and_save_movie_edits: %s", exc, exc_info=True)
        await state.set_state(MovieEditStates.waiting_for_confirmation)
        await message.answer(
            "⚠️ <b>An error occurred while saving changes.</b>\n\nPlease try again:",
            reply_markup=get_movie_edit_confirm_keyboard(),
        )
