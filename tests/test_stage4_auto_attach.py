"""Stage 4 tests — Automatic Attachment of Future Uploads to Approved Movies."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.constants import (
    MatchingStatus,
    PendingApprovalStatus,
    PendingProcessingStatus,
    PendingUploadStatus,
)
from app.database.models import MediaItem, Movie, PendingUpload
from app.handlers.channel_upload import UploadNotificationBatcher, handle_channel_media_upload
from app.services import auto_attach_service, pending_approval_service, pending_upload_service
from tests.test_stage3_admin_approval import Stage3InMemorySession, _SessionCtx, _seed_session


async def _record_and_process(
    session: Stage3InMemorySession,
    *,
    msg_id: int,
    file_name: str | None,
    caption: str | None = None,
    media_group_id: str | None = None,
    file_unique_id: str | None = None,
    auto_attach_enabled: bool = True,
):
    rec, created = await pending_upload_service.record_channel_upload(
        session=session,
        channel_id=-100999,
        message_id=msg_id,
        telegram_file_id=f"tg_file_{msg_id}",
        telegram_file_unique_id=file_unique_id or f"tg_uniq_{msg_id}",
        media_type="video",
        file_name=file_name,
        caption=caption,
        media_group_id=media_group_id,
        file_size=1024 * msg_id,
    )
    token = pending_approval_service.get_group_token(rec)
    res = await auto_attach_service.process_future_upload_group(
        session, token, auto_attach_enabled=auto_attach_enabled
    )
    return rec, created, res


@pytest.mark.asyncio
async def test_1_2_24_exact_normalized_title_year_and_multiple_qualities():
    s, _admin, cat = _seed_session()
    mv = Movie(title="Drishyam", release_year=2013, category_id=cat.id, is_active=True)
    s.add(mv)

    rec1, _, res1 = await _record_and_process(
        s, msg_id=1, file_name="Drishyam.2013.720p.mkv"
    )
    assert res1.status == "AUTO_ATTACHED"
    assert res1.matching_method == "EXACT_TITLE_YEAR"
    assert res1.movie.id == mv.id
    assert rec1.approval_status == PendingApprovalStatus.APPROVED.value
    assert rec1.processing_status == PendingProcessingStatus.AUTO_ATTACHED.value
    assert rec1.auto_attached_at is not None

    rec2, _, res2 = await _record_and_process(
        s, msg_id=2, file_name="Drishyam_2013_1080p_WEB-DL.mkv"
    )
    assert res2.status == "AUTO_ATTACHED"
    assert res2.movie.id == mv.id
    assert len(s.movies) == 1
    assert len(s.media_items) == 2


@pytest.mark.asyncio
async def test_3_22_alternate_title_and_exact_year():
    s, _admin, cat = _seed_session()
    mv = Movie(
        title="Lucifer",
        alternate_titles="L2E, Empuraan, Luficer Malayalam",
        release_year=2019,
        category_id=cat.id,
        is_active=True,
    )
    s.add(mv)

    rec, _, res = await _record_and_process(
        s, msg_id=10, file_name="L2E.2019.1080p.HEVC.mkv"
    )
    assert res.status == "AUTO_ATTACHED"
    assert res.matching_method == "ALTERNATE_TITLE_YEAR"
    assert res.movie.id == mv.id
    assert rec.movie_id == mv.id


@pytest.mark.asyncio
async def test_4_unique_title_without_year_requires_review():
    s, _admin, cat = _seed_session()
    mv = Movie(title="Premam", release_year=2015, category_id=cat.id, is_active=True)
    s.add(mv)

    rec, _, res = await _record_and_process(
        s, msg_id=20, file_name="Premam.1080p.mkv"
    )
    assert res.status == "REVIEW_REQUIRED"
    assert rec.approval_status == PendingApprovalStatus.PENDING_APPROVAL.value
    assert rec.matching_status == MatchingStatus.REVIEW_REQUIRED.value
    assert len(s.media_items) == 0


@pytest.mark.asyncio
async def test_5_same_title_different_year_never_auto_attaches():
    s, _admin, cat = _seed_session()
    mv = Movie(title="Drishyam", release_year=2013, category_id=cat.id, is_active=True)
    s.add(mv)

    rec, _, res = await _record_and_process(
        s, msg_id=30, file_name="Drishyam.2025.1080p.mkv"
    )
    assert res.status == "REVIEW_REQUIRED"
    assert res.matching_method == "TITLE_YEAR_MISMATCH"
    assert rec.approval_status == PendingApprovalStatus.PENDING_APPROVAL.value
    assert len(s.media_items) == 0


@pytest.mark.asyncio
async def test_6_multiple_catalogue_candidates_require_review():
    s, _admin, cat = _seed_session()
    m1 = Movie(title="Kammattipaadam", release_year=2016, category_id=cat.id, is_active=True)
    m2 = Movie(title="Kammattipaadam", release_year=2016, category_id=cat.id, is_active=True)
    s.add(m1)
    s.add(m2)

    rec, _, res = await _record_and_process(
        s, msg_id=40, file_name="Kammattipaadam.2016.720p.mkv"
    )
    assert res.status == "REVIEW_REQUIRED"
    assert res.matching_method == "AMBIGUOUS_MULTIPLE_MATCHES"
    assert len(res.candidates) == 2
    assert rec.approval_status == PendingApprovalStatus.PENDING_APPROVAL.value
    assert len(s.media_items) == 0


@pytest.mark.asyncio
async def test_7_8_9_10_low_confidence_missing_title_generic_caption_and_conflict():
    s, _admin, cat = _seed_session()
    mv = Movie(title="Aavesham", release_year=2024, category_id=cat.id, is_active=True)
    s.add(mv)

    # 7 & 8: Missing / malformed title -> LOW confidence -> REVIEW_REQUIRED
    rec_missing, _, res_missing = await _record_and_process(
        s, msg_id=50, file_name="___---.mkv"
    )
    assert res_missing.status == "REVIEW_REQUIRED"
    assert rec_missing.approval_status == PendingApprovalStatus.PENDING_APPROVAL.value

    # 9: Generic filename with valid caption -> never auto-attach on caption only
    rec_generic, _, res_generic = await _record_and_process(
        s, msg_id=51, file_name="video_2024_01.mp4", caption="Aavesham 2024 1080p"
    )
    assert res_generic.status == "REVIEW_REQUIRED"
    assert rec_generic.approval_status == PendingApprovalStatus.PENDING_APPROVAL.value

    # 10: Conflicting filename and caption -> REVIEW_REQUIRED
    rec_conflict, _, res_conflict = await _record_and_process(
        s, msg_id=52, file_name="Manjummel.Boys.2024.1080p.mkv", caption="Premalu 2024"
    )
    assert res_conflict.status == "REVIEW_REQUIRED"
    assert res_conflict.matching_method == "CONFLICTING_FILENAME_CAPTION"
    assert rec_conflict.approval_status == PendingApprovalStatus.PENDING_APPROVAL.value
    assert len(s.media_items) == 0


@pytest.mark.asyncio
async def test_11_12_multipart_and_multi_file_group_auto_attach():
    s, _admin, cat = _seed_session()
    mv = Movie(title="Pushpa 2", release_year=2024, category_id=cat.id, is_active=True)
    s.add(mv)

    r1, _ = await pending_upload_service.record_channel_upload(
        session=s,
        channel_id=-100999,
        message_id=61,
        telegram_file_id="f61",
        telegram_file_unique_id="u61",
        media_type="video",
        file_name="Pushpa.2.2024.Part1.720p.mkv",
    )
    r2, _ = await pending_upload_service.record_channel_upload(
        session=s,
        channel_id=-100999,
        message_id=62,
        telegram_file_id="f62",
        telegram_file_unique_id="u62",
        media_type="video",
        file_name="Pushpa.2.2024.Part2.720p.mkv",
    )
    assert r1.group_key == r2.group_key == "pushpa 2 2024"

    res = await auto_attach_service.process_future_upload_group(s, r1.group_key)
    assert res.status == "AUTO_ATTACHED"
    assert res.processed_count == 2
    assert res.attached_count == 2
    assert len(s.media_items) == 2
    assert all(u.processing_status == PendingProcessingStatus.AUTO_ATTACHED.value for u in (r1, r2))


@pytest.mark.asyncio
async def test_13_14_15_16_17_18_dedup_idempotency_retry_and_concurrency():
    s, _admin, cat = _seed_session()
    mv = Movie(title="Manjummel Boys", release_year=2024, category_id=cat.id, is_active=True)
    s.add(mv)
    s.add(
        MediaItem(
            movie_id=mv.id,
            media_type="video",
            telegram_file_id="f70",
            telegram_file_unique_id="u70",
            storage_channel_id=-100999,
            storage_message_id=70,
            file_name="Manjummel.Boys.2024.1080p.mkv",
            sort_order=0,
            is_active=True,
        )
    )

    # 13: Existing MediaItem duplicate prevention
    rec, created, res = await _record_and_process(
        s,
        msg_id=70,
        file_name="Manjummel.Boys.2024.1080p.mkv",
        file_unique_id="u70",
    )
    assert created is True
    assert res.status == "AUTO_ATTACHED"
    assert res.attached_count == 0
    assert len(s.media_items) == 1  # Never duplicated

    # 15: Telegram duplicate update (same channel_id, message_id)
    rec_dup, created_dup = await pending_upload_service.record_channel_upload(
        session=s,
        channel_id=-100999,
        message_id=70,
        telegram_file_id="f70",
        telegram_file_unique_id="u70",
        media_type="video",
        file_name="Manjummel.Boys.2024.1080p.mkv",
    )
    assert created_dup is False
    assert rec_dup.id == rec.id

    # 16 & 18: Retry / concurrent call after successful attachment
    res_retry = await auto_attach_service.process_future_upload_group(
        s, pending_approval_service.get_group_token(rec)
    )
    assert res_retry.status == "ALREADY_ATTACHED"
    assert res_retry.already_processed is True
    assert len(s.media_items) == 1

    # 17: Retry after partial/DB commit failure
    r_fail, _ = await pending_upload_service.record_channel_upload(
        session=s,
        channel_id=-100999,
        message_id=71,
        telegram_file_id="f71",
        telegram_file_unique_id="u71",
        media_type="video",
        file_name="Manjummel.Boys.2024.4K.mkv",
    )
    s.fail_on_commit = True
    res_err = await auto_attach_service.process_future_upload_group(
        s, pending_approval_service.get_group_token(r_fail)
    )
    assert res_err.status == "ERROR"
    assert s.rolled_back is True

    s.fail_on_commit = False
    # Reset approval_status if in-memory mutated before rollback
    r_fail.approval_status = PendingApprovalStatus.PENDING_APPROVAL.value
    r_fail.processing_status = PendingProcessingStatus.PENDING.value
    res_ok = await auto_attach_service.process_future_upload_group(
        s, pending_approval_service.get_group_token(r_fail)
    )
    assert res_ok.status == "AUTO_ATTACHED"
    assert len(s.media_items) == 2


@pytest.mark.asyncio
async def test_19_20_21_ineligible_inactive_unpublished_and_rejected_movies():
    s, _admin, cat = _seed_session()
    inactive_mv = Movie(
        title="Inactive Film",
        release_year=2024,
        category_id=cat.id,
        is_active=False,
    )
    deleted_mv = Movie(
        title="Deleted Film",
        release_year=2024,
        category_id=cat.id,
        is_active=True,
        deleted_at=datetime.now(timezone.utc),
    )
    s.add(inactive_mv)
    s.add(deleted_mv)

    # 19: Inactive & soft-deleted movies are ineligible
    _, _, r_inact = await _record_and_process(s, msg_id=80, file_name="Inactive.Film.2024.mkv")
    _, _, r_del = await _record_and_process(s, msg_id=81, file_name="Deleted.Film.2024.mkv")
    assert r_inact.status != "AUTO_ATTACHED"
    assert r_del.status != "AUTO_ATTACHED"

    # 20 & 21: Unpublished (pending) or rejected upload in pending_uploads is not a Movie
    s.add(
        PendingUpload(
            channel_id=-100999,
            message_id=82,
            telegram_file_id="f82",
            media_type="video",
            file_name="Rejected.Film.2024.mkv",
            group_key="rejected film 2024",
            detected_title="Rejected Film",
            detected_year=2024,
            approval_status=PendingApprovalStatus.REJECTED.value,
            processing_status=PendingProcessingStatus.REJECTED.value,
        )
    )
    _, _, r_rej = await _record_and_process(s, msg_id=83, file_name="Rejected.Film.2024.720p.mkv")
    assert r_rej.status != "AUTO_ATTACHED"
    assert len(s.media_items) == 0


@pytest.mark.asyncio
async def test_23_sequel_number_preservation():
    s, _admin, cat = _seed_session()
    p1 = Movie(title="Pushpa", release_year=2024, category_id=cat.id, is_active=True)
    p2 = Movie(title="Pushpa 2", release_year=2024, category_id=cat.id, is_active=True)
    s.add(p1)
    s.add(p2)

    rec, _, res = await _record_and_process(
        s, msg_id=90, file_name="Pushpa.2.2024.1080p.mkv"
    )
    assert res.status == "AUTO_ATTACHED"
    assert res.movie.id == p2.id

    # Pushpa 3 should NOT attach to Pushpa or Pushpa 2
    rec3, _, res3 = await _record_and_process(
        s, msg_id=91, file_name="Pushpa.3.2024.1080p.mkv"
    )
    assert res3.status != "AUTO_ATTACHED"
    assert rec3.approval_status == PendingApprovalStatus.PENDING_APPROVAL.value


@pytest.mark.asyncio
async def test_25_review_required_accessible_in_pending_uploads_and_compact_notification():
    s, _admin, cat = _seed_session()
    mv = Movie(title="Aavesham", release_year=2024, category_id=cat.id, is_active=True)
    s.add(mv)

    # Review-required upload stays available in Pending Uploads
    rec_rev, _, res_rev = await _record_and_process(
        s, msg_id=100, file_name="Aavesham.1080p.mkv"
    )
    assert res_rev.status == "REVIEW_REQUIRED"
    groups = await pending_approval_service.get_pending_approval_groups(s, limit=10)
    assert any(g.group_token == rec_rev.group_key for g in groups)

    # Compact informational notification for AUTO_MATCHED has no reply_markup
    bot = MagicMock()
    bot.send_message = AsyncMock()
    batcher = UploadNotificationBatcher(window_seconds=60.0)
    await batcher.enqueue(
        bot=bot,
        owner_id=999001,
        channel_id=-100999,
        message_id=101,
        file_name="Aavesham.2024.1080p.mkv",
        media_type="video",
        file_size=5000,
        group_key="aavesham 2024",
        media_group_id=None,
        status=MatchingStatus.AUTO_MATCHED.value,
        detected_title="Aavesham",
        detected_year=2024,
        quality="1080p",
        matched_movie_title="Aavesham",
    )
    await batcher.flush_batch("group:aavesham 2024")
    assert bot.send_message.await_count == 1
    kwargs = bot.send_message.await_args.kwargs
    assert "AUTOMATICALLY ATTACHED" in kwargs["text"]
    assert "reply_markup" not in kwargs or kwargs["reply_markup"] is None
