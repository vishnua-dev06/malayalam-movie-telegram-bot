"""FSM states for the Movie Request user & admin workflows."""

from __future__ import annotations

from aiogram.fsm.state import State, StatesGroup


class MovieRequestStates(StatesGroup):
    """User Movie Request submission FSM."""

    waiting_for_title = State()
    waiting_for_year = State()
    waiting_for_language = State()
    waiting_for_details = State()


class AdminMovieRequestStates(StatesGroup):
    """Admin Movie Request management FSM."""

    listing = State()
    viewing = State()
