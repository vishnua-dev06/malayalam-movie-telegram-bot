"""Movie list keyboards — Reply Keyboards with Go Back & Home rows at top and bottom."""

from __future__ import annotations

from typing import Sequence

from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

from app.database.models import Movie
from app.keyboards.navigation import (
    BTN_GO_BACK,
    BTN_MAIN_MENU,
    BTN_NEXT_PAGE,
    BTN_PREV_PAGE,
)
from app.services.catalogue_service import PaginationResult


def format_movie_button_label(
    movie: Movie,
    existing_labels: set[str] | None = None,
) -> str:
    """Format an unambiguous, readable Reply Keyboard label for a movie."""
    title = movie.title.strip()
    if len(title) > 38:
        title = title[:35] + "..."
    if movie.release_year:
        label = f"🎬 {title} ({movie.release_year})"
    else:
        label = f"🎬 {title}"

    if existing_labels and label in existing_labels:
        label = f"{label} [#{movie.id}]"
    return label


def build_movie_button_map(
    movies: Sequence[Movie],
) -> tuple[list[tuple[str, Movie]], dict[str, int]]:
    """Build ordered (label, movie) pairs and a label -> movie_id lookup map."""
    pairs: list[tuple[str, Movie]] = []
    mapping: dict[str, int] = {}
    seen: set[str] = set()
    for movie in movies:
        label = format_movie_button_label(movie, seen)
        seen.add(label)
        pairs.append((label, movie))
        mapping[label] = movie.id
    return pairs, mapping


def get_movie_list_keyboard(
    pagination: PaginationResult,
    category_slug: str = "",
    year: int = 0,
    movies_per_row: int = 2,
    pairs: Sequence[tuple[str, Movie]] | None = None,
) -> ReplyKeyboardMarkup:
    """Create ReplyKeyboardMarkup for category/year movie list.

    Layout:
    - Top row: [⬅️ Go Back] [🏠 Main Menu]
    - Middle rows: Movie buttons (2 per row)
    - Pagination row (if >1 page): [⬅️ Previous Page] / [➡️ Next Page]
    - Bottom row: [⬅️ Go Back] [🏠 Main Menu]
    """
    per_row = max(1, min(movies_per_row, 3))
    if pairs is None:
        pairs, _ = build_movie_button_map(pagination.items)

    nav_row = [KeyboardButton(text=BTN_GO_BACK), KeyboardButton(text=BTN_MAIN_MENU)]
    keyboard: list[list[KeyboardButton]] = [list(nav_row)]

    row: list[KeyboardButton] = []
    for i, (label, _) in enumerate(pairs):
        row.append(KeyboardButton(text=label))
        if len(row) == per_row or i == len(pairs) - 1:
            keyboard.append(row)
            row = []

    if pagination.total_pages > 1:
        pagination_row: list[KeyboardButton] = []
        if pagination.has_previous:
            pagination_row.append(KeyboardButton(text=BTN_PREV_PAGE))
        if pagination.has_next:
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
