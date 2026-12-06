"""Stage 3 Pending Approval & Movie Publishing Service.

Handles transactional admin approval, existing movie association,
new movie creation & publishing, rejection, duplicate protection,
and idempotency for monitored storage-channel uploads.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import (
    AdminPermission,
    MAX_FILES_PER_MOVIE,
    MatchingStatus,
    PendingApprovalStatus,
    PendingProcessingStatus,
    PendingUploadStatus,
)
from app.core.logging import get_logger
from app.database.base import utcnow
from app.database.models import Category, MediaItem, Movie, PendingUpload
from app.services import admin_service, audit_service
from app.services.movie_detection_service import normalize_title
from app.utils.validators import is_valid_release_year

logger = get_logger(__name__)


@dataclass(slots=True)
class PendingUploadGroupSummary:
    """Grouped pending uploads awaiting admin review/approval."""

    group_token: str
    group_key: str | None
    detected_title: str | None
    detected_year: int | None
    detected_quality: str | None
    detected_language: str | None
    matching_status: str
    matched_movie_id: int | None
    candidate_matches: list[dict[str, Any]] = field(default_factory=list)
    uploads: list[PendingUpload] = field(default_factory=list)

    @property
    def file_count(self) -> int:
        return len(self.uploads)

    @property
    def display_title(self) -> str:
        return self.detected_title or (
            self.uploads[0].file_name if self.uploads and self.uploads[0].file_name else self.group_token
        )


@dataclass(slots=True)
class DuplicateCheckResult:
    """Outcome of re-checking the catalogue for duplicate active movies."""

    status: str  # "NONE" | "SINGLE" | "AMBIGUOUS"
    movie: Movie | None = None
    candidates: list[Movie] = field(default_factory=list)


@dataclass(slots=True)
class ApprovalResult:
    """Structured outcome for Stage 3 approval, publishing, or rejection."""

    success: bool
    message: str
    movie: Movie | None = None
    duplicate_movie: Movie | None = None
    duplicate_candidates: list[Movie] = field(default_factory=list)
    already_processed: bool = False
    processed_count: int = 0
    attached_count: int = 0


def get_group_token(upload: PendingUpload) -> str:
    """Return stable batch/group token for a PendingUpload.

    Uses ``album:<media_group_id>`` as the primary identifier whenever a Telegram
    media group ID is present so all files in an album stay in one batch.
    """
    if upload.media_group_id:
        return f"album:{upload.media_group_id}"
    if upload.group_key:
        return upload.group_key
    return f"upload:{upload.id}"


def _parse_candidates(raw: str | None) -> list[dict[str, Any]]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [c for c in parsed if isinstance(c, dict)]
    except Exception:
        pass
    return []


def _apply_row_lock(stmt: Any, session: AsyncSession) -> Any:
    """Apply SELECT ... FOR UPDATE on dialects that support row-level locking (e.g., PostgreSQL)."""
    bind = getattr(session, "bind", None)
    dialect_name = getattr(getattr(bind, "dialect", None), "name", None)
    if dialect_name and dialect_name != "sqlite":
        return stmt.with_for_update()
    return stmt


async def get_uploads_for_group_token(
    session: AsyncSession,
    group_token: str,
    *,
    only_pending: bool = False,
    for_update: bool = False,
) -> list[PendingUpload]:
    """Fetch PendingUpload records for an ``album:<media_group_id>``, ``group_key``, or ``upload:<id>`` token."""
    if group_token.startswith("album:"):
        mg_id = group_token.split(":", 1)[1]
        stmt = select(PendingUpload).where(PendingUpload.media_group_id == mg_id)
    elif group_token.startswith("upload:"):
        try:
            upload_id = int(group_token.split(":", 1)[1])
        except ValueError:
            return []
        stmt = select(PendingUpload).where(PendingUpload.id == upload_id)
    else:
        stmt = select(PendingUpload).where(PendingUpload.group_key == group_token)

    if only_pending:
        stmt = stmt.where(
            PendingUpload.approval_status == PendingApprovalStatus.PENDING_APPROVAL.value
        )

    stmt = stmt.order_by(PendingUpload.message_id.asc(), PendingUpload.id.asc())
    if for_update:
        stmt = _apply_row_lock(stmt, session)
    return list((await session.execute(stmt)).scalars().all())


async def get_pending_approval_groups(
    session: AsyncSession,
    *,
    limit: int = 15,
) -> list[PendingUploadGroupSummary]:
    """List pending upload groups awaiting Stage 3 admin approval, newest first."""
    stmt = (
        select(PendingUpload)
        .where(PendingUpload.approval_status == PendingApprovalStatus.PENDING_APPROVAL.value)
        .order_by(PendingUpload.detected_at.desc(), PendingUpload.id.desc())
    )
    rows = list((await session.execute(stmt)).scalars().all())

    groups: dict[str, PendingUploadGroupSummary] = {}
    for row in rows:
        token = get_group_token(row)
        grp = groups.get(token)
        if grp is None:
            if len(groups) >= limit:
                continue
            grp = PendingUploadGroupSummary(
                group_token=token,
                group_key=row.group_key,
                detected_title=row.detected_title,
                detected_year=row.detected_year,
                detected_quality=row.detected_quality,
                detected_language=row.detected_language,
                matching_status=row.matching_status or MatchingStatus.NEW_MOVIE.value,
                matched_movie_id=row.matched_movie_id,
                candidate_matches=_parse_candidates(row.candidate_matches),
                uploads=[row],
            )
            groups[token] = grp
        else:
            grp.uploads.append(row)
            if not grp.detected_title and row.detected_title:
                grp.detected_title = row.detected_title
            if grp.detected_year is None and row.detected_year is not None:
                grp.detected_year = row.detected_year
            if not grp.detected_quality and row.detected_quality:
                grp.detected_quality = row.detected_quality
            if not grp.detected_language and row.detected_language:
                grp.detected_language = row.detected_language
            if grp.matched_movie_id is None and row.matched_movie_id is not None:
                grp.matched_movie_id = row.matched_movie_id
            if not grp.candidate_matches and row.candidate_matches:
                grp.candidate_matches = _parse_candidates(row.candidate_matches)

    for grp in groups.values():
        grp.uploads.sort(key=lambda u: (u.message_id, u.id))
    return list(groups.values())


async def find_duplicate_movie(
    session: AsyncSession,
    title: str,
    release_year: int | None,
) -> DuplicateCheckResult:
    """Re-check active catalogue movies for a matching title (and year when given).

    Never silently picks a single movie when multiple active movies share the
    same normalized title without a disambiguating release year.
    """
    norm = normalize_title(title)
    if not norm:
        return DuplicateCheckResult(status="NONE")

    stmt = select(Movie).where(Movie.is_active == True)
    movies = list((await session.execute(stmt)).scalars().all())
    title_matches: list[Movie] = []
    for mv in movies:
        names = [mv.title]
        if mv.alternate_titles:
            names.extend(alt.strip() for alt in mv.alternate_titles.split(",") if alt.strip())
        if any(normalize_title(n) == norm for n in names):
            title_matches.append(mv)

    if not title_matches:
        return DuplicateCheckResult(status="NONE")

    if release_year is not None:
        exact = [m for m in title_matches if m.release_year == release_year]
        if len(exact) == 1:
            return DuplicateCheckResult(status="SINGLE", movie=exact[0], candidates=exact)
        if len(exact) > 1:
            return DuplicateCheckResult(status="AMBIGUOUS", candidates=exact)
        return DuplicateCheckResult(status="NONE")

    if len(title_matches) == 1:
        return DuplicateCheckResult(
            status="SINGLE", movie=title_matches[0], candidates=title_matches
        )
    return DuplicateCheckResult(status="AMBIGUOUS", candidates=title_matches)


async def _authorize_admin(
    session: AsyncSession,
    actor_telegram_id: int,
    action: str,
) -> tuple[Any | None, str | None]:
    admin = await admin_service.get_admin(session, actor_telegram_id, include_inactive=False)
    if admin is None or not admin.has_permission(AdminPermission.MOVIES_MANAGE.value):
        await audit_service.log_audit_event(
            session=session,
            actor_telegram_id=actor_telegram_id,
            action=action,
            success=False,
            details="Unauthorized Stage 3 approval attempt (lacks movies.manage permission)",
        )
        await session.commit()
        return None, "Unauthorized: You do not have permission to approve or publish movies."
    return admin, None


async def _attach_uploads_to_movie(
    session: AsyncSession,
    movie: Movie,
    uploads: list[PendingUpload],
) -> int:
    """Attach PendingUpload files as MediaItems on ``movie`` safely under concurrency.

    Combines:
    1. Row-level locking on the target Movie (when supported by dialect).
    2. Pre-check against active MediaItems on ``movie``.
    3. Per-item SAVEPOINT (``begin_nested``) + ``IntegrityError`` handling backed by
       DB-level partial unique indexes on ``media_items``.
    """
    lock_movie_stmt = _apply_row_lock(
        select(Movie).where(Movie.id == movie.id), session
    )
    await session.execute(lock_movie_stmt)

    existing_stmt = select(MediaItem).where(
        MediaItem.movie_id == movie.id,
        MediaItem.is_active == True,
    )
    existing_items = list((await session.execute(existing_stmt)).scalars().all())

    seen_unique_ids = {
        m.telegram_file_unique_id for m in existing_items if m.telegram_file_unique_id
    }
    seen_file_ids = {m.telegram_file_id for m in existing_items if m.telegram_file_id}
    seen_channel_msgs = {
        (m.storage_channel_id, m.storage_message_id)
        for m in existing_items
        if m.storage_channel_id is not None and m.storage_message_id is not None
    }

    next_sort = max((m.sort_order for m in existing_items), default=-1) + 1
    attached = 0

    for idx, up in enumerate(uploads, start=1):
        if len(existing_items) + attached >= MAX_FILES_PER_MOVIE:
            break
        if up.telegram_file_unique_id and up.telegram_file_unique_id in seen_unique_ids:
            continue
        if up.telegram_file_id in seen_file_ids:
            continue
        if (up.channel_id, up.message_id) in seen_channel_msgs:
            continue

        label = (
            (up.file_name or "").strip()
            or (f"Part {up.detected_part}" if up.detected_part else "")
            or f"File {idx}"
        )[:128]
        item = MediaItem(
            movie_id=movie.id,
            media_type=up.media_type,
            telegram_file_id=up.telegram_file_id,
            telegram_file_unique_id=up.telegram_file_unique_id,
            storage_channel_id=up.channel_id,
            storage_message_id=up.message_id,
            caption=up.caption,
            label=label,
            file_name=up.file_name,
            file_size=up.file_size,
            sort_order=next_sort,
            is_active=True,
        )
        try:
            async with session.begin_nested():
                session.add(item)
                await session.flush()
        except IntegrityError:
            logger.info(
                "Duplicate MediaItem prevented by DB constraint (movie_id=%s file_unique_id=%s channel=%s msg=%s)",
                movie.id,
                up.telegram_file_unique_id,
                up.channel_id,
                up.message_id,
            )
            continue

        next_sort += 1
        attached += 1

        if up.telegram_file_unique_id:
            seen_unique_ids.add(up.telegram_file_unique_id)
        seen_file_ids.add(up.telegram_file_id)
        seen_channel_msgs.add((up.channel_id, up.message_id))

    if not movie.media_file_id and uploads:
        first = uploads[0]
        movie.media_file_id = first.telegram_file_id
        movie.media_type = first.media_type
        movie.storage_channel_id = first.channel_id
        movie.storage_message_id = first.message_id

    return attached


async def approve_existing_movie_uploads(
    session: AsyncSession,
    actor_telegram_id: int,
    group_token: str,
    target_movie_id: int,
) -> ApprovalResult:
    """Associate a pending upload group with an existing active Movie."""
    admin, err = await _authorize_admin(
        session, actor_telegram_id, "pending_upload.approve_existing_failed"
    )
    if admin is None:
        return ApprovalResult(success=False, message=err or "Unauthorized.")

    movie = await session.get(Movie, target_movie_id)
    if movie is None or not movie.is_active:
        return ApprovalResult(
            success=False,
            message="Selected existing movie was not found or is inactive.",
        )

    uploads = await get_uploads_for_group_token(
        session, group_token, only_pending=False, for_update=True
    )
    if not uploads:
        return ApprovalResult(success=False, message="No pending uploads found for this group.")

    pending = [
        u for u in uploads if u.approval_status == PendingApprovalStatus.PENDING_APPROVAL.value
    ]
    if not pending:
        if any(
            u.approval_status == PendingApprovalStatus.APPROVED.value
            and u.movie_id == target_movie_id
            for u in uploads
        ):
            return ApprovalResult(
                success=True,
                message=f"Uploads were already approved and associated with '{movie.title}'.",
                movie=movie,
                already_processed=True,
            )
        return ApprovalResult(
            success=False,
            message="These uploads have already been processed or rejected.",
            already_processed=True,
        )

    try:
        attached = await _attach_uploads_to_movie(session, movie, pending)
        now = utcnow()
        for up in pending:
            up.approval_status = PendingApprovalStatus.APPROVED.value
            up.processing_status = PendingProcessingStatus.PROCESSED.value
            up.status = PendingUploadStatus.APPROVED.value
            up.approved_by_admin_id = admin.id
            up.approved_at = now
            up.movie_id = movie.id

        await audit_service.log_audit_event(
            session=session,
            actor_telegram_id=actor_telegram_id,
            action="pending_upload.approve_existing",
            success=True,
            details=(
                f"Associated {len(pending)} pending upload(s) (attached={attached}) "
                f"with existing movie '{movie.title}' (id={movie.id})"
            ),
        )
        await session.commit()
        return ApprovalResult(
            success=True,
            message=f"Associated {len(pending)} file(s) with '{movie.title}'.",
            movie=movie,
            processed_count=len(pending),
            attached_count=attached,
        )
    except Exception as exc:
        await session.rollback()
        logger.error("Failed approving existing movie uploads: %s", exc, exc_info=True)
        return ApprovalResult(
            success=False,
            message="Database error while associating uploads with the existing movie.",
        )


async def publish_new_movie_from_uploads(
    session: AsyncSession,
    actor_telegram_id: int,
    group_token: str,
    *,
    title: str,
    release_year: int | None,
    category_id: int,
    force_duplicate_check: bool = True,
) -> ApprovalResult:
    """Create a new Movie in the catalogue and associate all pending uploads in a transaction."""
    admin, err = await _authorize_admin(
        session, actor_telegram_id, "pending_upload.publish_new_failed"
    )
    if admin is None:
        return ApprovalResult(success=False, message=err or "Unauthorized.")

    clean_title = (title or "").strip()
    if not clean_title:
        return ApprovalResult(success=False, message="Movie title cannot be empty.")
    if len(clean_title) > 256:
        return ApprovalResult(success=False, message="Movie title cannot exceed 256 characters.")
    if release_year is not None and not is_valid_release_year(release_year):
        return ApprovalResult(
            success=False,
            message=f"Invalid release year '{release_year}'. Must be between 1900 and 2100.",
        )

    cat = await session.get(Category, category_id)
    if cat is None or not cat.is_active:
        return ApprovalResult(
            success=False,
            message="Selected category does not exist or is inactive.",
        )

    uploads = await get_uploads_for_group_token(
        session, group_token, only_pending=False, for_update=True
    )
    if not uploads:
        return ApprovalResult(success=False, message="No pending uploads found for this group.")

    pending = [
        u for u in uploads if u.approval_status == PendingApprovalStatus.PENDING_APPROVAL.value
    ]
    if not pending:
        approved_movie_id = next(
            (
                u.movie_id
                for u in uploads
                if u.approval_status == PendingApprovalStatus.APPROVED.value and u.movie_id
            ),
            None,
        )
        if approved_movie_id:
            existing_mv = await session.get(Movie, approved_movie_id)
            return ApprovalResult(
                success=True,
                message=f"This upload group was already published as '{existing_mv.title if existing_mv else clean_title}'.",
                movie=existing_mv,
                already_processed=True,
            )
        return ApprovalResult(
            success=False,
            message="These uploads have already been processed or rejected.",
            already_processed=True,
        )

    if force_duplicate_check:
        dup_res = await find_duplicate_movie(session, clean_title, release_year)
        if dup_res.status == "SINGLE" and dup_res.movie is not None:
            dup = dup_res.movie
            return ApprovalResult(
                success=False,
                message=(
                    f"A matching movie '{dup.title}'"
                    f"{f' ({dup.release_year})' if dup.release_year else ''} already exists in the catalogue."
                ),
                duplicate_movie=dup,
                duplicate_candidates=dup_res.candidates,
            )
        if dup_res.status == "AMBIGUOUS":
            return ApprovalResult(
                success=False,
                message=(
                    f"Multiple active movies named '{clean_title}' exist in the catalogue. "
                    "Please select the matching movie or cancel."
                ),
                duplicate_candidates=dup_res.candidates,
            )

    try:
        first = pending[0]
        language = next((u.detected_language for u in pending if u.detected_language), None)
        quality = next((u.detected_quality for u in pending if u.detected_quality), None)

        movie = Movie(
            title=clean_title,
            release_year=release_year,
            category_id=category_id,
            language=language,
            quality=quality,
            media_file_id=first.telegram_file_id,
            media_type=first.media_type,
            storage_channel_id=first.channel_id,
            storage_message_id=first.message_id,
            created_by=admin.id,
            is_active=True,
            is_latest=True,
        )
        session.add(movie)
        await session.flush()

        attached = await _attach_uploads_to_movie(session, movie, pending)
        now = utcnow()
        for up in pending:
            up.approval_status = PendingApprovalStatus.APPROVED.value
            up.processing_status = PendingProcessingStatus.PROCESSED.value
            up.status = PendingUploadStatus.APPROVED.value
            up.approved_by_admin_id = admin.id
            up.approved_at = now
            up.movie_id = movie.id

        await audit_service.log_audit_event(
            session=session,
            actor_telegram_id=actor_telegram_id,
            action="pending_upload.publish_new_movie",
            success=True,
            details=(
                f"Published new movie '{movie.title}' (id={movie.id}, "
                f"year={movie.release_year}, category_id={movie.category_id}, "
                f"files={attached})"
            ),
        )
        await session.commit()
        return ApprovalResult(
            success=True,
            message=f"Movie '{movie.title}' published with {attached} file(s).",
            movie=movie,
            processed_count=len(pending),
            attached_count=attached,
        )
    except Exception as exc:
        await session.rollback()
        logger.error("Failed publishing new movie from pending uploads: %s", exc, exc_info=True)
        return ApprovalResult(
            success=False,
            message="Database error while publishing the movie.",
        )


async def reject_pending_uploads(
    session: AsyncSession,
    actor_telegram_id: int,
    group_token: str,
) -> ApprovalResult:
    """Mark all pending uploads in a group as REJECTED without deleting DB rows or channel posts."""
    admin, err = await _authorize_admin(
        session, actor_telegram_id, "pending_upload.reject_failed"
    )
    if admin is None:
        return ApprovalResult(success=False, message=err or "Unauthorized.")

    uploads = await get_uploads_for_group_token(
        session, group_token, only_pending=False, for_update=True
    )
    if not uploads:
        return ApprovalResult(success=False, message="No pending uploads found for this group.")

    pending = [
        u for u in uploads if u.approval_status == PendingApprovalStatus.PENDING_APPROVAL.value
    ]
    if not pending:
        if all(u.approval_status == PendingApprovalStatus.REJECTED.value for u in uploads):
            return ApprovalResult(
                success=True,
                message="These uploads were already rejected.",
                already_processed=True,
            )
        return ApprovalResult(
            success=False,
            message="These uploads have already been approved and cannot be rejected.",
            already_processed=True,
        )

    try:
        now = utcnow()
        for up in pending:
            up.approval_status = PendingApprovalStatus.REJECTED.value
            up.processing_status = PendingProcessingStatus.REJECTED.value
            up.status = PendingUploadStatus.REJECTED.value
            up.rejected_by_admin_id = admin.id
            up.rejected_at = now

        await audit_service.log_audit_event(
            session=session,
            actor_telegram_id=actor_telegram_id,
            action="pending_upload.reject",
            success=True,
            details=f"Rejected {len(pending)} pending upload(s) for group '{group_token}'",
        )
        await session.commit()
        return ApprovalResult(
            success=True,
            message=f"Rejected {len(pending)} pending upload(s). Records preserved for inspection.",
            processed_count=len(pending),
        )
    except Exception as exc:
        await session.rollback()
        logger.error("Failed rejecting pending uploads: %s", exc, exc_info=True)
        return ApprovalResult(
            success=False,
            message="Database error while rejecting uploads.",
        )

