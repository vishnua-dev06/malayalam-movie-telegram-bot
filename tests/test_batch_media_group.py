"""Tests for Telegram media-group / batch upload collection, consolidation, attachment, and delivery."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram.types import Chat, Document, Message, Update, Video
from sqlalchemy import func, select

from app.core.constants import (
    MatchingStatus,
    PendingApprovalStatus,
    PendingProcessingStatus,
)
from app.database.models import MediaItem, Movie, PendingUpload
from app.handlers.channel_upload import UploadNotificationBatcher, handle_channel_media_upload
from app.handlers.movies import deliver_movie_directly
from app.services import (
    auto_attach_service,
    pending_approval_service,
    pending_upload_service,
)
from tests.test_stage4_concurrency import (
    RealSqliteAsyncSession,
    _create_sqlite_session_factory,
    _seed_movie,
)


def _make_channel_media_update(
    *,
    channel_id: int,
    message_id: int,
    file_name: str,
    media_group_id: str | None,
    caption: str | None = None,
    as_document: bool = False,
) -> Update:
    now = datetime.now(timezone.utc)
    kwargs: dict = {
        "message_id": message_id,
        "date": now,
        "chat": Chat(id=channel_id, type="channel", title="Upload Channel"),
        "media_group_id": media_group_id,
        "caption": caption,
    }
    if as_document:
        kwargs["document"] = Document(
            file_id=f"doc_fid_{message_id}",
            file_unique_id=f"doc_uniq_{message_id}",
            file_name=file_name,
            mime_type="video/x-matroska",
            file_size=1024 * 1024 * message_id,
        )
    else:
        kwargs["video"] = Video(
            file_id=f"vid_fid_{message_id}",
            file_unique_id=f"vid_uniq_{message_id}",
            width=1920,
            height=1080,
            duration=3600,
            file_name=file_name,
            mime_type="video/mp4",
            file_size=1024 * 1024 * message_id,
        )
    return Update(update_id=message_id, channel_post=Message(**kwargs))


@pytest.mark.asyncio
async def test_1_2_3_5_6_8_10_file_media_group_auto_attach_and_notification(tmp_path: Path):
    """Uploading 10 files in one media_group_id persists all 10, consolidates, auto-attaches all 10, and sends 1 notification."""
    engine, factory = _create_sqlite_session_factory(tmp_path)
    try:
        movie_id, _ = _seed_movie(factory)  # Drishyam (2013)
        channel_id = -1005610069087
        owner_id = 7412083181
        bot = AsyncMock()
        bot.send_message = AsyncMock()
        batcher = UploadNotificationBatcher(window_seconds=60.0)

        class _Ctx:
            def __init__(self) -> None:
                self._s = factory()

            async def __aenter__(self):
                return RealSqliteAsyncSession(self._s)

            async def __aexit__(self, exc_type, exc, tb):
                self._s.commit()
                self._s.close()
                return False

        settings = SimpleNamespace(
            MOVIE_UPLOAD_CHANNEL_ID=channel_id,
            owner_telegram_id=owner_id,
            AUTO_ATTACH_ENABLED=True,
            AUTO_ATTACH_NOTIFY_ADMIN=True,
        )

        file_names = [
            "Drishyam.2013.480p.mkv",
            "Drishyam.2013.720p.mkv",
            "Drishyam.2013.1080p.mkv",
            "Drishyam.2013.Part1.mkv",
            "Drishyam.2013.Part2.mkv",
            "Drishyam.2013.Part3.mkv",
            "Drishyam.2013.HEVC.mkv",
            "Drishyam.2013.WEB-DL.mkv",
            "Drishyam.2013.Malayalam.mkv",
            "Drishyam.2013.DirectorsCut.mkv",
        ]

        with (
            patch("app.handlers.channel_upload.get_settings", return_value=settings),
            patch("app.handlers.channel_upload.get_session", side_effect=lambda: _Ctx()),
            patch("app.handlers.channel_upload.notification_batcher", batcher),
        ):
            for idx, fname in enumerate(file_names, start=1):
                upd = _make_channel_media_update(
                    channel_id=channel_id,
                    message_id=1000 + idx,
                    file_name=fname,
                    media_group_id="album_10_files",
                    as_document=(idx % 2 == 0),
                )
                msg = upd.channel_post.as_(bot)
                await handle_channel_media_upload(msg)

            # Before flush: all 10 persisted individually, 0 notifications sent yet
            with factory() as s:
                pu_count = s.execute(select(func.count(PendingUpload.id))).scalar_one()
                assert pu_count == 10
                mi_count_before = s.execute(select(func.count(MediaItem.id))).scalar_one()
                assert mi_count_before == 0

            await batcher.flush_batch("album:album_10_files")

        # After flush: all 10 attached to Drishyam (2013), 1 consolidated notification sent
        assert bot.send_message.await_count == 1
        notif_text = bot.send_message.await_args.kwargs["text"]
        assert "AUTOMATICALLY ATTACHED" in notif_text
        assert "Files attached:</b> 10" in notif_text

        with factory() as s:
            mi_count = s.execute(
                select(func.count(MediaItem.id)).where(MediaItem.movie_id == movie_id)
            ).scalar_one()
            assert mi_count == 10
            ups = list(s.execute(select(PendingUpload)).scalars().all())
            assert all(u.approval_status == PendingApprovalStatus.APPROVED.value for u in ups)
            assert all(u.processing_status == PendingProcessingStatus.AUTO_ATTACHED.value for u in ups)
            assert all(u.movie_id == movie_id for u in ups)
            assert len({pending_approval_service.get_group_token(u) for u in ups}) == 1
    finally:
        batcher.clear()
        engine.dispose()


@pytest.mark.asyncio
async def test_4_7_9_10_14_caption_on_one_file_batch_publish_dedup_and_separate_albums(tmp_path: Path):
    """2-file album with caption only on File 1 stays in one batch, separate albums never merge, publish attaches all."""
    engine, factory = _create_sqlite_session_factory(tmp_path)
    try:
        _, cat_id = _seed_movie(factory)
        channel_id = -1005610069087
        with factory() as s:
            async_s = RealSqliteAsyncSession(s)
            # Album 1: File 1 has caption, File 2 has generic filename and NO caption
            r1, c1 = await pending_upload_service.record_channel_upload(
                session=async_s,
                channel_id=channel_id,
                message_id=2001,
                telegram_file_id="f2001",
                telegram_file_unique_id="u2001",
                media_type="video",
                file_name="video_2024_01.mp4",
                caption="Premalu 2024",
                media_group_id="album_one",
            )
            r2, c2 = await pending_upload_service.record_channel_upload(
                session=async_s,
                channel_id=channel_id,
                message_id=2002,
                telegram_file_id="f2002",
                telegram_file_unique_id="u2002",
                media_type="video",
                file_name="video_2024_02.mp4",
                caption=None,
                media_group_id="album_one",
            )
            # Duplicate retry of message 2001
            r1_dup, c1_dup = await pending_upload_service.record_channel_upload(
                session=async_s,
                channel_id=channel_id,
                message_id=2001,
                telegram_file_id="f2001",
                telegram_file_unique_id="u2001",
                media_type="video",
                file_name="video_2024_01.mp4",
                caption="Premalu 2024",
                media_group_id="album_one",
            )
            # Album 2: Separate media_group_id for a different upload
            r3, c3 = await pending_upload_service.record_channel_upload(
                session=async_s,
                channel_id=channel_id,
                message_id=2003,
                telegram_file_id="f2003",
                telegram_file_unique_id="u2003",
                media_type="video",
                file_name="Aavesham.2024.mkv",
                media_group_id="album_two",
            )
            assert c1 is True and c2 is True and c3 is True
            assert c1_dup is False and r1_dup.id == r1.id

            t1 = pending_approval_service.get_group_token(r1)
            t2 = pending_approval_service.get_group_token(r2)
            t3 = pending_approval_service.get_group_token(r3)
            assert t1 == t2 == "album:album_one"
            assert t3 == "album:album_two"

            consolidated = await pending_upload_service.consolidate_and_match_batch(async_s, t1)
            assert len(consolidated) == 2
            assert all(u.detected_title == "Premalu" and u.detected_year == 2024 for u in consolidated)

            pub_res = await pending_approval_service.publish_new_movie_from_uploads(
                async_s,
                actor_telegram_id=999001,
                group_token=t1,
                title="Premalu",
                release_year=2024,
                category_id=cat_id,
            )
            assert pub_res.success is True
            assert pub_res.attached_count == 2

            # Retry publish does not duplicate MediaItems
            pub_retry = await pending_approval_service.publish_new_movie_from_uploads(
                async_s,
                actor_telegram_id=999001,
                group_token=t1,
                title="Premalu",
                release_year=2024,
                category_id=cat_id,
            )
            assert pub_retry.already_processed is True
            mi_count = s.execute(
                select(func.count(MediaItem.id)).where(MediaItem.movie_id == pub_res.movie.id)
            ).scalar_one()
            assert mi_count == 2
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_11_15_conflicting_titles_in_batch_and_concurrent_batch_processing(tmp_path: Path):
    """Conflicting titles in one album route entire batch to REVIEW_REQUIRED; concurrent processing stays safe."""
    engine, factory = _create_sqlite_session_factory(tmp_path)
    try:
        movie_id, _ = _seed_movie(factory)
        with factory() as s:
            async_s = RealSqliteAsyncSession(s)
            await pending_upload_service.record_channel_upload(
                session=async_s,
                channel_id=-100999,
                message_id=3001,
                telegram_file_id="f3001",
                telegram_file_unique_id="u3001",
                media_type="video",
                file_name="Drishyam.2013.mkv",
                media_group_id="conflict_album",
            )
            await pending_upload_service.record_channel_upload(
                session=async_s,
                channel_id=-100999,
                message_id=3002,
                telegram_file_id="f3002",
                telegram_file_unique_id="u3002",
                media_type="video",
                file_name="Premam.2015.mkv",
                media_group_id="conflict_album",
            )
            s.commit()

        with factory() as s:
            async_s = RealSqliteAsyncSession(s)
            await pending_upload_service.consolidate_and_match_batch(async_s, "album:conflict_album")
            auto_res = await auto_attach_service.process_future_upload_group(
                async_s, "album:conflict_album"
            )
            assert auto_res.status == "REVIEW_REQUIRED"
            mi_count = s.execute(
                select(func.count(MediaItem.id)).where(MediaItem.movie_id == movie_id)
            ).scalar_one()
            assert mi_count == 0

        # Concurrent processing on valid 2-file album
        with factory() as s:
            async_s = RealSqliteAsyncSession(s)
            await pending_upload_service.record_channel_upload(
                session=async_s,
                channel_id=-100999,
                message_id=3010,
                telegram_file_id="f3010",
                telegram_file_unique_id="u3010",
                media_type="video",
                file_name="Drishyam.2013.Part1.mkv",
                media_group_id="valid_album",
            )
            await pending_upload_service.record_channel_upload(
                session=async_s,
                channel_id=-100999,
                message_id=3011,
                telegram_file_id="f3011",
                telegram_file_unique_id="u3011",
                media_type="video",
                file_name="Drishyam.2013.Part2.mkv",
                media_group_id="valid_album",
            )
            s.commit()

        async def worker():
            with factory() as ws:
                return await auto_attach_service.process_future_upload_group(
                    RealSqliteAsyncSession(ws, yield_before_flush=True), "album:valid_album"
                )

        r_a, r_b = await asyncio.gather(worker(), worker())
        assert "AUTO_ATTACHED" in {r_a.status, r_b.status}
        with factory() as s:
            mi_count = s.execute(
                select(func.count(MediaItem.id)).where(MediaItem.movie_id == movie_id)
            ).scalar_one()
            assert mi_count == 2
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_12_13_user_delivery_sends_all_10_files_and_continues_on_failure():
    """User clicking a movie with 10 attached MediaItems receives all 10, and failures don't stop the rest."""
    mv = Movie(id=500, title="Batch Movie", release_year=2025, is_active=True)
    items = [
        MediaItem(
            id=i,
            movie_id=500,
            media_type="video",
            telegram_file_id=f"tg_500_{i}",
            telegram_file_unique_id=f"uniq_500_{i}",
            label=f"Batch.Movie.File{i}.mkv",
            sort_order=i,
            is_active=True,
        )
        for i in range(1, 11)
    ]

    bot = AsyncMock()
    # Fail on item #4, succeed on all other 9
    call_idx = 0

    async def fake_send_video(**kwargs):
        nonlocal call_idx
        call_idx += 1
        if call_idx == 4:
            raise RuntimeError("Transient error")

    bot.send_video = AsyncMock(side_effect=fake_send_video)
    bot.copy_message = AsyncMock(side_effect=RuntimeError("No copy"))
    msg = MagicMock()
    msg.chat = SimpleNamespace(id=777)
    msg.from_user = SimpleNamespace(id=777)
    msg.bot = bot
    msg.answer = AsyncMock()

    state = MagicMock()
    state.get_data = AsyncMock(return_value={})

    class _DummyCtx:
        async def __aenter__(self):
            return MagicMock()

        async def __aexit__(self, *args):
            return False

    with (
        patch("app.handlers.movies.get_session", side_effect=lambda: _DummyCtx()),
        patch("app.handlers.movies.get_movie_delivery_bundle", AsyncMock(return_value=(mv, None, items))),
        patch("app.handlers.movies.asyncio.sleep", AsyncMock()),
    ):
        ok = await deliver_movie_directly(msg, state, 500)
        assert ok is True
        assert bot.send_video.await_count == 10
        assert "1 of 10 file(s)" in msg.answer.call_args[0][0]
