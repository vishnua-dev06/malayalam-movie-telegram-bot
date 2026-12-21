"""Year menu keyboard — Reply Keyboard with Go Back & Home rows at top and bottom."""

from __future__ import annotations

from typing import Sequence

from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

from app.keyboards.navigation import (
    BTN_GO_BACK,
    BTN_MAIN_MENU,
    BTN_NEXT_PAGE,
    BTN_PREV_PAGE,
)


def format_year_button_label(year: int) -> str:
    """Format a Reply Keyboard label for a release year."""
    return f"📅 {year}"


def build_year_button_map(years: Sequence[int]) -> dict[str, int]:
    """Build a lookup map from Reply Keyboard year button label to integer year."""
    return {format_year_button_label(year): year for year in years}


def get_year_keyboard(
    years: Sequence[int],
    category_slug: str = "",
    page: int = 1,
    page_size: int = 12,  # 4 rows x 3 columns
) -> ReplyKeyboardMarkup:
    """Create ReplyKeyboardMarkup for year selection.

    Layout:
    - First row: [⬅️ Go Back] [🏠 Main Menu]
    - Middle rows: Years in 3-column rows
    - Pagination row (if >1 page): [⬅️ Previous Page] / [➡️ Next Page]
    - Final row: [⬅️ Go Back] [🏠 Main Menu]
    """
    total_pages = max(1, (len(years) + page_size - 1) // page_size)
    page = max(1, min(page, total_pages))

    start = (page - 1) * page_size
    end = start + page_size
    page_years = years[start:end]

    nav_row = [KeyboardButton(text=BTN_GO_BACK), KeyboardButton(text=BTN_MAIN_MENU)]
    keyboard: list[list[KeyboardButton]] = [list(nav_row)]

    row: list[KeyboardButton] = []
    for i, year in enumerate(page_years):
        row.append(KeyboardButton(text=format_year_button_label(year)))
        if len(row) == 3 or i == len(page_years) - 1:
            keyboard.append(row)
            row = []

    if total_pages > 1:
        pagination_row: list[KeyboardButton] = []
        if page > 1:
            pagination_row.append(KeyboardButton(text=BTN_PREV_PAGE))
        if page < total_pages:
            pagination_row.append(KeyboardButton(text=BTN_NEXT_PAGE))
        if pagination_row:
            keyboard.append(pagination_row)

    keyboard.append(list(nav_row))

    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        is_persistent=True,
        one_time_keyboard=False,
    )
