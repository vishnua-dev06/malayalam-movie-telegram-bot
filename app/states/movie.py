"""Movie administrative FSM states for Phase 4B."""

from __future__ import annotations

from aiogram.fsm.state import State, StatesGroup


class MovieAddStates(StatesGroup):
    """FSM state machine for the simplified 4-step Add Movie workflow."""

    waiting_for_category = State()
    waiting_for_year = State()
    waiting_for_title = State()
    waiting_for_files = State()


class MovieEditStates(StatesGroup):
    """FSM state machine for the Edit Movie workflow (Phase 4B.2)."""

    waiting_for_search_query = State()
    selecting_movie = State()
    editing_menu = State()
    editing_title = State()
    editing_description = State()
    editing_year = State()
    editing_category = State()
    editing_poster = State()
    managing_links = State()
    managing_single_link = State()
    adding_link_type = State()
    adding_link_label = State()
    adding_link_url = State()
    editing_link_type = State()
    editing_link_label = State()
    editing_link_url = State()
    waiting_for_confirmation = State()
    saving = State()


class MovieDeleteStates(StatesGroup):
    """FSM state machine for the Delete Movie workflow (Phase 4B.3)."""

    waiting_for_search_query = State()
    selecting_movie = State()
    confirming = State()
    deleting = State()


class MovieArrangeStates(StatesGroup):
    """FSM state machine for the Arrange Movies workflow."""

    waiting_for_category = State()
    waiting_for_year = State()
    selecting_movie = State()
    moving_movie = State()

