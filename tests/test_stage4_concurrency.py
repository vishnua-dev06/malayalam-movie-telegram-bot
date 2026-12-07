"""Stage 4 real concurrency & database-level uniqueness tests (SQLite + asyncio.gather)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import DefaultClause, create_engine, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.constants import (
    AdminRole,
    PendingApprovalStatus,
    PendingProcessingStatus,
    PendingUploadStatus,
)
from app.database.base import Base
from app.database.models import Admin, Category, MediaItem, Movie, PendingUpload
from app.services import auto_attach_service, pending_approval_service, pending_upload_service


class RealSqliteAsyncSession:
    """Async wrapper over a real SQLAlchemy sync Session backed by SQLite with real constraints.

    Allows running real SQL queries, SAVEPOINTs (begin_nested), and DB unique index
    enforcement concurrently via ``asyncio.gather()`` without requiring external drivers.
    """

    def __init__(self, sync_session: Session, *, yield_before_flush: bool = False) -> None:
        self._s = sync_session
        self.bind = sync_session.get_bind()
        self.yield_before_flush = yield_before_flush

    def add(self, obj: object) -> None:
        self._s.add(obj)

    async def get(self, model: type, ident: int):
        return self._s.get(model, ident)

    async def execute(self, stmt):
        if self.yield_before_flush:
            await asyncio.sleep(0)
        return self._s.execute(stmt)

    async def flush(self) -> None:
        if self.yield_before_flush:
            await asyncio.sleep(0)
        self._s.flush()

    async def commit(self) -> None:
        self._s.commit()

    async def rollback(self) -> None:
        self._s.rollback()

    def begin_nested(self):
        session = self._s

        class _NestedCtx:
            def __init__(self) -> None:
                self._tx = None

            async def __aenter__(self):
                self._tx = session.begin_nested()
                return self._tx

            async def __aexit__(self, exc_type, exc, tb):
                if exc_type is not None:
                    self._tx.rollback()
                    return False
                self._tx.commit()
                return False

        return _NestedCtx()


def _create_sqlite_session_factory(tmp_path: Path):
    db_file = tmp_path / "stage4_concurrency.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False, "timeout": 15.0},
    )
    saved_defaults = []
    for tbl in Base.metadata.tables.values():
        for col in tbl.columns:
            arg = getattr(col.server_default, "arg", None)
            if col.server_default is not None and "now" in str(arg).lower():
                saved_defaults.append((col, col.server_default))
                col.server_default = DefaultClause(text("(CURRENT_TIMESTAMP)"))
    try:
        Base.metadata.create_all(engine)
    finally:
        for col, orig in saved_defaults:
            col.server_default = orig
    return engine, sessionmaker(bind=engine, expire_on_commit=False)


def _seed_movie(factory) -> tuple[int, int]:
    with factory() as s:
        admin = Admin(telegram_id=999001, role=AdminRole.OWNER.value, is_active=True)
        cat = Category(name="Malayalam Movies", slug="malayalam-movies", is_active=True, display_order=1)
        s.add_all([admin, cat])
        s.flush()
        mv = Movie(
            title="Drishyam",
            alternate_titles="Drishyam Malayalam",
            release_year=2013,
            category_id=cat.id,
            is_active=True,
        )
        s.add(mv)
        s.commit()
        return mv.id, cat.id


# ==============================================================================
# 1. Database-Level Unique Index Enforcement Tests
# ==============================================================================


def test_db_unique_constraints_prevent_duplicate_media_items(tmp_path: Path):
    engine, factory = _create_sqlite_session_factory(tmp_path)
    try:
        movie_id, _ = _seed_movie(factory)
        with factory() as s:
            s.add(
                MediaItem(
                    movie_id=movie_id,
                    media_type="video",
                    telegram_file_id="file_A",
                    telegram_file_unique_id="uniq_A",
                    storage_channel_id=-1001,
                    storage_message_id=10,
                    created_at=datetime.now(timezone.utc),
                    is_active=True,
                )
            )
            s.commit()

        # Duplicate telegram_file_unique_id on same movie (different message_id & file_id)
        with factory() as s:
            s.add(
                MediaItem(
                    movie_id=movie_id,
                    media_type="video",
                    telegram_file_id="file_B",
                    telegram_file_unique_id="uniq_A",
                    storage_channel_id=-1001,
                    storage_message_id=11,
                    created_at=datetime.now(timezone.utc),
                    is_active=True,
                )
            )
            with pytest.raises(IntegrityError):
                s.commit()
            s.rollback()

        # Duplicate telegram_file_id on same movie (even when file_unique_id is NULL)
        with factory() as s:
            s.add(
                MediaItem(
                    movie_id=movie_id,
                    media_type="video",
                    telegram_file_id="file_A",
                    telegram_file_unique_id=None,
                    storage_channel_id=-1001,
                    storage_message_id=12,
                    created_at=datetime.now(timezone.utc),
                    is_active=True,
                )
            )
            with pytest.raises(IntegrityError):
                s.commit()
            s.rollback()

        # Duplicate (storage_channel_id, storage_message_id) on same movie
        with factory() as s:
            s.add(
                MediaItem(
                    movie_id=movie_id,
                    media_type="video",
                    telegram_file_id="file_C",
                    telegram_file_unique_id="uniq_C",
                    storage_channel_id=-1001,
                    storage_message_id=10,
                    created_at=datetime.now(timezone.utc),
                    is_active=True,
                )
            )
            with pytest.raises(IntegrityError):
                s.commit()
            s.rollback()
    finally:
        engine.dispose()


# ==============================================================================
# 2. Real Concurrent Execution Tests via asyncio.gather()
# ==============================================================================


@pytest.mark.asyncio
async def test_real_concurrent_same_group_and_same_file_via_asyncio_gather(tmp_path: Path):
    """Two concurrent workers race on the same upload group; DB SAVEPOINT prevents duplicates."""
    engine, factory = _create_sqlite_session_factory(tmp_path)
    try:
        movie_id, _ = _seed_movie(factory)
        with factory() as s:
            async_s = RealSqliteAsyncSession(s)
            rec, created = await pending_upload_service.record_channel_upload(
                session=async_s,
                channel_id=-100999,
                message_id=50,
                telegram_file_id="tg_file_50",
                telegram_file_unique_id="tg_uniq_50",
                media_type="video",
                file_name="Drishyam.2013.1080p.mkv",
            )
            assert created is True
            s.commit()

        token = pending_approval_service.get_group_token(rec)

        async def worker():
            with factory() as ws:
                w_async = RealSqliteAsyncSession(ws, yield_before_flush=True)
                return await auto_attach_service.process_future_upload_group(w_async, token)

        res1, res2 = await asyncio.gather(worker(), worker())
        statuses = {res1.status, res2.status}
        assert "AUTO_ATTACHED" in statuses
        assert statuses <= {"AUTO_ATTACHED", "ALREADY_ATTACHED"}

        with factory() as s:
            count = s.execute(
                select(func.count(MediaItem.id)).where(MediaItem.movie_id == movie_id)
            ).scalar_one()
            assert count == 1
            up = s.get(PendingUpload, rec.id)
            assert up.approval_status == PendingApprovalStatus.APPROVED.value
            assert up.processing_status == PendingProcessingStatus.AUTO_ATTACHED.value
            assert up.movie_id == movie_id

            # Retry after both concurrent calls remains idempotent
            res_retry = await auto_attach_service.process_future_upload_group(
                RealSqliteAsyncSession(s), token
            )
            assert res_retry.status == "ALREADY_ATTACHED"
            assert res_retry.already_processed is True
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_concurrent_different_channel_messages_same_telegram_file(tmp_path: Path):
    """Two different channel posts containing the same Telegram file cannot attach twice."""
    engine, factory = _create_sqlite_session_factory(tmp_path)
    try:
        movie_id, _ = _seed_movie(factory)
        with factory() as s:
            async_s = RealSqliteAsyncSession(s)
            r1, _ = await pending_upload_service.record_channel_upload(
                session=async_s,
                channel_id=-100999,
                message_id=101,
                telegram_file_id="same_file_id",
                telegram_file_unique_id="same_uniq_id",
                media_type="video",
                file_name="Drishyam.2013.720p.mkv",
            )
            r2, _ = await pending_upload_service.record_channel_upload(
                session=async_s,
                channel_id=-100999,
                message_id=102,
                telegram_file_id="different_file_id",
                telegram_file_unique_id="same_uniq_id",
                media_type="video",
                file_name="Drishyam.2013.720p.copy.mkv",
            )
            s.commit()

        # Process the group containing both messages; DB constraint + precheck keeps only 1 MediaItem
        res = await auto_attach_service.process_future_upload_group(
            RealSqliteAsyncSession(factory()), r1.group_key
        )
        assert res.status == "AUTO_ATTACHED"
        with factory() as s:
            count = s.execute(
                select(func.count(MediaItem.id)).where(MediaItem.movie_id == movie_id)
            ).scalar_one()
            assert count == 1
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_concurrent_legitimate_different_qualities_and_multipart_both_attach(tmp_path: Path):
    """Legitimate different files (720p + 1080p, Part1 + Part2) attach without blocking each other."""
    engine, factory = _create_sqlite_session_factory(tmp_path)
    try:
        movie_id, _ = _seed_movie(factory)
        with factory() as s:
            async_s = RealSqliteAsyncSession(s)
            await pending_upload_service.record_channel_upload(
                session=async_s,
                channel_id=-100999,
                message_id=201,
                telegram_file_id="f201",
                telegram_file_unique_id="u201",
                media_type="video",
                file_name="Drishyam.2013.Part1.720p.mkv",
            )
            await pending_upload_service.record_channel_upload(
                session=async_s,
                channel_id=-100999,
                message_id=202,
                telegram_file_id="f202",
                telegram_file_unique_id="u202",
                media_type="video",
                file_name="Drishyam.2013.Part2.1080p.mkv",
            )
            s.commit()

        with factory() as s:
            res = await auto_attach_service.process_future_upload_group(
                RealSqliteAsyncSession(s), "drishyam 2013"
            )
            assert res.status == "AUTO_ATTACHED"
            assert res.attached_count == 2
            count = s.execute(
                select(func.count(MediaItem.id)).where(MediaItem.movie_id == movie_id)
            ).scalar_one()
            assert count == 2
    finally:
        engine.dispose()
