"""Centralized escape-hatch router for multi-step wizard FSMs.

Ensures that during Add Movie, Edit Movie, Delete Movie, Movie Request, and
Pending Approval flows, any slash command (except ``/cancel``) or any Main
Menu / Admin Dashboard button cancels the active wizard and opens the target
screen instead of being saved as movie/request data or rejected as input.

Valid wizard controls (``/cancel``, ``❌ CANCEL``, ``Skip``, ``Confirm``,
``BACK``, pagination, etc.) are intentionally NOT matched here so each
wizard handles them normally.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from app.core.guards import guard_admin
from app.core.logging import get_logger
from app.database.connection import get_session
from app.keyboards.admin_menu import get_admin_dashboard_keyboard
from app.keyboards.navigation import (
    BTN_ADD_MOVIE,
    BTN_ADMIN_DASHBOARD,
    BTN_ADMIN_MANAGEMENT,
    BTN_ADMIN_PANEL,
    BTN_ARRANGE_MOVIES,
    BTN_BACK_ADMIN_DASHBOARD,
    BTN_DELETE_MOVIE,
    BTN_EDIT_MOVIE,
    BTN_HOW_TO_DOWNLOAD,
    BTN_MAIN_MENU,
    BTN_MALAYALAM_DUBBED,
    BTN_MALAYALAM_LATEST,
    BTN_MOVIE_MANAGEMENT,
    BTN_MOVIE_REQUEST,
    BTN_MOVIE_REQUESTS_ADMIN,
    BTN_STATISTICS,
    BTN_USER_MENU,
)
from app.states.movie import (
    MovieAddStates,
    MovieArrangeStates,
    MovieDeleteStates,
    MovieEditStates,
)
from app.states.movie_request import MovieRequestStates
from app.states.pending_upload import PendingApprovalStates

logger = get_logger(__name__)

BTN_ADMIN_DASHBOARD_TITLE = "🏠 Admin Dashboard"
BTN_MOVIE_MANAGEMENT_ALT = "🎬 Movie Management"
BTN_PENDING_UPLOADS = "📥 Pending Uploads"

_PUBLIC_MENU_BUTTONS = frozenset(
    {
        BTN_MAIN_MENU,
        BTN_MALAYALAM_LATEST,
        BTN_MALAYALAM_DUBBED,
        BTN_MOVIE_REQUEST,
        BTN_HOW_TO_DOWNLOAD,
    }
)

_ADMIN_DASHBOARD_BUTTONS = frozenset(
    {
        BTN_ADMIN_PANEL,
        BTN_ADMIN_DASHBOARD,
        BTN_ADMIN_DASHBOARD_TITLE,
        BTN_BACK_ADMIN_DASHBOARD,
        BTN_USER_MENU,
        BTN_MOVIE_MANAGEMENT,
        BTN_MOVIE_MANAGEMENT_ALT,
        BTN_ADMIN_MANAGEMENT,
        BTN_STATISTICS,
        BTN_PENDING_UPLOADS,
        BTN_ADD_MOVIE,
        BTN_EDIT_MOVIE,
        BTN_DELETE_MOVIE,
        BTN_ARRANGE_MOVIES,
        BTN_MOVIE_REQUESTS_ADMIN,
    }
)

_WIZARD_STATE_GROUPS = (
    MovieAddStates,
    MovieEditStates,
    MovieDeleteStates,
    MovieArrangeStates,
    MovieRequestStates,
    PendingApprovalStates,
)


def _extract_command(text: str | None) -> str | None:
    """Return normalized lowercase ``/command`` or ``None`` if not a command."""
    if not text:
        return None
    stripped = text.strip()
    if not stripped.startswith("/"):
        return None
    first_token = stripped.split(maxsplit=1)[0]
    cmd = first_token.split("@", 1)[0].lower()
    if len(cmd) < 2:
        return None
    return cmd


def _is_non_cancel_command(text: str | None) -> bool:
    cmd = _extract_command(text)
    return cmd is not None and cmd != "/cancel"


async def _cancel_to_fallback_screen(
    message: Message,
    state: FSMContext,
    *,
    previous_state: str | None,
    allow_admin: bool,
    allow_public_menu: bool,
    notice: str,
) -> None:
    is_admin_wizard = bool(
        previous_state
        and not previous_state.startswith("MovieRequestStates:")
    )
    if allow_admin and is_admin_wizard:
        async with get_session() as session:
            admin = await guard_admin(message, session)
            if admin is None:
                return
            await message.answer(
                notice,
                reply_markup=get_admin_dashboard_keyboard(admin),
            )
        return

    if allow_public_menu:
        from app.handlers import menu

        await menu.return_to_main_menu(message, state, text=notice)
        return

    await message.answer(notice)


def build_wizard_escape_router(
    *,
    allow_admin: bool = True,
    allow_public_menu: bool = True,
) -> Router:
    """Build a router that intercepts commands and nav buttons inside wizard FSMs."""
    escape_router = Router(
        name=f"wizard_escape_{int(allow_admin)}_{int(allow_public_menu)}"
    )

    @escape_router.message(
        StateFilter(*_WIZARD_STATE_GROUPS),
        F.text.func(_is_non_cancel_command),
    )
    async def handle_wizard_slash_command(
        message: Message, state: FSMContext
    ) -> None:
        from app.handlers import admin_movie

        admin_movie.cancel_pending_upload_summary(message)
        cmd = _extract_command(message.text)
        prev_state = await state.get_state()
        logger.info(
            "Wizard escape via command: user_id=%s prev_state=%s command=%s",
            message.from_user.id if message.from_user else None,
            prev_state,
            cmd,
        )
        await state.clear()

        if cmd == "/start" and allow_public_menu:
            from app.handlers import menu

            await menu.cmd_start(message, state)
            return

        if cmd == "/menu" and allow_public_menu:
            from app.handlers import menu

            await menu.return_to_main_menu(
                message, state, text="🏠 <b>Main Menu</b>"
            )
            return

        if cmd == "/health":
            from app.handlers import basic

            await basic.cmd_health(message)
            return

        if cmd == "/ping":
            from app.handlers import basic

            await basic.cmd_ping(message)
            return

        if allow_admin:
            if cmd == "/admin":
                from app.handlers import admin

                await admin.show_admin_panel(message, state)
                return
            if cmd == "/addmovie":
                from app.handlers import admin_movie

                await admin_movie.start_add_movie(message, state)
                return
            if cmd == "/editmovie":
                from app.handlers import admin_movie_edit

                await admin_movie_edit.start_edit_movie(message, state)
                return
            if cmd == "/deletemovie":
                from app.handlers import admin_movie_delete

                await admin_movie_delete.start_delete_movie(message, state)
                return
            if cmd == "/arrangemovies":
                from app.handlers import admin_movie_arrange

                await admin_movie_arrange.start_arrange_movies(message, state)
                return

        await _cancel_to_fallback_screen(
            message,
            state,
            previous_state=prev_state,
            allow_admin=allow_admin,
            allow_public_menu=allow_public_menu,
            notice="❌ Workflow cancelled.",
        )

    if allow_public_menu:

        @escape_router.message(
            StateFilter(*_WIZARD_STATE_GROUPS),
            F.text.in_(_PUBLIC_MENU_BUTTONS),
        )
        async def handle_wizard_public_menu_button(
            message: Message, state: FSMContext
        ) -> None:
            from app.handlers import admin_movie

            admin_movie.cancel_pending_upload_summary(message)
            btn = (message.text or "").strip()
            prev_state = await state.get_state()
            logger.info(
                "Wizard escape via menu button: user_id=%s prev_state=%s button=%r",
                message.from_user.id if message.from_user else None,
                prev_state,
                btn,
            )
            await state.clear()

            from app.handlers import menu

            if btn == BTN_MAIN_MENU:
                await menu.return_to_main_menu(message, state)
            elif btn == BTN_MALAYALAM_LATEST:
                await menu.menu_malayalam_latest(message, state)
            elif btn == BTN_MALAYALAM_DUBBED:
                await menu.menu_malayalam_dubbed(message, state)
            elif btn == BTN_MOVIE_REQUEST:
                await menu.menu_movie_request(message, state)
            elif btn == BTN_HOW_TO_DOWNLOAD:
                await menu.menu_how_to_download(message, state)

    if allow_admin:

        @escape_router.message(
            StateFilter(*_WIZARD_STATE_GROUPS),
            F.text.in_(_ADMIN_DASHBOARD_BUTTONS),
        )
        async def handle_wizard_admin_button(
            message: Message, state: FSMContext
        ) -> None:
            from app.handlers import admin_movie

            admin_movie.cancel_pending_upload_summary(message)
            btn = (message.text or "").strip()
            prev_state = await state.get_state()
            logger.info(
                "Wizard escape via admin button: user_id=%s prev_state=%s button=%r",
                message.from_user.id if message.from_user else None,
                prev_state,
                btn,
            )
            await state.clear()

            if btn in {
                BTN_ADMIN_PANEL,
                BTN_ADMIN_DASHBOARD,
                BTN_ADMIN_DASHBOARD_TITLE,
                BTN_BACK_ADMIN_DASHBOARD,
            }:
                from app.handlers import admin

                await admin.show_admin_panel(message, state)
            elif btn == BTN_USER_MENU:
                from app.handlers import admin

                await admin.handle_user_menu(message, state)
            elif btn in {BTN_MOVIE_MANAGEMENT, BTN_MOVIE_MANAGEMENT_ALT}:
                from app.handlers import admin

                await admin.handle_movie_management_menu(message, state)
            elif btn == BTN_ADMIN_MANAGEMENT:
                from app.handlers import admin

                await admin.handle_admin_management_menu(message, state)
            elif btn == BTN_STATISTICS:
                from app.handlers import admin

                await admin.handle_admin_stats_menu(message, state)
            elif btn == BTN_PENDING_UPLOADS:
                from app.handlers import admin

                await admin.handle_pending_uploads_view(message, state)
            elif btn == BTN_ADD_MOVIE:
                from app.handlers import admin_movie

                await admin_movie.start_add_movie(message, state)
            elif btn == BTN_EDIT_MOVIE:
                from app.handlers import admin_movie_edit

                await admin_movie_edit.start_edit_movie(message, state)
            elif btn == BTN_DELETE_MOVIE:
                from app.handlers import admin_movie_delete

                await admin_movie_delete.start_delete_movie(message, state)
            elif btn == BTN_ARRANGE_MOVIES:
                from app.handlers import admin_movie_arrange

                await admin_movie_arrange.start_arrange_movies(message, state)
            elif btn == BTN_MOVIE_REQUESTS_ADMIN:
                from app.handlers import movie_request

                await movie_request.show_admin_requests(message, state, page=1)

    return escape_router
