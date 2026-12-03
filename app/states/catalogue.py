"""FSM states for catalogue navigation."""

from __future__ import annotations

from aiogram.fsm.state import State, StatesGroup


class CatalogueStates(StatesGroup):
    """Minimal, conflict-free states for user catalogue navigation."""

    MAIN_MENU = State()
    BROWSING_YEAR = State()
    BROWSING_MOVIES = State()
    HOW_TO_DOWNLOAD = State()


class NavigationContext:
    """Per-user navigation context stored in FSM data."""

    def __init__(
        self,
        current_state: str = "main_menu",
        category_slug: str | None = None,
        category_id: int | None = None,
        category_name: str | None = None,
        year: int | None = None,
        page: int = 1,
        displayed_years: dict[str, int] | None = None,
        displayed_movies: dict[str, int] | None = None,
        search_query: str | None = None,
    ):
        self.current_state = current_state
        self.category_slug = category_slug
        self.category_id = category_id
        self.category_name = category_name
        self.year = year
        self.page = page
        self.displayed_years = displayed_years or {}
        self.displayed_movies = displayed_movies or {}
        self.search_query = search_query

    def to_dict(self) -> dict:
        return {
            "current_state": self.current_state,
            "category_slug": self.category_slug,
            "category_id": self.category_id,
            "category_name": self.category_name,
            "year": self.year,
            "page": self.page,
            "displayed_years": self.displayed_years,
            "displayed_movies": self.displayed_movies,
            "search_query": self.search_query,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "NavigationContext":
        return cls(
            current_state=data.get("current_state", "main_menu"),
            category_slug=data.get("category_slug"),
            category_id=data.get("category_id"),
            category_name=data.get("category_name"),
            year=data.get("year"),
            page=data.get("page", 1),
            displayed_years=data.get("displayed_years") or {},
            displayed_movies=data.get("displayed_movies") or {},
            search_query=data.get("search_query"),
        )

    def clear(self) -> None:
        self.current_state = "main_menu"
        self.category_slug = None
        self.category_id = None
        self.category_name = None
        self.year = None
        self.page = 1
        self.displayed_years = {}
        self.displayed_movies = {}
        self.search_query = None
