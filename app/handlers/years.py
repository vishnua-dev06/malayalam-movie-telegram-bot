"""Year navigation handlers via Reply Keyboard."""

from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from app.core.logging import get_logger
from app.database.connection import get_session
from app.keyboards.navigation import (
    BTN_BACK,
    BTN_CANCEL,
    BTN_GO_BACK,
    BTN_MAIN_MENU,
    BTN_NEXT_PAGE,
    BTN_PREV_PAGE,
)
from app.keyboards.year_menu import build_year_button_map, get_year_keyboard
from app.services.catalogue_service import get_available_years
from app.states.catalogue import CatalogueStates, NavigationContext

logger = get_logger(__name__)
router = Router(name="years")

YEAR_PAGE_SIZE = 12


async def show_years(
    message: Message,
    state: FSMContext,
    page: int = 1,
    nav: NavigationContext | None = None,
    notice: str | None = None,
) -> None:
    """Show available release years for the selected category using Reply Keyboard."""
    if nav is None:
        data = await state.get_data()
        nav = NavigationContext.from_dict(data)

    if not nav.category_id:
        from app.handlers.menu import return_to_main_menu

        await return_to_main_menu(
            message,
            state,
            text="⚠️ Session expired. Please select a category from the Main Menu:",
        )
        return

    try:
        async with get_session() as session:
            years = await get_available_years(session, nav.category_id)
    except Exception as exc:
        logger.error("Failed loading years for category_id=%s: %s", nav.category_id, exc, exc_info=True)
        # Keep the reply keyboard's handler active even when the database is
        # temporarily unavailable. This screen can be entered directly from
        # the menu or from the movie list, so don't rely on the caller's state.
        error_nav = NavigationContext(
            current_state="browsing_year",
            category_slug=nav.category_slug,
            category_id=nav.category_id,
            category_name=nav.category_name,
            page=1,
            displayed_years={},
        )
        await state.update_data(error_nav.to_dict())
        await state.set_state(CatalogueStates.BROWSING_YEAR)
        await message.answer(
            "⚠️ Unable to load release years right now. Tap ⬅️ Go Back or 🏠 Main Menu to return.",
            reply_markup=get_year_keyboard([], nav.category_slug or "", page=1),
        )
        return

    category_display = html.escape(
        nav.category_name or (nav.category_slug or "Movies").replace("-", " ").title()
    )

    if not years:
        await state.update_data(
            NavigationContext(
                current_state="browsing_year",
                category_slug=nav.category_slug,
                category_id=nav.category_id,
                category_name=nav.category_name,
                page=1,
                displayed_years={},
            ).to_dict()
        )
        await state.set_state(CatalogueStates.BROWSING_YEAR)
        await message.answer(
            f"📭 No movies are currently available in <b>{category_display}</b>.",
            reply_markup=get_year_keyboard([], nav.category_slug or "", page=1),
        )
        return

    total_pages = max(1, (len(years) + YEAR_PAGE_SIZE - 1) // YEAR_PAGE_SIZE)
    page = max(1, min(page, total_pages))
    start = (page - 1) * YEAR_PAGE_SIZE
    page_years = years[start : start + YEAR_PAGE_SIZE]
    displayed_years = build_year_button_map(page_years)

    await state.update_data(
        NavigationContext(
            current_state="browsing_year",
            category_slug=nav.category_slug,
            category_id=nav.category_id,
            category_name=nav.category_name,
            page=page,
            displayed_years=displayed_years,
        ).to_dict()
    )
    await state.set_state(CatalogueStates.BROWSING_YEAR)

    header = f"📅 <b>{category_display}</b>\n\nSelect a release year:"
    if total_pages > 1:
        header = (
            f"📅 <b>{category_display}</b>\n\n"
            f"Select a release year (Page {page}/{total_pages}):"
        )
    if notice:
        header = f"{notice}\n\n{header}"

    await message.answer(
        header,
        reply_markup=get_year_keyboard(
            years, nav.category_slug or "", page=page, page_size=YEAR_PAGE_SIZE
        ),
    )


@router.message(
    StateFilter(CatalogueStates.BROWSING_YEAR),
    F.text.in_({BTN_GO_BACK, BTN_BACK, BTN_MAIN_MENU, BTN_CANCEL}),
)
async def handle_years_go_back(message: Message, state: FSMContext) -> None:
    """Return to Main Menu from Year Selection."""
    from app.handlers.menu import return_to_main_menu

    await return_to_main_menu(message, state)


@router.message(
    StateFilter(CatalogueStates.BROWSING_YEAR),
    F.text.in_({BTN_PREV_PAGE, BTN_NEXT_PAGE}),
)
async def handle_year_pagination(message: Message, state: FSMContext) -> None:
    """Paginate years via Reply Keyboard buttons."""
    data = await state.get_data()
    nav = NavigationContext.from_dict(data)
    target_page = max(1, nav.page - 1) if message.text == BTN_PREV_PAGE else nav.page + 1
    await show_years(message, state, page=target_page)


@router.message(StateFilter(CatalogueStates.BROWSING_YEAR), F.text)
async def handle_year_selection(message: Message, state: FSMContext) -> None:
    """Validate and handle year selection from Reply Keyboard."""
    text = (message.text or "").strip()
    data = await state.get_data()
    nav = NavigationContext.from_dict(data)

    if not nav.category_id:
        from app.handlers.menu import return_to_main_menu

        await return_to_main_menu(
            message,
            state,
            text="⚠️ Session expired. Please select a category from the Main Menu:",
        )
        return

    selected_year = nav.displayed_years.get(text)
    if selected_year is None and text.isascii() and text.isdigit():
        # Allow typing a 4-digit year directly if it's currently displayed
        yr_val = int(text)
        if yr_val in nav.displayed_years.values():
            selected_year = yr_val

    if selected_year is None:
        await show_years(
            message,
            state,
            page=nav.page,
            nav=nav,
            notice="⚠️ Please select a valid year from the buttons below, or tap ⬅️ Go Back / 🏠 Main Menu.",
        )
        return

    nav.current_state = "browsing_movies"
    nav.year = selected_year
    nav.page = 1
    nav.displayed_movies = {}

    from app.handlers.movies import show_movies

    await show_movies(message, state, page=1, nav=nav)
