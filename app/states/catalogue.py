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
    ):
        self.current_state = current_state
        self.category_slug = category_slug
        self.category_id = category_id
        self.category_name = category_name
        self.year = year
        self.page = page
        self.displayed_years = displayed_years or {}
        self.displayed_movies = displayed_movies or {}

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
        }

    @classmethod
    def from_dict(cls, data: dict) -> "NavigationContext":
        if not isinstance(data, dict):
            return cls()

        def _safe_int(value: object, default: int | None = None) -> int | None:
            if value is None or isinstance(value, bool):
                return default
            try:
                return int(value)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                return default

        raw_page = _safe_int(data.get("page"), 1)
        page = raw_page if raw_page is not None and raw_page >= 1 else 1
        raw_years = data.get("displayed_years")
        raw_movies = data.get("displayed_movies")
        displayed_years = (
            {str(k): int(v) for k, v in raw_years.items() if _safe_int(v) is not None}
            if isinstance(raw_years, dict)
            else {}
        )
        displayed_movies = (
            {str(k): int(v) for k, v in raw_movies.items() if _safe_int(v) is not None}
            if isinstance(raw_movies, dict)
            else {}
        )
        return cls(
            current_state=str(data.get("current_state") or "main_menu"),
            category_slug=data.get("category_slug"),
            category_id=_safe_int(data.get("category_id")),
            category_name=data.get("category_name"),
            year=_safe_int(data.get("year")),
            page=page,
            displayed_years=displayed_years,
            displayed_movies=displayed_movies,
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
