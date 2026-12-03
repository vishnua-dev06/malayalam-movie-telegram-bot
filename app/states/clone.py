"""Short-lived private workflow for registering a clone bot token."""

from aiogram.fsm.state import State, StatesGroup


class CloneRegistration(StatesGroup):
    waiting_for_token = State()
