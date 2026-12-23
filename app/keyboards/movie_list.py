"""Movie list keyboards — Reply Keyboards with a single Go Back & Main Menu row at the bottom."""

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

MAX_SCROLL_PAGE_SIZE = 250


def title_row_limit(title: str) -> int:
    """Return max buttons allowed in a row for a movie title.

    - up to 10 chars -> max 3 per row
    - 11 to 22 chars -> max 2 per row
    - longer than 22 -> 1 per row
    """
    length = len((title or "").strip())
    if length <= 10:
        return 3
    if length <= 22:
        return 2
    return 1


def layout_movie_rows(
    pairs: Sequence[tuple[str, Movie]],
) -> list[list[tuple[str, Movie]]]:
    """Pack ordered (label, movie) pairs into rows using each row's longest title limit."""
    rows: list[list[tuple[str, Movie]]] = []
    current_row: list[tuple[str, Movie]] = []
    current_limit = 3

    for item in pairs:
        _, movie = item
        item_limit = title_row_limit(movie.title)
        if not current_row:
            current_row = [item]
            current_limit = item_limit
            continue

        new_limit = min(current_limit, item_limit)
        if len(current_row) < new_limit:
            current_row.append(item)
            current_limit = new_limit
        else:
            rows.append(current_row)
            current_row = [item]
            current_limit = item_limit

    if current_row:
        rows.append(current_row)
    return rows


def format_movie_button_label(
    movie: Movie,
    existing_labels: set[str] | None = None,
) -> str:
    """Format a unique Reply Keyboard label for a movie (no year, keeps 🎬 prefix)."""
    title = movie.title.strip()
    if len(title) > 38:
        title = title[:35] + "..."
    label = f"🎬 {title}"

    if existing_labels and label in existing_labels:
        label = f"{label} [#{movie.id}]"
    return label


def format_legacy_movie_button_label(
    movie: Movie,
    existing_labels: set[str] | None = None,
) -> str:
    """Format the legacy label including release year (for backward compatibility)."""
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


def build_legacy_movie_button_map(movies: Sequence[Movie]) -> dict[str, int]:
    """Build lookup map for old year-suffixed buttons so stale keyboards still work."""
    mapping: dict[str, int] = {}
    seen: set[str] = set()
    for movie in movies:
        label = format_legacy_movie_button_label(movie, seen)
        seen.add(label)
        mapping[label] = movie.id
    return mapping


def get_movie_list_keyboard(
    pagination: PaginationResult,
    category_slug: str = "",
    year: int = 0,
    movies_per_row: int = 2,
    pairs: Sequence[tuple[str, Movie]] | None = None,
) -> ReplyKeyboardMarkup:
    """Create ReplyKeyboardMarkup for category/year movie list.

    Layout:
    - Movie rows packed by title length via layout_movie_rows
    - Pagination row ONLY if total_pages > 1 (>250 movies)
    - Single navigation row at bottom: [⬅️ Go Back] [🏠 Main Menu]
    """
    if pairs is None:
        pairs, _ = build_movie_button_map(pagination.items)

    keyboard: list[list[KeyboardButton]] = [
        [KeyboardButton(text=label) for label, _ in row]
        for row in layout_movie_rows(pairs)
    ]

    if pagination.total_pages > 1:
        pagination_row: list[KeyboardButton] = []
        if pagination.has_previous:
            pagination_row.append(KeyboardButton(text=BTN_PREV_PAGE))
        if pagination.has_next:
            pagination_row.append(KeyboardButton(text=BTN_NEXT_PAGE))
        if pagination_row:
            keyboard.append(pagination_row)

    keyboard.append([KeyboardButton(text=BTN_GO_BACK), KeyboardButton(text=BTN_MAIN_MENU)])

    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        is_persistent=True,
        one_time_keyboard=False,
    )
