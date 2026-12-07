"""Handler registry — every router registered in priority order."""

from aiogram import Router

from app.handlers import (
    admin,
    admin_movie,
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
    years,
)
from app.middlewares import ForceSubscribeMiddleware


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
        admin_pending_approval.router,
        admin_movie.router,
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
        admin_pending_approval.router,
        admin_movie.router,
        admin_movie_edit.router,
        admin_movie_delete.router,
        movie_request.admin_router,
    ):
        child._parent_router = None
        root.include_router(child)
    return root


__all__ = ["setup_routers", "setup_public_routers", "setup_controller_routers"]
