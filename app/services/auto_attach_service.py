"""Stage 4 Automatic Attachment Service for future storage-channel uploads.

Automatically associates high-confidence, unambiguous uploads with already
approved & active catalogue movies without requiring repeated admin approval.
Uncertain or ambiguous uploads are conservatively routed to REVIEW_REQUIRED.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import (
    MatchingStatus,
    PendingApprovalStatus,
    PendingProcessingStatus,
    PendingUploadStatus,
)
from app.core.logging import get_logger
from app.database.base import utcnow
from app.database.models import Movie, PendingUpload
from app.services import audit_service, pending_approval_service
from app.services.movie_detection_service import extract_movie_metadata, normalize_title

logger = get_logger(__name__)


@dataclass(slots=True)
class AutoAttachResult:
    """Structured result of Stage 4 automatic attachment evaluation."""

    status: str  # "AUTO_ATTACHED" | "ALREADY_ATTACHED" | "REVIEW_REQUIRED" | "NOT_ELIGIBLE" | "SKIPPED" | "NOT_FOUND" | "ERROR"
    message: str
    movie: Movie | None = None
    matching_method: str | None = None
    attached_count: int = 0
    processed_count: int = 0
    already_processed: bool = False
    candidates: list[dict[str, Any]] = field(default_factory=list)


def _has_filename_caption_conflict(upload: PendingUpload) -> bool:
    """Return True if filename and caption both yield titles/years that disagree."""
    if not upload.file_name or not upload.caption or not upload.caption.strip():
        return False

    fn_meta = extract_movie_metadata(file_name=upload.file_name, caption=None)
    cap_meta = extract_movie_metadata(file_name=None, caption=upload.caption)

    if (
        fn_meta.normalized_title
        and cap_meta.normalized_title
        and fn_meta.normalized_title != cap_meta.normalized_title
    ):
        return True

    if (
        fn_meta.year is not None
        and cap_meta.year is not None
        and fn_meta.year != cap_meta.year
    ):
        return True

    return False


async def _mark_group_review_required(
    session: AsyncSession,
    pending: list[PendingUpload],
    *,
    method: str,
    candidates: list[dict[str, Any]] | None = None,
) -> None:
    """Conservatively mark a pending group as REVIEW_REQUIRED without attaching."""
    cand_json = json.dumps(candidates, ensure_ascii=False) if candidates else None
    for up in pending:
        up.matching_status = MatchingStatus.REVIEW_REQUIRED.value
        up.matched_movie_id = None
        up.matching_method = method
        if cand_json is not None:
            up.candidate_matches = cand_json
    await session.commit()


async def process_future_upload_group(
    session: AsyncSession,
    group_token: str,
    *,
    auto_attach_enabled: bool = True,
) -> AutoAttachResult:
    """Evaluate a pending upload group and auto-attach only when strictly unambiguous.

    Eligible ONLY when:
    1. ``auto_attach_enabled`` is True.
    2. All pending uploads in the group have HIGH confidence from filename (not caption-only).
    3. No filename/caption conflict and no conflicting metadata within the group.
    4. Normalized title + exact release year match (via primary title or alternate_titles)
       resolves to EXACTLY ONE active, published catalogue Movie.
    """
    uploads = await pending_approval_service.get_uploads_for_group_token(
        session, group_token, only_pending=False, for_update=True
    )
    if not uploads:
        return AutoAttachResult(status="NOT_FOUND", message="No uploads found for group.")

    pending = [
        u for u in uploads if u.approval_status == PendingApprovalStatus.PENDING_APPROVAL.value
    ]
    if not pending:
        # Idempotency: already auto-attached or manually approved
        attached_movie_id = next(
            (
                u.movie_id
                for u in uploads
                if u.approval_status == PendingApprovalStatus.APPROVED.value and u.movie_id
            ),
            None,
        )
        if attached_movie_id is not None:
            mv = await session.get(Movie, attached_movie_id)
            return AutoAttachResult(
                status="ALREADY_ATTACHED",
                message=f"Uploads already attached to '{mv.title if mv else attached_movie_id}'.",
                movie=mv,
                already_processed=True,
            )
        return AutoAttachResult(
            status="SKIPPED",
            message="Uploads are already processed or rejected.",
            already_processed=True,
        )

    if not auto_attach_enabled:
        return AutoAttachResult(
            status="NOT_ELIGIBLE",
            message="Automatic attachment is disabled.",
        )

    # Validate each upload in the group for filename-based HIGH confidence & no conflicts
    group_keys: set[tuple[str, int]] = set()
    for up in pending:
        if _has_filename_caption_conflict(up):
            await _mark_group_review_required(
                session, pending, method="CONFLICTING_FILENAME_CAPTION"
            )
            return AutoAttachResult(
                status="REVIEW_REQUIRED",
                message="Conflicting filename and caption metadata; routed to admin review.",
                matching_method="CONFLICTING_FILENAME_CAPTION",
            )

        re_extracted = extract_movie_metadata(
            file_name=up.file_name,
            caption=up.caption,
            media_group_id=up.media_group_id,
        )
        # Never auto-attach based on caption-only / generic filename, low confidence, or missing year
        if (
            re_extracted.source != "filename"
            or (up.detection_confidence or re_extracted.confidence) != "HIGH"
            or not up.detected_title
            or up.detected_year is None
        ):
            await _mark_group_review_required(
                session, pending, method="UNCERTAIN_METADATA"
            )
            return AutoAttachResult(
                status="REVIEW_REQUIRED",
                message="Uncertain metadata (missing year, generic filename, or low confidence).",
                matching_method="UNCERTAIN_METADATA",
            )

        norm = normalize_title(up.detected_title)
        if not norm:
            await _mark_group_review_required(session, pending, method="MISSING_TITLE")
            return AutoAttachResult(
                status="REVIEW_REQUIRED",
                message="Missing normalized title.",
                matching_method="MISSING_TITLE",
            )
        group_keys.add((norm, up.detected_year))

    if len(group_keys) != 1:
        await _mark_group_review_required(
            session, pending, method="GROUP_METADATA_CONFLICT"
        )
        return AutoAttachResult(
            status="REVIEW_REQUIRED",
            message="Group files have conflicting movie metadata.",
            matching_method="GROUP_METADATA_CONFLICT",
        )

    target_norm_title, target_year = next(iter(group_keys))

    # Query active, published catalogue movies only
    stmt = select(Movie).where(Movie.is_active == True, Movie.deleted_at.is_(None))
    movies = list((await session.execute(stmt)).scalars().all())

    exact_matches: list[tuple[Movie, str]] = []
    other_year_candidates: list[dict[str, Any]] = []

    for mv in movies:
        if not getattr(mv, "is_active", True) or getattr(mv, "deleted_at", None) is not None:
            continue
        primary_norm = normalize_title(mv.title)
        alt_norms = (
            [normalize_title(a) for a in mv.alternate_titles.split(",") if a.strip()]
            if mv.alternate_titles
            else []
        )
        is_primary = primary_norm == target_norm_title
        is_alt = (not is_primary) and (target_norm_title in alt_norms)
        if not (is_primary or is_alt):
            continue

        if mv.release_year == target_year:
            method = "EXACT_TITLE_YEAR" if is_primary else "ALTERNATE_TITLE_YEAR"
            exact_matches.append((mv, method))
        else:
            other_year_candidates.append(
                {"id": mv.id, "title": mv.title, "release_year": mv.release_year}
            )

    if len(exact_matches) > 1:
        cands = [
            {"id": m.id, "title": m.title, "release_year": m.release_year}
            for m, _ in exact_matches
        ]
        await _mark_group_review_required(
            session,
            pending,
            method="AMBIGUOUS_MULTIPLE_MATCHES",
            candidates=cands,
        )
        return AutoAttachResult(
            status="REVIEW_REQUIRED",
            message="Multiple matching approved movies found; routed to admin review.",
            matching_method="AMBIGUOUS_MULTIPLE_MATCHES",
            candidates=cands,
        )

    if len(exact_matches) == 0:
        if other_year_candidates:
            await _mark_group_review_required(
                session,
                pending,
                method="TITLE_YEAR_MISMATCH",
                candidates=other_year_candidates,
            )
            return AutoAttachResult(
                status="REVIEW_REQUIRED",
                message="Title matched catalogue movie(s) with a different release year.",
                matching_method="TITLE_YEAR_MISMATCH",
                candidates=other_year_candidates,
            )
        return AutoAttachResult(
            status="NOT_ELIGIBLE",
            message="No matching approved movie in catalogue.",
        )

    matched_movie, matching_method = exact_matches[0]

    try:
        attached = await pending_approval_service._attach_uploads_to_movie(
            session, matched_movie, pending
        )
        now = utcnow()
        for up in pending:
            up.approval_status = PendingApprovalStatus.APPROVED.value
            up.processing_status = PendingProcessingStatus.AUTO_ATTACHED.value
            up.status = PendingUploadStatus.APPROVED.value
            up.matching_status = MatchingStatus.AUTO_MATCHED.value
            up.matched_movie_id = matched_movie.id
            up.movie_id = matched_movie.id
            up.matching_method = matching_method
            up.approved_at = now
            up.auto_attached_at = now

        await audit_service.log_audit_event(
            session=session,
            actor_telegram_id=0,
            action="pending_upload.auto_attach",
            success=True,
            details=(
                f"Auto-attached {len(pending)} upload(s) (attached={attached}, "
                f"method={matching_method}) to movie '{matched_movie.title}' (id={matched_movie.id})"
            ),
        )
        await session.commit()
        return AutoAttachResult(
            status="AUTO_ATTACHED",
            message=f"Automatically attached {len(pending)} file(s) to '{matched_movie.title}'.",
            movie=matched_movie,
            matching_method=matching_method,
            attached_count=attached,
            processed_count=len(pending),
        )
    except Exception as exc:
        await session.rollback()
        logger.error("Failed Stage 4 auto-attach for group '%s': %s", group_token, exc, exc_info=True)
        return AutoAttachResult(
            status="ERROR",
            message="Database error during automatic attachment; left in pending review.",
        )
