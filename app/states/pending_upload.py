"""FSM states for Stage 3 Pending Upload Admin Approval & Publishing Workflow."""

from __future__ import annotations

from aiogram.fsm.state import State, StatesGroup


class PendingApprovalStates(StatesGroup):
    """Reply-keyboard FSM states for reviewing, approving, publishing, or rejecting uploads."""

    selecting_group = State()
    awaiting_action = State()
    confirming_movie_name = State()
    entering_movie_name = State()
    confirming_release_year = State()
    entering_release_year = State()
    selecting_category = State()
    reviewing_movie = State()
    selecting_existing_movie = State()
    confirming_existing_movie = State()
    confirming_rejection = State()
