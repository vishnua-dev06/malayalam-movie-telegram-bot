"""PendingUpload service — Stage 1 storage channel ingestion & preliminary grouping."""

from __future__ import annotations

import re
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import MatchingStatus, PendingUploadStatus
from app.core.logging import get_logger
from app.database.base import utcnow
from app.database.models.pending_upload import PendingUpload
from app.services.movie_detection_service import (
    extract_movie_metadata,
    match_movie_in_catalogue,
)

logger = get_logger(__name__)

_EXT_PATTERN = re.compile(r"\.[a-z0-9]{2,5}$", re.IGNORECASE)
_NOISE_TOKENS = {
    "480p",
    "720p",
    "1080p",
    "2160p",
    "4k",
    "hd",
    "fhd",
    "uhd",
    "hdrip",
    "webrip",
    "webdl",
    "web",
    "dl",
    "bluray",
    "brrip",
    "dvdrip",
    "cam",
    "hdcam",
    "predvd",
    "x264",
    "x265",
    "h264",
    "h265",
    "hevc",
    "avc",
    "aac",
    "ac3",
    "ddp",
    "dd5",
    "10bit",
    "8bit",
    "esub",
    "msub",
    "sub",
    "subs",
    "part1",
    "part2",
    "part3",
    "part4",
    "part",
    "cd1",
    "cd2",
    "disc1",
    "disc2",
}


def compute_preliminary_group_key(
    file_name: str | None,
    caption: str | None,
    media_group_id: str | None = None,
) -> str | None:
    """Compute a normalized preliminary grouping key for Stage 1 uploads.

    Examples:
        ``Pushpa.2.2024.Part1.mkv`` -> ``"pushpa 2 2024"``
        ``Pushpa.2.2024.1080p.mkv`` -> ``"pushpa 2 2024"``
    """
    source = (file_name or "").strip()
    if source:
        source = _EXT_PATTERN.sub("", source)
    elif caption:
        source = caption.strip().splitlines()[0]

    if source:
        cleaned = re.sub(r"[._\-\[\]\(\)]+", " ", source.lower())
        cleaned = re.sub(r"\bpart\s*\d+\b", " ", cleaned)
        tokens = [
            tok
            for tok in cleaned.split()
            if tok not in _NOISE_TOKENS
        ]
        normalized = " ".join(tokens).strip()
        if normalized:
            return normalized[:256]

    if media_group_id:
        return f"media_group:{media_group_id}"[:256]
    return None


async def get_pending_upload_by_channel_message(
    session: AsyncSession,
    channel_id: int,
    message_id: int,
) -> PendingUpload | None:
    """Fetch a PendingUpload by its unique (channel_id, message_id) pair."""
    stmt = select(PendingUpload).where(
        PendingUpload.channel_id == channel_id,
        PendingUpload.message_id == message_id,
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def record_channel_upload(
    session: AsyncSession,
    *,
    channel_id: int,
    message_id: int,
    telegram_file_id: str,
    media_type: str,
    telegram_file_unique_id: str | None = None,
    file_name: str | None = None,
    caption: str | None = None,
    mime_type: str | None = None,
    file_size: int | None = None,
    media_group_id: str | None = None,
    uploaded_at: datetime | None = None,
    status: str = PendingUploadStatus.DETECTED.value,
) -> tuple[PendingUpload | None, bool]:
    """Persist a detected channel upload idempotently.

    Returns ``(record, created)``. If ``(channel_id, message_id)`` already exists,
    returns ``(existing, False)`` without creating a duplicate row.
    """
    existing = await get_pending_upload_by_channel_message(session, channel_id, message_id)
    if existing is not None:
        logger.info(
            "Duplicate channel upload ignored: channel_id=%s message_id=%s",
            channel_id,
            message_id,
        )
        return existing, False

    extracted = extract_movie_metadata(
        file_name=file_name,
        caption=caption,
        media_group_id=media_group_id,
    )
    match_result = await match_movie_in_catalogue(session, extracted)
    effective_status = (
        PendingUploadStatus.MATCHED.value
        if match_result.matching_status == MatchingStatus.MATCHED.value
        else status
    )

    record = PendingUpload(
        channel_id=channel_id,
        message_id=message_id,
        media_group_id=media_group_id,
        telegram_file_id=telegram_file_id,
        telegram_file_unique_id=telegram_file_unique_id,
        media_type=media_type,
        file_name=file_name[:256] if file_name else None,
        caption=caption,
        mime_type=mime_type[:128] if mime_type else None,
        file_size=file_size,
        group_key=extracted.group_key,
        detected_title=extracted.title[:256] if extracted.title else None,
        detected_year=extracted.year,
        detected_quality=extracted.quality,
        detected_language=extracted.language,
        detected_part=extracted.part,
        detection_confidence=extracted.confidence,
        matching_status=match_result.matching_status,
        matched_movie_id=match_result.matched_movie_id,
        candidate_matches=match_result.candidates_json(),
        status=effective_status,
        uploaded_at=uploaded_at,
        detected_at=utcnow(),
    )

    try:
        session.add(record)
        await session.flush()
        logger.info(
            "Recorded pending upload id=%s channel_id=%s message_id=%s type=%s file_name=%s group_key=%s",
            record.id,
            channel_id,
            message_id,
            media_type,
            file_name,
            extracted.group_key,
        )
        return record, True
    except IntegrityError:
        await session.rollback()
        existing = await get_pending_upload_by_channel_message(session, channel_id, message_id)
        logger.info(
            "Concurrent duplicate channel upload handled safely: channel_id=%s message_id=%s",
            channel_id,
            message_id,
        )
        return existing, False


async def get_recent_pending_uploads(
    session: AsyncSession,
    limit: int = 20,
    statuses: tuple[str, ...] | None = None,
) -> list[PendingUpload]:
    """Return the most recently detected pending uploads."""
    stmt = select(PendingUpload).order_by(PendingUpload.detected_at.desc(), PendingUpload.id.desc())
    if statuses:
        stmt = stmt.where(PendingUpload.status.in_(statuses))
    stmt = stmt.limit(limit)
    return list((await session.execute(stmt)).scalars().all())


async def get_pending_upload_counts(session: AsyncSession) -> dict[str, int]:
    """Return counts of PendingUpload rows grouped by status."""
    stmt = select(PendingUpload.status, func.count(PendingUpload.id)).group_by(PendingUpload.status)
    rows = (await session.execute(stmt)).all()
    return {status: count for status, count in rows}


async def get_group_file_counts(session: AsyncSession) -> dict[str, int]:
    """Return counts of PendingUpload rows grouped by group_key."""
    stmt = (
        select(PendingUpload.group_key, func.count(PendingUpload.id))
        .where(PendingUpload.group_key.is_not(None))
        .group_by(PendingUpload.group_key)
    )
    rows = (await session.execute(stmt)).all()
    return {gkey: count for gkey, count in rows if gkey}


async def consolidate_and_match_batch(
    session: AsyncSession,
    group_token: str,
) -> list[PendingUpload]:
    """Consolidate metadata and catalogue matching across all pending files in a batch.

    Ensures an album where only one file has a caption (or where files have different
    qualities/parts) is evaluated as a single logical batch, and conflicting titles/years
    route the entire batch to REVIEW_REQUIRED.
    """
    from app.core.constants import PendingApprovalStatus
    from app.services import pending_approval_service
    from app.services.movie_detection_service import (
        ExtractedMovieMetadata,
        match_movie_in_catalogue,
        normalize_title,
    )

    uploads = await pending_approval_service.get_uploads_for_group_token(
        session, group_token, only_pending=True
    )
    if not uploads:
        return []

    distinct_titles: set[str] = set()
    distinct_years: set[int] = set()
    best_title: str | None = None
    best_year: int | None = None
    best_language: str | None = None
    best_confidence = "LOW"
    best_source = "unknown"

    conf_rank = {"HIGH": 3, "MEDIUM": 2, "LOW": 1}

    for up in uploads:
        if up.detected_title:
            norm = normalize_title(up.detected_title)
            if norm:
                distinct_titles.add(norm)
            up_conf = up.detection_confidence or "LOW"
            if best_title is None or conf_rank.get(up_conf, 0) > conf_rank.get(best_confidence, 0):
                best_title = up.detected_title
                best_confidence = up_conf
        if up.detected_year is not None:
            distinct_years.add(up.detected_year)
            if best_year is None:
                best_year = up.detected_year
        if up.detected_language and best_language is None:
            best_language = up.detected_language
        ext = extract_movie_metadata(
            file_name=up.file_name,
            caption=up.caption,
            media_group_id=up.media_group_id,
        )
        if ext.source == "filename" and ext.title:
            best_source = "filename"

    if len(distinct_titles) > 1 or len(distinct_years) > 1:
        for up in uploads:
            up.matching_status = MatchingStatus.REVIEW_REQUIRED.value
            up.matched_movie_id = None
            up.matching_method = "GROUP_METADATA_CONFLICT"
        await session.commit()
        return uploads

    if best_title:
        norm_title = normalize_title(best_title)
        consolidated_meta = ExtractedMovieMetadata(
            title=best_title,
            normalized_title=norm_title,
            year=best_year,
            quality=None,
            language=best_language,
            part=None,
            confidence=best_confidence,
            source=best_source,
            group_key=f"{norm_title} {best_year}"[:256] if (norm_title and best_year) else norm_title,
        )
        match_res = await match_movie_in_catalogue(session, consolidated_meta)
        for up in uploads:
            if not up.detected_title:
                up.detected_title = best_title[:256]
            if up.detected_year is None and best_year is not None:
                up.detected_year = best_year
            if not up.detected_language and best_language:
                up.detected_language = best_language
            up.matching_status = match_res.matching_status
            up.matched_movie_id = match_res.matched_movie_id
            up.candidate_matches = match_res.candidates_json()
        await session.commit()

    return uploads
