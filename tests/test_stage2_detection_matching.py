"""Stage 2 Tests — Movie Metadata Extraction & Database Matching Engine."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Message, User as TelegramUser
from sqlalchemy.exc import IntegrityError

from app.core.constants import AdminRole, MatchingStatus, PendingUploadStatus
from app.database.models.admin import Admin
from app.database.models.movie import Movie
from app.database.models.pending_upload import PendingUpload
from app.services import pending_upload_service
from app.services.movie_detection_service import (
    extract_movie_metadata,
    match_movie_in_catalogue,
    normalize_title,
)


class Stage2InMemorySession:
    """In-memory async session supporting Movie & PendingUpload queries for Stage 2 tests."""

    def __init__(self, movies: list[Movie] | None = None) -> None:
        self.movies: list[Movie] = movies or []
        self.rows: list[PendingUpload] = []
        self._pending: list[PendingUpload] = []
        self._next_id = 1

    def add(self, obj: PendingUpload) -> None:
        self._pending.append(obj)

    async def flush(self) -> None:
        for obj in self._pending:
            for existing in self.rows:
                if existing.channel_id == obj.channel_id and existing.message_id == obj.message_id:
                    raise IntegrityError("duplicate", {}, Exception("uq_pending_uploads_channel_message"))
            if obj.id is None:
                obj.id = self._next_id
                self._next_id += 1
            self.rows.append(obj)
        self._pending.clear()

    async def commit(self) -> None:
        await self.flush()

    async def rollback(self) -> None:
        self._pending.clear()

    async def execute(self, stmt):
        sql = str(stmt)
        if "FROM movies" in sql:
            active_movies = [m for m in self.movies if m.is_active]
            return MagicMock(scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=active_movies))))

        if "count(" in sql.lower():
            counts: dict[str, int] = {}
            is_group_key = "pending_uploads.group_key" in sql.lower()
            for r in self.rows:
                key = r.group_key if is_group_key else r.status
                if key is not None:
                    counts[key] = counts.get(key, 0) + 1
            return MagicMock(all=MagicMock(return_value=list(counts.items())))

        if "pending_uploads.channel_id =" in sql and "pending_uploads.message_id =" in sql:
            params = stmt.compile().params
            ch_id = params.get("channel_id_1")
            msg_id = params.get("message_id_1")
            match = next(
                (r for r in self.rows if r.channel_id == ch_id and r.message_id == msg_id),
                None,
            )
            return MagicMock(scalar_one_or_none=MagicMock(return_value=match))

        ordered = sorted(self.rows, key=lambda r: (r.detected_at, r.id or 0), reverse=True)
        return MagicMock(scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=ordered))))


# ==============================================================================
# 1. METADATA EXTRACTION & NORMALIZATION TESTS
# ==============================================================================


def test_filename_parsing_and_technical_token_removal():
    m1 = extract_movie_metadata("Pushpa.2.2024.1080p.Part1.mkv")
    assert m1.title == "Pushpa 2"
    assert m1.year == 2024
    assert m1.quality == "1080p"
    assert m1.part == "1"
    assert m1.source == "filename"
    assert m1.confidence == "HIGH"

    m2 = extract_movie_metadata("Aavesham (2024) Malayalam 720p WEB-DL.mp4")
    assert m2.title == "Aavesham"
    assert m2.year == 2024
    assert m2.language == "Malayalam"
    assert m2.quality == "720p"

    m3 = extract_movie_metadata("Premalu.2024.mkv")
    assert m3.title == "Premalu"
    assert m3.year == 2024


def test_caption_fallback_when_filename_generic_or_missing():
    m1 = extract_movie_metadata("video_12345.mp4", "Pushpa 2 (2024) Malayalam 1080p Part 1")
    assert m1.title == "Pushpa 2"
    assert m1.year == 2024
    assert m1.language == "Malayalam"
    assert m1.quality == "1080p"
    assert m1.part == "1"
    assert m1.source == "caption"

    m2 = extract_movie_metadata(None, "Manjummel Boys (2024) 720p")
    assert m2.title == "Manjummel Boys"
    assert m2.year == 2024
    assert m2.quality == "720p"
    assert m2.source == "caption"


def test_title_normalization_variations():
    assert normalize_title("Pushpa 2") == "pushpa 2"
    assert normalize_title("Pushpa.2") == "pushpa 2"
    assert normalize_title("Pushpa_2") == "pushpa 2"
    assert normalize_title("Pushpa-2") == "pushpa 2"
    assert normalize_title("  Pushpa:  2! ") == "pushpa 2"


def test_missing_year_and_malformed_filenames_handled_gracefully():
    m_no_year = extract_movie_metadata("Drishyam.720p.HEVC.mkv")
    assert m_no_year.title == "Drishyam"
    assert m_no_year.year is None
    assert m_no_year.quality == "720p"
    assert m_no_year.confidence == "MEDIUM"

    m_malformed = extract_movie_metadata("___---...mkv", None, media_group_id="grp_x")
    assert m_malformed.title is None
    assert m_malformed.confidence == "LOW"
    assert m_malformed.group_key == "media_group:grp_x"


# ==============================================================================
# 2. DATABASE MATCHING ENGINE TESTS
# ==============================================================================


@pytest.mark.asyncio
async def test_matching_existing_movie_alternate_title_new_and_ambiguous():
    movies = [
        Movie(id=1, title="Pushpa 2", alternate_titles="Pushpa: The Rule", release_year=2024, is_active=True),
        Movie(id=2, title="Leo", release_year=2023, is_active=True),
        Movie(id=3, title="Leo", release_year=2024, is_active=True),
        Movie(id=4, title="Deleted Movie", release_year=2020, is_active=False),
    ]
    session = Stage2InMemorySession(movies=movies)

    # 1. Exact title + year match -> MATCHED
    ext_exact = extract_movie_metadata("Pushpa.2.2024.1080p.Part1.mkv")
    res_exact = await match_movie_in_catalogue(session, ext_exact)  # type: ignore[arg-type]
    assert res_exact.matching_status == MatchingStatus.MATCHED.value
    assert res_exact.matched_movie_id == 1

    # 2. Alternate title match -> MATCHED
    ext_alt = extract_movie_metadata("Pushpa.The.Rule.2024.720p.mkv")
    res_alt = await match_movie_in_catalogue(session, ext_alt)  # type: ignore[arg-type]
    assert res_alt.matching_status == MatchingStatus.MATCHED.value
    assert res_alt.matched_movie_id == 1

    # 3. Different year for existing title -> REVIEW_REQUIRED
    ext_diff_yr = extract_movie_metadata("Pushpa.2.2025.1080p.mkv")
    res_diff_yr = await match_movie_in_catalogue(session, ext_diff_yr)  # type: ignore[arg-type]
    assert res_diff_yr.matching_status == MatchingStatus.REVIEW_REQUIRED.value
    assert res_diff_yr.matched_movie_id is None
    assert len(res_diff_yr.candidates) == 1

    # 4. Ambiguous match (multiple years in DB, no year in filename) -> REVIEW_REQUIRED
    ext_ambig = extract_movie_metadata("Leo.1080p.mkv")
    res_ambig = await match_movie_in_catalogue(session, ext_ambig)  # type: ignore[arg-type]
    assert res_ambig.matching_status == MatchingStatus.REVIEW_REQUIRED.value
    assert res_ambig.matched_movie_id is None
    assert len(res_ambig.candidates) == 2

    # 5. New movie (or soft-deleted movie in DB) -> NEW_MOVIE
    ext_new = extract_movie_metadata("Aavesham.2024.720p.mkv")
    res_new = await match_movie_in_catalogue(session, ext_new)  # type: ignore[arg-type]
    assert res_new.matching_status == MatchingStatus.NEW_MOVIE.value
    assert res_new.matched_movie_id is None


# ==============================================================================
# 3. PENDING UPLOAD PERSISTENCE, GROUPING & ADMIN INSPECTION TESTS
# ==============================================================================


@pytest.mark.asyncio
async def test_pending_upload_grouping_and_admin_inspection_display():
    existing = Movie(id=10, title="Aavesham", release_year=2024, is_active=True)
    leo1 = Movie(id=11, title="Leo", release_year=2023, is_active=True)
    leo2 = Movie(id=12, title="Leo", release_year=2024, is_active=True)
    session = Stage2InMemorySession(movies=[existing, leo1, leo2])

    # Group of 3 separate Pushpa 2 uploads (NEW_MOVIE)
    for idx, fname in enumerate(
        ["Pushpa.2.2024.Part1.mkv", "Pushpa.2.2024.Part2.mkv", "Pushpa.2.2024.1080p.mkv"],
        start=1,
    ):
        rec, created = await pending_upload_service.record_channel_upload(
            session,  # type: ignore[arg-type]
            channel_id=-1003763910569,
            message_id=idx,
            telegram_file_id=f"fid_{idx}",
            media_type="video",
            file_name=fname,
        )
        assert created is True
        assert rec is not None
        assert rec.group_key == "pushpa 2 2024"
        assert rec.matching_status == MatchingStatus.NEW_MOVIE.value

    # Existing movie upload -> MATCHED
    rec_match, _ = await pending_upload_service.record_channel_upload(
        session,  # type: ignore[arg-type]
        channel_id=-1003763910569,
        message_id=4,
        telegram_file_id="fid_4",
        media_type="video",
        file_name="Aavesham.2024.1080p.mkv",
    )
    assert rec_match is not None
    assert rec_match.matching_status == MatchingStatus.MATCHED.value
    assert rec_match.matched_movie_id == 10
    assert rec_match.status == PendingUploadStatus.MATCHED.value

    # Ambiguous upload -> REVIEW_REQUIRED
    rec_rev, _ = await pending_upload_service.record_channel_upload(
        session,  # type: ignore[arg-type]
        channel_id=-1003763910569,
        message_id=5,
        telegram_file_id="fid_5",
        media_type="video",
        file_name="Leo.mkv",
    )
    assert rec_rev is not None
    assert rec_rev.matching_status == MatchingStatus.REVIEW_REQUIRED.value

    # Admin inspection renders NEW MOVIE, EXISTING MOVIE FOUND, and REVIEW REQUIRED
    from app.handlers.admin import handle_pending_uploads_view

    owner = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    msg = AsyncMock(spec=Message)
    msg.text = "📥 Pending Uploads"
    msg.from_user = TelegramUser(id=7412083181, is_bot=False, first_name="Owner")
    msg.answer = AsyncMock()

    storage = MemoryStorage()
    fsm = FSMContext(storage=storage, key=StorageKey(bot_id=1, chat_id=1, user_id=7412083181))

    @asynccontextmanager
    async def fake_session():
        yield session

    with patch("app.handlers.admin.guard_admin", return_value=owner), \
         patch("app.handlers.admin.get_session", fake_session):
        await handle_pending_uploads_view(msg, fsm)

    out_text = msg.answer.call_args[0][0]
    assert "NEW MOVIE" in out_text
    assert "EXISTING MOVIE FOUND" in out_text
    assert "REVIEW REQUIRED" in out_text
    assert "Group files: 3" in out_text
    await storage.close()
