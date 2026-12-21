"""Movie Request service — database operations, spam protection, and admin status updates."""

from __future__ import annotations

from datetime import timedelta
import re

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import AdminPermission, MovieRequestStatus
from app.core.logging import get_logger
from app.database.base import utcnow
from app.database.models.admin import Admin
from app.database.models.movie_request import MovieRequest
from app.services.audit_service import log_audit_event

logger = get_logger(__name__)

DUPLICATE_REQUEST_WINDOW_HOURS = 24


def normalize_request_title(title: str) -> str:
    """Normalize a movie title for duplicate request detection."""
    cleaned = re.sub(r"[^\w\s]", " ", (title or "").lower())
    return " ".join(cleaned.split())


async def create_movie_request(
    session: AsyncSession,
    *,
    user_telegram_id: int,
    username: str | None,
    movie_title: str,
    release_year: int | None = None,
    language: str | None = None,
    additional_details: str | None = None,
) -> tuple[bool, str, MovieRequest | None]:
    """Create a new MovieRequest with duplicate spam protection."""
    clean_title = " ".join((movie_title or "").strip().split())
    if not clean_title:
        return False, "Movie title cannot be empty.", None
    if len(clean_title) > 256:
        return False, "Movie title cannot exceed 256 characters.", None

    norm_title = normalize_request_title(clean_title)
    if not norm_title:
        return False, "Please enter a valid movie title.", None

    cutoff = utcnow() - timedelta(hours=DUPLICATE_REQUEST_WINDOW_HOURS)
    dup_stmt = select(MovieRequest).where(
        MovieRequest.user_telegram_id == user_telegram_id,
        MovieRequest.normalized_title == norm_title,
        MovieRequest.status.in_([
            MovieRequestStatus.PENDING.value,
            MovieRequestStatus.APPROVED.value,
        ]),
        MovieRequest.created_at >= cutoff,
    ).limit(1)
    existing = (await session.execute(dup_stmt)).scalars().first()
    if existing is not None:
        return (
            False,
            f"You already requested '{existing.movie_title}' recently (Request #{existing.id}). Please wait before requesting it again.",
            existing,
        )

    req = MovieRequest(
        user_telegram_id=user_telegram_id,
        username=(username or "").strip()[:64] or None,
        movie_title=clean_title,
        normalized_title=norm_title,
        release_year=release_year,
        language=(language or "").strip()[:64] or None,
        additional_details=(additional_details or "").strip()[:1000] or None,
        status=MovieRequestStatus.PENDING.value,
    )
    session.add(req)
    await session.flush()
    logger.info(
        "Created MovieRequest id=%s user_id=%s title=%r year=%s language=%r",
        req.id,
        user_telegram_id,
        clean_title,
        release_year,
        req.language,
    )
    return True, "Movie request submitted successfully.", req


async def list_movie_requests(
    session: AsyncSession,
    *,
    status: str | None = MovieRequestStatus.PENDING.value,
    page: int = 1,
    page_size: int = 8,
) -> tuple[list[MovieRequest], int]:
    """List MovieRequest records filtered by optional status with pagination."""
    count_stmt = select(func.count(MovieRequest.id))
    list_stmt = select(MovieRequest)
    if status:
        count_stmt = count_stmt.where(MovieRequest.status == status)
        list_stmt = list_stmt.where(MovieRequest.status == status)

    total_count = (await session.execute(count_stmt)).scalar() or 0
    total_pages = max(1, (total_count + page_size - 1) // page_size)
    page = max(1, min(page, total_pages))
    offset = (page - 1) * page_size

    rows = (
        await session.execute(
            list_stmt.order_by(desc(MovieRequest.created_at), desc(MovieRequest.id))
            .offset(offset)
            .limit(page_size)
        )
    ).scalars().all()
    return list(rows), total_count


async def get_movie_request_by_id(
    session: AsyncSession, request_id: int
) -> MovieRequest | None:
    """Fetch a single MovieRequest by primary key."""
    return await session.get(MovieRequest, request_id)


async def update_movie_request_status(
    session: AsyncSession,
    *,
    request_id: int,
    actor_telegram_id: int,
    new_status: MovieRequestStatus | str,
) -> tuple[bool, str, MovieRequest | None]:
    """Update status of a MovieRequest (admin action with permission check & audit)."""
    admin_stmt = select(Admin).where(
        Admin.telegram_id == actor_telegram_id,
        Admin.is_active.is_(True),
    )
    admin = (await session.execute(admin_stmt)).scalar_one_or_none()
    if admin is None or not admin.has_permission(AdminPermission.MOVIES_MANAGE):
        return False, "Unauthorized: You do not have permission to manage movie requests.", None

    status_val = new_status.value if isinstance(new_status, MovieRequestStatus) else str(new_status).upper()
    valid = {s.value for s in MovieRequestStatus}
    if status_val not in valid:
        return False, f"Invalid status: {status_val}", None

    req = await session.get(MovieRequest, request_id)
    if req is None:
        return False, "Movie request not found.", None

    old_status = req.status
    req.status = status_val
    req.handled_by_admin_id = admin.id

    await log_audit_event(
        session=session,
        actor_telegram_id=actor_telegram_id,
        action="movie_request.status_update",
        success=True,
        details=f"Request #{req.id} ('{req.movie_title}') status changed {old_status} -> {status_val}",
    )
    await session.flush()
    return True, f"Request #{req.id} marked as {status_val}.", req


async def get_active_admin_telegram_ids(session: AsyncSession) -> list[int]:
    """Return Telegram IDs of all active admins for request notifications."""
    stmt = select(Admin.telegram_id).where(Admin.is_active.is_(True))
    return [row[0] for row in (await session.execute(stmt)).all()]
