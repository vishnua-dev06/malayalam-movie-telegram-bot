"""Admin FSM states for interactive management flows."""

from __future__ import annotations

from aiogram.fsm.state import State, StatesGroup


class AdminMgmtStates(StatesGroup):
    """State machine for Reply Keyboard Admin Management workflows."""

    menu = State()
    listing = State()
    viewing = State()
    confirming_toggle = State()
    changing_role = State()
    viewing_logs = State()
    viewing_settings = State()
