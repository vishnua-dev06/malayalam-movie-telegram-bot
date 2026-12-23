"""Admin Arrange Movies FSM handlers.

Flow:
1. Category selection (from active database categories)
2. Year selection (only years that have active movies)
3. Movie grid laid out like the user list, with pagination
4. Move screen: ◀️ Left, ▶️ Right, 🔼 Up, 🔽 Down, ⏫ Top, ✅ Done, ⬅️ Go Back, ❌ CANCEL
   After each move, renders the grid as text with 👉 before the selected movie.
"""

from __future__ import annotations

import html
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from app.core.constants import AdminPermission, DEFAULT_MOVIES_PER_ROW
from app.core.guards import guard_admin
from app.core.logging import get_logger
from app.database.connection import get_database, get_session
from app.database.models import Category, Movie
from app.keyboards.admin_menu import (
    build_admin_category_button_map,
    get_admin_dashboard_keyboard,
    get_movie_arrange_grid_keyboard,
    get_movie_arrange_move_keyboard,
    get_movie_arrange_year_keyboard,
    get_movie_category_keyboard,
    get_movie_management_keyboard,
)
from app.keyboards.movie_list import (
    MAX_SCROLL_PAGE_SIZE,
    build_legacy_movie_button_map,
    build_movie_button_map,
    layout_movie_rows,
)
from app.keyboards.navigation import (
    BTN_ARRANGE_MOVIES,
    BTN_NEXT_PAGE,
    BTN_PREV_PAGE,
)
from app.services import catalogue_service, movie_admin_service
from app.states.admin import AdminMgmtStates
from app.states.catalogue import CatalogueStates
from app.states.movie import MovieArrangeStates

logger = get_logger(__name__)
router = Router(name="admin_movie_arrange")

MAX_ARRANGE_PAGE_SIZE = MAX_SCROLL_PAGE_SIZE

_MOVE_BUTTON_TO_ACTION = {
    "◀️ Left": "left",
    "▶️ Right": "right",
    "🔼 Up": "up",
    "🔽 Down": "down",
    "⏫ Top": "top",
}


async def _load_fresh_movies_and_per_row(
    category_id: int, year: int
) -> tuple[list[Movie], int]:
    """Read active movies fresh (no cache) sorted by display_order ASC, id DESC."""
    db = get_database()
    per_row_doc = await db.settings.find_one({"key": "movies_per_row"}, {"_id": 0, "value": 1})
    try:
        per_row = (
            int(per_row_doc["value"])
            if per_row_doc and per_row_doc.get("value") is not None
            else DEFAULT_MOVIES_PER_ROW
        )
    except (TypeError, ValueError):
        per_row = DEFAULT_MOVIES_PER_ROW
    per_row = max(1, min(per_row, 3))

    docs = await db.movies.find(
        {"category_id": category_id, "release_year": year, "is_active": True},
        {"_id": 0, "id": 1, "title": 1, "release_year": 1, "display_order": 1},
    ).sort([("display_order", 1), ("id", -1)]).to_list(None)
    movies = [
        Movie(
            id=int(d["id"]),
            title=str(d["title"]),
            release_year=d.get("release_year"),
            display_order=int(d.get("display_order") or 0),
        )
        for d in docs
    ]
    return movies, per_row


def _format_grid_text(
    movies: list[Movie],
    per_row: int,
    selected_movie_id: int | None = None,
) -> str:
    """Format the movie order grid using the real shared layout rows."""
    pairs = [(mv.title, mv) for mv in movies]
    rows = layout_movie_rows(pairs)
    lines: list[str] = []
    pos = 1
    for row in rows:
        row_items: list[str] = []
        for _, mv in row:
            title = html.escape(mv.title.strip())
            if len(title) > 22:
                title = title[:19] + "..."
            marker = "👉 " if selected_movie_id is not None and mv.id == selected_movie_id else ""
            row_items.append(f"{marker}{pos}. {title}")
            pos += 1
        lines.append("  |  ".join(row_items))
    return "\n".join(lines)


async def _prompt_category_step(
    message: Message, state: FSMContext, session: Any, admin: Any
) -> bool:
    categories = await catalogue_service.get_active_categories(session)
    if not categories:
        await state.clear()
        await message.answer(
            "⚠️ No active categories found in the database.",
            reply_markup=get_admin_dashboard_keyboard(role=admin.role),
        )
        return False

    _, displayed_categories = build_admin_category_button_map(categories)
    await state.update_data(displayed_categories=displayed_categories)
    await state.set_state(MovieArrangeStates.waiting_for_category)
    await message.answer(
        "↕️ <b>Arrange Movies — Step 1/3: Category</b>\n\n"
        "Select a category:",
        reply_markup=get_movie_category_keyboard(categories),
    )
    return True


async def _prompt_year_step(
    message: Message,
    state: FSMContext,
    session: Any,
    category_id: int,
    category_name: str,
) -> bool:
    years = await catalogue_service.get_available_years(session, category_id)
    if not years:
        categories = await catalogue_service.get_active_categories(session)
        _, displayed_categories = build_admin_category_button_map(categories)
        await state.update_data(displayed_categories=displayed_categories)
        await state.set_state(MovieArrangeStates.waiting_for_category)
        await message.answer(
            f"📭 No active movies found in <b>{html.escape(category_name)}</b>. Choose another category:",
            reply_markup=get_movie_category_keyboard(categories),
        )
        return False

    displayed_years = {f"📅 {y}": y for y in years}
    await state.update_data(
        arrange_category_id=category_id,
        arrange_category_name=category_name,
        arrange_displayed_years=displayed_years,
    )
    await state.set_state(MovieArrangeStates.waiting_for_year)
    await message.answer(
        f"↕️ <b>Arrange Movies — Step 2/3: Year</b>\n\n"
        f"Category: <b>{html.escape(category_name)}</b>\n"
        "Select a year (only years with active movies are shown):",
        reply_markup=get_movie_arrange_year_keyboard(years),
    )
    return True


async def _prompt_movie_grid(
    message: Message,
    state: FSMContext,
    category_id: int,
    category_name: str,
    year: int,
    page: int = 1,
) -> None:
    movies, per_row = await _load_fresh_movies_and_per_row(category_id, year)
    if not movies:
        async with get_session() as session:
            await _prompt_year_step(message, state, session, category_id, category_name)
        return

    total_pages = max(1, (len(movies) + MAX_ARRANGE_PAGE_SIZE - 1) // MAX_ARRANGE_PAGE_SIZE)
    page = max(1, min(page, total_pages))
    start = (page - 1) * MAX_ARRANGE_PAGE_SIZE
    page_movies = movies[start : start + MAX_ARRANGE_PAGE_SIZE]
    pairs, movie_map = build_movie_button_map(page_movies)

    await state.update_data(
        arrange_category_id=category_id,
        arrange_category_name=category_name,
        arrange_year=year,
        arrange_page=page,
        arrange_total_pages=total_pages,
        arrange_displayed_movies=movie_map,
        arrange_selected_movie_id=None,
    )
    await state.set_state(MovieArrangeStates.selecting_movie)

    header = f"↕️ <b>Arrange Movies — {html.escape(category_name)} ({year})</b>"
    if total_pages > 1:
        header += f"\nPage {page}/{total_pages} — {len(movies)} movies"
    else:
        header += f"\n{len(movies)} movies"
    header += f"\n\n{_format_grid_text(page_movies, per_row)}\n\nTap a movie below to move it:"
    await message.answer(
        header,
        reply_markup=get_movie_arrange_grid_keyboard(
            pairs, page=page, total_pages=total_pages, movies_per_row=per_row
        ),
    )


async def _prompt_move_screen(
    message: Message,
    state: FSMContext,
    category_id: int,
    category_name: str,
    year: int,
    selected_movie_id: int,
    prefix: str = "",
) -> None:
    movies, per_row = await _load_fresh_movies_and_per_row(category_id, year)
    selected = next((m for m in movies if m.id == selected_movie_id), None)
    if selected is None:
        await _prompt_movie_grid(message, state, category_id, category_name, year, page=1)
        return

    idx = next(i for i, m in enumerate(movies) if m.id == selected_movie_id)
    page = (idx // MAX_ARRANGE_PAGE_SIZE) + 1
    await state.update_data(
        arrange_selected_movie_id=selected_movie_id,
        arrange_page=page,
    )
    await state.set_state(MovieArrangeStates.moving_movie)

    text = (
        f"{prefix}"
        f"↕️ <b>Moving: {html.escape(selected.title)}</b>\n"
        f"<b>{html.escape(category_name)} — {year}</b> (Position {idx + 1}/{len(movies)})\n\n"
        f"{_format_grid_text(movies, per_row, selected_movie_id=selected_movie_id)}\n\n"
        "Use the buttons below to move, or tap <b>✅ Done</b>:"
    )
    await message.answer(text, reply_markup=get_movie_arrange_move_keyboard())


# --- Entrypoint & Cancellation ---


@router.message(
    Command("arrangemovies"),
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
    F.text == BTN_ARRANGE_MOVIES,
    StateFilter(
        None,
        CatalogueStates.MAIN_MENU,
        CatalogueStates.BROWSING_YEAR,
        CatalogueStates.BROWSING_MOVIES,
        CatalogueStates.HOW_TO_DOWNLOAD,
        AdminMgmtStates,
    ),
)
async def start_arrange_movies(message: Message, state: FSMContext) -> None:
    """Start the Arrange Movies workflow."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return
        await state.clear()
        await _prompt_category_step(message, state, session, admin)


@router.message(Command("cancel"), StateFilter(MovieArrangeStates))
@router.message(F.text.in_({"❌ CANCEL", "❌ Cancel"}), StateFilter(MovieArrangeStates))
async def cancel_arrange_movies(message: Message, state: FSMContext) -> None:
    """Cancel Arrange Movies and return to Admin Dashboard."""
    await state.clear()
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return
        await message.answer(
            "❌ <b>Arrange Movies Cancelled</b>\n\nReturning to Admin Dashboard:",
            reply_markup=get_admin_dashboard_keyboard(role=admin.role),
        )


# --- Step 1: Category ---


@router.message(MovieArrangeStates.waiting_for_category, F.text)
async def process_arrange_category(message: Message, state: FSMContext) -> None:
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        text = (message.text or "").strip()
        data = await state.get_data()
        cat_map = data.get("displayed_categories") or {}
        cat_id = cat_map.get(text)
        if cat_id is None:
            categories = await catalogue_service.get_active_categories(session)
            await message.answer(
                "⚠️ Please select a category from the buttons below:",
                reply_markup=get_movie_category_keyboard(categories),
            )
            return

        cat = await session.get(Category, cat_id)
        if cat is None or not cat.is_active:
            await _prompt_category_step(message, state, session, admin)
            return

        await _prompt_year_step(message, state, session, cat.id, cat.name)


# --- Step 2: Year ---


@router.message(MovieArrangeStates.waiting_for_year, F.text.in_({"⬅️ Go Back", "🔙 BACK"}))
async def back_arrange_year_to_category(message: Message, state: FSMContext) -> None:
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return
        await _prompt_category_step(message, state, session, admin)


@router.message(MovieArrangeStates.waiting_for_year, F.text)
async def process_arrange_year(message: Message, state: FSMContext) -> None:
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        text = (message.text or "").strip()
        data = await state.get_data()
        year_map = data.get("arrange_displayed_years") or {}
        year = year_map.get(text)
        cat_id = data.get("arrange_category_id")
        cat_name = str(data.get("arrange_category_name") or "Movies")

        if year is None or not cat_id:
            if not cat_id:
                await _prompt_category_step(message, state, session, admin)
                return
            years = list(year_map.values())
            await message.answer(
                "⚠️ Please select one of the year buttons below:",
                reply_markup=get_movie_arrange_year_keyboard(years),
            )
            return

        await _prompt_movie_grid(message, state, cat_id, cat_name, int(year), page=1)


# --- Step 3: Movie Grid ---


@router.message(MovieArrangeStates.selecting_movie, F.text.in_({"⬅️ Go Back", "🔙 BACK"}))
async def back_arrange_grid_to_year(message: Message, state: FSMContext) -> None:
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return
        data = await state.get_data()
        cat_id = data.get("arrange_category_id")
        cat_name = str(data.get("arrange_category_name") or "Movies")
        if not cat_id:
            await _prompt_category_step(message, state, session, admin)
            return
        await _prompt_year_step(message, state, session, cat_id, cat_name)


@router.message(
    MovieArrangeStates.selecting_movie,
    F.text.in_({BTN_PREV_PAGE, BTN_NEXT_PAGE}),
)
async def paginate_arrange_grid(message: Message, state: FSMContext) -> None:
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return
        data = await state.get_data()
        cat_id = data.get("arrange_category_id")
        cat_name = str(data.get("arrange_category_name") or "Movies")
        year = data.get("arrange_year")
        page = int(data.get("arrange_page") or 1)
        if not cat_id or not year:
            await _prompt_category_step(message, state, session, admin)
            return
        target = max(1, page - 1) if message.text == BTN_PREV_PAGE else page + 1
        await _prompt_movie_grid(message, state, cat_id, cat_name, int(year), page=target)


@router.message(MovieArrangeStates.selecting_movie, F.text)
async def select_movie_to_arrange(message: Message, state: FSMContext) -> None:
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return
        data = await state.get_data()
        movie_map = data.get("arrange_displayed_movies") or {}
        cat_id = data.get("arrange_category_id")
        cat_name = str(data.get("arrange_category_name") or "Movies")
        year = data.get("arrange_year")
        page = int(data.get("arrange_page") or 1)

        text = (message.text or "").strip()
        movie_id = movie_map.get(text)
        if movie_id is None and cat_id and year and text.startswith("🎬 "):
            movies, _ = await _load_fresh_movies_and_per_row(int(cat_id), int(year))
            movie_id = build_legacy_movie_button_map(movies).get(text)
        if movie_id is None or not cat_id or not year:
            if not cat_id or not year:
                await _prompt_category_step(message, state, session, admin)
                return
            await message.answer("⚠️ Please select a movie from the buttons below.")
            await _prompt_movie_grid(message, state, cat_id, cat_name, int(year), page=page)
            return

        await _prompt_move_screen(message, state, cat_id, cat_name, int(year), int(movie_id))


# --- Step 4: Move Controls ---


@router.message(MovieArrangeStates.moving_movie, F.text == "✅ Done")
async def finish_arranging_movies(message: Message, state: FSMContext) -> None:
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return
        await state.clear()
        await message.answer(
            "✅ <b>Movie order saved!</b> Returning to Movie Management:",
            reply_markup=get_movie_management_keyboard(admin),
        )


@router.message(MovieArrangeStates.moving_movie, F.text.in_({"⬅️ Go Back", "🔙 BACK"}))
async def back_move_to_grid(message: Message, state: FSMContext) -> None:
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return
        data = await state.get_data()
        cat_id = data.get("arrange_category_id")
        cat_name = str(data.get("arrange_category_name") or "Movies")
        year = data.get("arrange_year")
        page = int(data.get("arrange_page") or 1)
        if not cat_id or not year:
            await _prompt_category_step(message, state, session, admin)
            return
        await _prompt_movie_grid(message, state, cat_id, cat_name, int(year), page=page)


@router.message(MovieArrangeStates.moving_movie, F.text.in_(set(_MOVE_BUTTON_TO_ACTION)))
async def handle_move_action(message: Message, state: FSMContext) -> None:
    action = _MOVE_BUTTON_TO_ACTION[(message.text or "").strip()]
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return
        data = await state.get_data()
        cat_id = data.get("arrange_category_id")
        cat_name = str(data.get("arrange_category_name") or "Movies")
        year = data.get("arrange_year")
        movie_id = data.get("arrange_selected_movie_id")
        if not cat_id or not year or not movie_id:
            await _prompt_category_step(message, state, session, admin)
            return

        ok, msg, _ = await movie_admin_service.move_movie(
            session=session,
            actor_telegram_id=admin.telegram_id,
            category_id=int(cat_id),
            year=int(year),
            movie_id=int(movie_id),
            action=action,
        )
        prefix = f"{'✅' if ok else '⚠️'} {html.escape(msg)}\n\n"
        await _prompt_move_screen(
            message, state, int(cat_id), cat_name, int(year), int(movie_id), prefix=prefix
        )


@router.message(MovieArrangeStates.moving_movie)
async def handle_invalid_move_input(message: Message, state: FSMContext) -> None:
    await message.answer(
        "⚠️ Please use the move buttons (◀️ Left, ▶️ Right, 🔼 Up, 🔽 Down, ⏫ Top), ✅ Done, ⬅️ Go Back, or ❌ CANCEL.",
        reply_markup=get_movie_arrange_move_keyboard(),
    )
