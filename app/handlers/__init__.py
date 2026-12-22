"""Handler registry — every router registered in priority order."""

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from app.handlers import (
    admin,
    admin_movie,
    admin_movie_arrange,
    admin_movie_delete,
    admin_movie_edit,
    admin_pending_approval,
    admin_runtime,
    clone_admin,
    basic,
    channel_upload,
    menu,
    movie_request,
    movies,
    subscription,
    wizard_escape,
    years,
)
from app.keyboards.navigation import (
    BTN_ADD_MOVIE,
    BTN_ADMIN_DASHBOARD,
    BTN_ADMIN_MANAGEMENT,
    BTN_ADMIN_PANEL,
    BTN_ARRANGE_MOVIES,
    BTN_BACK_ADMIN_DASHBOARD,
    BTN_DELETE_MOVIE,
    BTN_EDIT_MOVIE,
    BTN_MOVIE_MANAGEMENT,
    BTN_MOVIE_REQUESTS_ADMIN,
    BTN_STATISTICS,
    BTN_USER_MENU,
)
from app.middlewares import ForceSubscribeMiddleware

_ADMIN_ONLY_COMMANDS = (
    "admin",
    "addmovie",
    "editmovie",
    "deletemovie",
    "arrangemovies",
    "logchannel",
    "setcaption",
    "endcaption",
    "clone",
    "clones",
    "cloneactivate",
    "clonestop",
    "fsub1",
    "fsub2",
    "2sub1",
    "2sub2",
    "setcount1",
    "setcount2",
    "unfsub1",
    "unfsub2",
    "fsubstatus",
    "fsubqueue",
)

_ADMIN_ONLY_BUTTONS = frozenset({
    BTN_ADMIN_PANEL,
    BTN_ADD_MOVIE,
    BTN_EDIT_MOVIE,
    BTN_DELETE_MOVIE,
    BTN_ARRANGE_MOVIES,
    BTN_MOVIE_MANAGEMENT,
    "🎬 Movie Management",
    BTN_MOVIE_REQUESTS_ADMIN,
    BTN_ADMIN_MANAGEMENT,
    BTN_STATISTICS,
    BTN_USER_MENU,
    BTN_BACK_ADMIN_DASHBOARD,
    BTN_ADMIN_DASHBOARD,
    "🏠 Admin Dashboard",
    "📥 Pending Uploads",
    "📋 Admin List",
    "📜 Audit Logs",
    "⚙️ Settings",
    "✅ Confirm Existing Movie",
    "🔍 Review Movie",
    "➕ Add as New Movie",
    "✏️ Edit Movie Details",
    "🔍 Select Existing Movie",
    "❌ Reject Upload",
    "🗑 CONFIRM DELETE",
    "🗑 DELETE ANOTHER MOVIE",
})

_PUBLIC_UNAVAILABLE_TEXT = "This option is not available in this bot."


def _build_public_admin_guard_router() -> Router:
    """Catch admin-only buttons/commands in public/clone mode without exposing admin logic."""
    guard = Router(name="public_admin_guard")

    async def _reject_admin_action(message: Message, state: FSMContext) -> None:
        await menu.return_to_main_menu(message, state, text=_PUBLIC_UNAVAILABLE_TEXT)

    guard.message.register(
        _reject_admin_action,
        StateFilter("*"),
        Command(*_ADMIN_ONLY_COMMANDS),
    )
    guard.message.register(
        _reject_admin_action,
        StateFilter("*"),
        F.text.in_(_ADMIN_ONLY_BUTTONS),
    )
    return guard


def setup_routers() -> Router:
    """Combine all routers into one, in registration-priority order."""
    root = Router(name="root")

    # Protect all user-facing catalogue routers against unsubscribed access (idempotent)
    fsub_middleware = ForceSubscribeMiddleware()
    for protected_router in (menu.router, years.router, movies.router, movie_request.router):
        if not getattr(protected_router, "_fsub_middleware_attached", False):
            protected_router.message.middleware(fsub_middleware)
            protected_router._fsub_middleware_attached = True  # type: ignore[attr-defined]

    sub_routers = [
        clone_admin.router,
        channel_upload.router,
        subscription.router,
        subscription.admin_router,
        admin_runtime.router,
        admin_runtime.broadcast_router,
        admin.router,
        wizard_escape.build_wizard_escape_router(
            allow_admin=True, allow_public_menu=True
        ),
        admin_pending_approval.router,
        admin_movie.router,
        admin_movie_arrange.router,
        admin_movie_edit.router,
        admin_movie_delete.router,
        movie_request.router,
        movie_request.admin_router,
        basic.router,
        basic.ping_router,
        menu.router,
        years.router,
        movies.router,
    ]
    for r in sub_routers:
        r._parent_router = None
        root.include_router(r)
    return root


def _attach_fsub_middleware() -> None:
    middleware = ForceSubscribeMiddleware()
    for child in (menu.router, years.router, movies.router, movie_request.router):
        if not getattr(child, "_fsub_middleware_attached", False):
            child.message.middleware(middleware)
            child._fsub_middleware_attached = True  # type: ignore[attr-defined]


def setup_public_routers() -> Router:
    """Build routes served by the public bot process."""
    _attach_fsub_middleware()
    root = Router(name="public")
    root.include_router(_build_public_admin_guard_router())
    root.include_router(
        wizard_escape.build_wizard_escape_router(
            allow_admin=False, allow_public_menu=True
        )
    )
    for child in (
        subscription.router, movie_request.router, basic.router, basic.ping_router,
        admin_runtime.clone_status_router, admin_runtime.broadcast_router, menu.router, years.router, movies.router,
    ):
        child._parent_router = None
        root.include_router(child)
    return root


def setup_controller_routers() -> Router:
    """Build private admin routes; public catalogue handlers are excluded."""
    root = Router(name="controller")
    for child in (
        basic.ping_router,
        clone_admin.router,
        channel_upload.router,
        subscription.admin_router,
        admin_runtime.router,
        admin_runtime.broadcast_router,
        admin.router,
        wizard_escape.build_wizard_escape_router(
            allow_admin=True, allow_public_menu=False
        ),
        admin_pending_approval.router,
        admin_movie.router,
        admin_movie_arrange.router,
        admin_movie_edit.router,
        admin_movie_delete.router,
        movie_request.admin_router,
    ):
        child._parent_router = None
        root.include_router(child)
    return root


__all__ = ["setup_routers", "setup_public_routers", "setup_controller_routers"]
