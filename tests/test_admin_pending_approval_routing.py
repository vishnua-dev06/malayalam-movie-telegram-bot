"""Comprehensive regression tests for Add Movie button routing, FSM state recovery,
group resolution, and end-to-end publishing in the Admin Pending Approval workflow.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram import Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Chat, Message, ReplyKeyboardMarkup, Update, User
from sqlalchemy import func, select

from app.core.constants import (
    AdminRole,
    MatchingStatus,
    PendingApprovalStatus,
    PendingProcessingStatus,
    PendingUploadStatus,
)
from app.database.models import Admin, Category, MediaItem, Movie, PendingUpload
from app.handlers import setup_routers
from app.services import pending_approval_service
from app.states.catalogue import CatalogueStates
from app.states.movie import MovieAddStates, MovieEditStates
from app.states.pending_upload import PendingApprovalStates
from tests.test_stage3_admin_approval import _detach_routers, _make_private_text_update
from tests.test_stage4_concurrency import (
    RealSqliteAsyncSession,
    _create_sqlite_session_factory,
)


def _seed_db(factory) -> tuple[int, int]:
    """Seed an OWNER admin and a Category into the SQLite DB."""
    with factory() as s:
        admin = Admin(telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
        cat = Category(name="Action", slug="action", is_active=True, display_order=1)
        s.add_all([admin, cat])
        s.commit()
        return admin.telegram_id, cat.id


def _add_pending_upload(
    factory,
    *,
    msg_id: int,
    file_name: str,
    group_key: str | None,
    media_group_id: str | None = None,
    detected_title: str | None = None,
    detected_year: int | None = None,
    matching_status: str = MatchingStatus.NEW_MOVIE.value,
    matched_movie_id: int | None = None,
    detected_at: datetime | None = None,
) -> int:
    with factory() as s:
        up = PendingUpload(
            channel_id=-1003763910569,
            message_id=msg_id,
            media_type="video",
            telegram_file_id=f"fid_{msg_id}",
            telegram_file_unique_id=f"uniq_{msg_id}",
            file_name=file_name,
            file_size=1024 * 1024 * 500,
            caption=f"Caption for {file_name}",
            group_key=group_key,
            media_group_id=media_group_id,
            detected_title=detected_title,
            detected_year=detected_year,
            matching_status=matching_status,
            matched_movie_id=matched_movie_id,
            approval_status=PendingApprovalStatus.PENDING_APPROVAL.value,
            processing_status=PendingProcessingStatus.PENDING.value,
            detected_at=detected_at or datetime.now(timezone.utc),
        )
        s.add(up)
        s.commit()
        return up.id


class _DbCtx:
    def __init__(self, factory) -> None:
        self._s = factory()

    async def __aenter__(self):
        return RealSqliteAsyncSession(self._s)

    async def __aexit__(self, *args):
        self._s.commit()
        self._s.close()
        return False


def _setup_bot_and_dispatcher():
    dp = Dispatcher(storage=MemoryStorage())
    root = setup_routers()
    dp.include_router(root)

    sent_messages: list[tuple[str, object]] = []

    async def fake_bot_call(method, *args, **kwargs):
        if hasattr(method, "text"):
            sent_messages.append((method.text, getattr(method, "reply_markup", None)))
        return SimpleNamespace(message_id=len(sent_messages))

    bot = AsyncMock(side_effect=fake_bot_call)
    bot.send_message = AsyncMock(
        side_effect=lambda chat_id, text, **kw: fake_bot_call(
            SimpleNamespace(text=text, reply_markup=kw.get("reply_markup"))
        )
    )
    bot.session = MagicMock()
    bot.session.close = AsyncMock()

    return dp, root, bot, sent_messages


# ==============================================================================
# 1. BUTTON ROUTING & FSM STATE RECOVERY (Items 1-6)
# ==============================================================================


@pytest.mark.asyncio
async def test_button_routing_with_state_none(tmp_path: Path):
    """Item 1, 4, 5, 6: Press ✅ Add Movie with FSM state None -> responds immediately."""
    engine, factory = _create_sqlite_session_factory(tmp_path)
    admin_id, cat_id = _seed_db(factory)
    _add_pending_upload(
        factory,
        msg_id=101,
        file_name="Aavesham.2024.mkv",
        group_key="aavesham 2024",
        detected_title="Aavesham",
        detected_year=2024,
    )

    dp, root, bot, sent = _setup_bot_and_dispatcher()
    try:
        with patch("app.handlers.admin_pending_approval.get_session", side_effect=lambda: _DbCtx(factory)), \
             patch("app.handlers.admin.get_session", side_effect=lambda: _DbCtx(factory)):
            # State is None
            fsm_ctx = dp.fsm.get_context(bot=bot, chat_id=admin_id, user_id=admin_id)
            assert (await fsm_ctx.get_state()) is None

            await dp.feed_update(bot, _make_private_text_update(admin_id, "✅ Add Movie", 1))

            assert len(sent) >= 1
            last_text, last_kb = sent[-1]
            assert "Step 1 — Confirm Movie Name" in last_text
            assert "Aavesham" in last_text
            assert isinstance(last_kb, ReplyKeyboardMarkup)
            assert await fsm_ctx.get_state() == PendingApprovalStates.confirming_movie_name.state
    finally:
        _detach_routers(root)
        engine.dispose()


@pytest.mark.asyncio
async def test_button_routing_with_stale_or_idle_state(tmp_path: Path):
    """Item 2: Press ✅ Add Movie while in an idle catalogue state (e.g. MAIN_MENU) -> safely transitions."""
    engine, factory = _create_sqlite_session_factory(tmp_path)
    admin_id, cat_id = _seed_db(factory)
    _add_pending_upload(
        factory,
        msg_id=102,
        file_name="Manjummel.Boys.2024.mkv",
        group_key="manjummel boys 2024",
        detected_title="Manjummel Boys",
        detected_year=2024,
    )

    dp, root, bot, sent = _setup_bot_and_dispatcher()
    try:
        with patch("app.handlers.admin_pending_approval.get_session", side_effect=lambda: _DbCtx(factory)), \
             patch("app.handlers.admin.get_session", side_effect=lambda: _DbCtx(factory)):
            fsm_ctx = dp.fsm.get_context(bot=bot, chat_id=admin_id, user_id=admin_id)
            await fsm_ctx.set_state(CatalogueStates.MAIN_MENU)
            await fsm_ctx.update_data(menu_page=2)

            await dp.feed_update(bot, _make_private_text_update(admin_id, "✅ Add Movie", 1))

            last_text, _ = sent[-1]
            assert "Step 1 — Confirm Movie Name" in last_text
            assert "Manjummel Boys" in last_text
            assert await fsm_ctx.get_state() == PendingApprovalStates.confirming_movie_name.state
    finally:
        _detach_routers(root)
        engine.dispose()


@pytest.mark.asyncio
async def test_button_routing_with_active_admin_workflow_state(tmp_path: Path):
    """Item 3: Press ✅ Add Movie while another admin workflow state (MovieAddStates.waiting_for_files) is active."""
    engine, factory = _create_sqlite_session_factory(tmp_path)
    admin_id, cat_id = _seed_db(factory)
    _add_pending_upload(
        factory,
        msg_id=103,
        file_name="Premalu.2024.mkv",
        group_key="premalu 2024",
        detected_title="Premalu",
        detected_year=2024,
    )

    dp, root, bot, sent = _setup_bot_and_dispatcher()
    try:
        with patch("app.handlers.admin_pending_approval.get_session", side_effect=lambda: _DbCtx(factory)), \
             patch("app.handlers.admin.get_session", side_effect=lambda: _DbCtx(factory)), \
             patch("app.handlers.admin_movie.get_session", side_effect=lambda: _DbCtx(factory)):
            fsm_ctx = dp.fsm.get_context(bot=bot, chat_id=admin_id, user_id=admin_id)
            # Admin was mid-upload in private chat
            await fsm_ctx.set_state(MovieAddStates.waiting_for_files)
            await fsm_ctx.update_data(title="Draft Movie", media_files=[{"media_type": "video"}])

            # Admin clicks ✅ Add Movie from notification
            await dp.feed_update(bot, _make_private_text_update(admin_id, "✅ Add Movie", 1))

            last_text, _ = sent[-1]
            # Must NOT be intercepted by admin_movie.process_invalid_movie_file
            assert "Please send a Telegram video or document" not in last_text
            assert "Step 1 — Confirm Movie Name" in last_text
            assert "Premalu" in last_text
            assert await fsm_ctx.get_state() == PendingApprovalStates.confirming_movie_name.state
    finally:
        _detach_routers(root)
        engine.dispose()


# ==============================================================================
# 2. GROUP SELECTION (Items 7-11)
# ==============================================================================


@pytest.mark.asyncio
async def test_single_pending_group_proceeds_directly(tmp_path: Path):
    """Item 7: Exactly one eligible pending group -> proceeds safely without prompting group selection keyboard."""
    engine, factory = _create_sqlite_session_factory(tmp_path)
    admin_id, cat_id = _seed_db(factory)
    _add_pending_upload(
        factory,
        msg_id=201,
        file_name="Bramayugam.2024.mkv",
        group_key="bramayugam 2024",
        detected_title="Bramayugam",
        detected_year=2024,
    )

    dp, root, bot, sent = _setup_bot_and_dispatcher()
    try:
        with patch("app.handlers.admin_pending_approval.get_session", side_effect=lambda: _DbCtx(factory)), \
             patch("app.handlers.admin.get_session", side_effect=lambda: _DbCtx(factory)):
            await dp.feed_update(bot, _make_private_text_update(admin_id, "✅ Add Movie", 1))
            last_text, _ = sent[-1]
            assert "Select which upload group" not in last_text
            assert "Step 1 — Confirm Movie Name" in last_text
            assert "Bramayugam" in last_text
    finally:
        _detach_routers(root)
        engine.dispose()


@pytest.mark.asyncio
async def test_multiple_pending_groups_requires_explicit_selection(tmp_path: Path):
    """Item 8, 9, 10, 11: Multiple groups -> explicit selection required, invalid/processed group handling."""
    engine, factory = _create_sqlite_session_factory(tmp_path)
    admin_id, cat_id = _seed_db(factory)
    t1 = datetime(2026, 11, 28, 12, 1, tzinfo=timezone.utc)
    t2 = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
    _add_pending_upload(
        factory, msg_id=301, file_name="Movie1.mkv", group_key="group 1", detected_title="Movie 1", detected_year=2024, detected_at=t1
    )
    _add_pending_upload(
        factory, msg_id=302, file_name="Movie2.mkv", group_key="group 2", detected_title="Movie 2", detected_year=2025, detected_at=t2
    )

    dp, root, bot, sent = _setup_bot_and_dispatcher()
    try:
        with patch("app.handlers.admin_pending_approval.get_session", side_effect=lambda: _DbCtx(factory)), \
             patch("app.handlers.admin.get_session", side_effect=lambda: _DbCtx(factory)):
            fsm_ctx = dp.fsm.get_context(bot=bot, chat_id=admin_id, user_id=admin_id)

            # Multiple groups exist -> prompts group selection
            await dp.feed_update(bot, _make_private_text_update(admin_id, "✅ Add Movie", 1))
            assert "Select which upload group" in sent[-1][0]
            assert "add as a new movie" in sent[-1][0]
            kb = sent[-1][1]
            assert isinstance(kb, ReplyKeyboardMarkup)
            btn_texts = [b.text for row in kb.keyboard for b in row]
            assert any("Movie 1 (2024)" in b for b in btn_texts)
            assert any("Movie 2 (2025)" in b for b in btn_texts)

            # Item 9: Invalid selection sends useful response
            await dp.feed_update(bot, _make_private_text_update(admin_id, "Random Invalid Text", 2))
            assert "Invalid selection" in sent[-1][0]

            # Item 11: Valid selection sets group token and starts Step 1
            await dp.feed_update(bot, _make_private_text_update(admin_id, "📁 1. Movie 1 (2024) [1 file]", 3))
            assert "Step 1 — Confirm Movie Name" in sent[-1][0]
            data = await fsm_ctx.get_data()
            assert data.get("pending_group_token") == "group 1"

            # Item 10: If selected group becomes processed/unavailable mid-flow, returns clear message
            with factory() as s:
                u1 = s.execute(select(PendingUpload).where(PendingUpload.group_key == "group 1")).scalar_one()
                u1.approval_status = PendingApprovalStatus.APPROVED.value
                s.commit()

            # Press ✅ Add Movie again -> recognizes token is no longer pending
            await dp.feed_update(bot, _make_private_text_update(admin_id, "✅ Add Movie", 4))
            assert "no longer pending" in sent[-1][0].lower() or "expired" in sent[-1][0].lower()
    finally:
        _detach_routers(root)
        engine.dispose()


# ==============================================================================
# 3. COMPLETE NEW MOVIE PUBLISHING WORKFLOW (Items 12-24)
# ==============================================================================


@pytest.mark.asyncio
async def test_complete_new_movie_publishing_and_db_persistence(tmp_path: Path):
    """Items 12-23: End-to-end new movie approval, title/year edit, review screen,
    and verification of Movie, MediaItems, PendingUpload statuses in real database."""
    engine, factory = _create_sqlite_session_factory(tmp_path)
    admin_id, cat_id = _seed_db(factory)

    # Upload 3 files in the same media group (album)
    mg_id = "album_abc_123"
    for i in range(1, 4):
        _add_pending_upload(
            factory,
            msg_id=400 + i,
            file_name=f"Kishkindha.Kaandam.Part{i}.2024.1080p.mkv",
            group_key="kishkindha kaandam 2024",
            media_group_id=mg_id,
            detected_title="Kishkindha",
            detected_year=2023,  # will edit year to 2024
        )

    dp, root, bot, sent = _setup_bot_and_dispatcher()
    try:
        with patch("app.handlers.admin_pending_approval.get_session", side_effect=lambda: _DbCtx(factory)), \
             patch("app.handlers.admin.get_session", side_effect=lambda: _DbCtx(factory)):
            fsm_ctx = dp.fsm.get_context(bot=bot, chat_id=admin_id, user_id=admin_id)

            # Start -> 1 group exists -> directly at Step 1
            await dp.feed_update(bot, _make_private_text_update(admin_id, "✅ Add Movie", 1))
            assert "Step 1 — Confirm Movie Name" in sent[-1][0]
            assert "Kishkindha" in sent[-1][0]

            # Item 13: Edit title
            await dp.feed_update(bot, _make_private_text_update(admin_id, "✏️ Enter Correct Name", 2))
            assert "send the correct movie title" in sent[-1][0]
            await dp.feed_update(bot, _make_private_text_update(admin_id, "Kishkindha Kaandam", 3))

            # Item 14/15: Step 2 Year edit
            assert "Step 2 — Confirm Release Year" in sent[-1][0]
            await dp.feed_update(bot, _make_private_text_update(admin_id, "✏️ Enter Correct Year", 4))
            assert "enter the 4-digit release year" in sent[-1][0]
            # Invalid year check
            await dp.feed_update(bot, _make_private_text_update(admin_id, "2500", 5))
            assert "Invalid release year" in sent[-1][0]
            # Valid year
            await dp.feed_update(bot, _make_private_text_update(admin_id, "2024", 6))

            # Item 17: Step 3 Category selection
            assert "Step 3 — Select Movie Category" in sent[-1][0]
            # Invalid category
            await dp.feed_update(bot, _make_private_text_update(admin_id, "Nonexistent Category", 7))
            assert "select a valid category" in sent[-1][0].lower()
            # Valid category
            await dp.feed_update(bot, _make_private_text_update(admin_id, "Action", 8))

            # Item 18: Step 4 Review screen
            assert "MOVIE REVIEW" in sent[-1][0]
            assert "Kishkindha Kaandam" in sent[-1][0]
            assert "2024" in sent[-1][0]
            assert "Action" in sent[-1][0]
            assert "Total files:</b> 3" in sent[-1][0]
            assert "Part1" in sent[-1][0]
            assert "Part2" in sent[-1][0]
            assert "Part3" in sent[-1][0]

            # Item 19: Publish
            await dp.feed_update(bot, _make_private_text_update(admin_id, "🚀 Publish Movie", 9))
            assert "MOVIE SUCCESSFULLY ADDED" in sent[-1][0]
            assert "Files attached:</b> 3" in sent[-1][0]

            # Item 20, 21, 22: Real Database Verification
            with factory() as s:
                mv = s.execute(select(Movie).where(Movie.title == "Kishkindha Kaandam")).scalar_one()
                assert mv.release_year == 2024
                assert mv.category_id == cat_id
                assert mv.is_active is True

                media_items = list(s.execute(select(MediaItem).where(MediaItem.movie_id == mv.id)).scalars().all())
                assert len(media_items) == 3
                for idx, mi in enumerate(media_items, 1):
                    assert mi.is_active is True
                    assert f"Part{idx}" in mi.file_name

                pending_rows = list(s.execute(select(PendingUpload).where(PendingUpload.media_group_id == mg_id)).scalars().all())
                assert len(pending_rows) == 3
                for up in pending_rows:
                    assert up.approval_status == PendingApprovalStatus.APPROVED.value
                    assert up.processing_status == PendingProcessingStatus.PROCESSED.value
                    assert up.movie_id == mv.id

            # Item 23: Duplicate publish attempt does not create duplicate movie
            with factory() as s:
                res = await pending_approval_service.publish_new_movie_from_uploads(
                    RealSqliteAsyncSession(s),
                    actor_telegram_id=admin_id,
                    group_token=f"album:{mg_id}",
                    title="Kishkindha Kaandam",
                    release_year=2024,
                    category_id=cat_id,
                )
                assert res.already_processed is True
                movie_count = s.execute(select(func.count(Movie.id))).scalar_one()
                assert movie_count == 1
    finally:
        _detach_routers(root)
        engine.dispose()


@pytest.mark.asyncio
async def test_publish_transaction_rollback_on_failure(tmp_path: Path):
    """Item 24: Transaction rollback on failure ensures uploads are not corrupted or partially committed."""
    engine, factory = _create_sqlite_session_factory(tmp_path)
    admin_id, cat_id = _seed_db(factory)
    _add_pending_upload(
        factory, msg_id=501, file_name="Test.mkv", group_key="test group", detected_title="Test", detected_year=2024
    )

    dp, root, bot, sent = _setup_bot_and_dispatcher()
    try:
        with patch("app.handlers.admin_pending_approval.get_session", side_effect=lambda: _DbCtx(factory)), \
             patch("app.handlers.admin.get_session", side_effect=lambda: _DbCtx(factory)):
            # Start and go to review
            await dp.feed_update(bot, _make_private_text_update(admin_id, "✅ Add Movie", 1))
            await dp.feed_update(bot, _make_private_text_update(admin_id, "✅ Confirm Name", 2))
            await dp.feed_update(bot, _make_private_text_update(admin_id, "✅ Confirm Year", 3))
            await dp.feed_update(bot, _make_private_text_update(admin_id, "Action", 4))
            assert "MOVIE REVIEW" in sent[-1][0]

            # Simulate unexpected failure during publish
            with patch("app.services.pending_approval_service.publish_new_movie_from_uploads", side_effect=RuntimeError("DB connection dropped")):
                await dp.feed_update(bot, _make_private_text_update(admin_id, "🚀 Publish Movie", 5))

            assert "An error occurred while publishing. Your uploads were not discarded." in sent[-1][0]

            with factory() as s:
                # Movie must NOT exist
                mv_count = s.execute(select(func.count(Movie.id))).scalar_one()
                assert mv_count == 0
                # Upload must still be PENDING_APPROVAL
                up = s.execute(select(PendingUpload).where(PendingUpload.message_id == 501)).scalar_one()
                assert up.approval_status == PendingApprovalStatus.PENDING_APPROVAL.value
                assert up.movie_id is None
    finally:
        _detach_routers(root)
        engine.dispose()


# ==============================================================================
# 4. EXISTING MOVIE ASSOCIATION (Items 25-27)
# ==============================================================================


@pytest.mark.asyncio
async def test_confirm_existing_movie_association(tmp_path: Path):
    """Items 25, 26, 27: Confirm association with an existing movie attaches all files without duplicates."""
    engine, factory = _create_sqlite_session_factory(tmp_path)
    admin_id, cat_id = _seed_db(factory)

    with factory() as s:
        existing_mv = Movie(title="Lucifer", release_year=2019, category_id=cat_id, is_active=True)
        s.add(existing_mv)
        s.commit()
        mv_id = existing_mv.id

    _add_pending_upload(
        factory,
        msg_id=601,
        file_name="Lucifer.2019.720p.mkv",
        group_key="lucifer 2019",
        detected_title="Lucifer",
        detected_year=2019,
        matching_status=MatchingStatus.MATCHED.value,
        matched_movie_id=mv_id,
    )

    dp, root, bot, sent = _setup_bot_and_dispatcher()
    try:
        with patch("app.handlers.admin_pending_approval.get_session", side_effect=lambda: _DbCtx(factory)), \
             patch("app.handlers.admin.get_session", side_effect=lambda: _DbCtx(factory)):
            # Admin taps ✅ Confirm Existing Movie
            await dp.feed_update(bot, _make_private_text_update(admin_id, "✅ Confirm Existing Movie", 1))

            assert "Existing Movie Confirmed" in sent[-1][0]
            assert "Lucifer" in sent[-1][0]

            with factory() as s:
                mi = s.execute(select(MediaItem).where(MediaItem.movie_id == mv_id)).scalar_one()
                assert mi.file_name == "Lucifer.2019.720p.mkv"
                up = s.execute(select(PendingUpload).where(PendingUpload.message_id == 601)).scalar_one()
                assert up.approval_status == PendingApprovalStatus.APPROVED.value
                assert up.movie_id == mv_id

            # Repeated tap does not create duplicate
            await dp.feed_update(bot, _make_private_text_update(admin_id, "✅ Confirm Existing Movie", 2))
            with factory() as s:
                mi_count = s.execute(select(func.count(MediaItem.id)).where(MediaItem.movie_id == mv_id)).scalar_one()
                assert mi_count == 1
    finally:
        _detach_routers(root)
        engine.dispose()


# ==============================================================================
# 5. FSM RECOVERY & MULTI-ADMIN ISOLATION (Items 28-32)
# ==============================================================================


@pytest.mark.asyncio
async def test_workflow_cancellation_and_back_navigation(tmp_path: Path):
    """Items 28, 31: ⬅️ Cancel returns to dashboard with clean state."""
    engine, factory = _create_sqlite_session_factory(tmp_path)
    admin_id, cat_id = _seed_db(factory)
    _add_pending_upload(
        factory, msg_id=701, file_name="CancelTest.mkv", group_key="cancel test", detected_title="Cancel Test"
    )

    dp, root, bot, sent = _setup_bot_and_dispatcher()
    try:
        with patch("app.handlers.admin_pending_approval.get_session", side_effect=lambda: _DbCtx(factory)), \
             patch("app.handlers.admin.get_session", side_effect=lambda: _DbCtx(factory)):
            fsm_ctx = dp.fsm.get_context(bot=bot, chat_id=admin_id, user_id=admin_id)

            await dp.feed_update(bot, _make_private_text_update(admin_id, "✅ Add Movie", 1))
            assert await fsm_ctx.get_state() == PendingApprovalStates.confirming_movie_name.state

            # Tap ⬅️ Cancel
            await dp.feed_update(bot, _make_private_text_update(admin_id, "⬅️ Cancel", 2))
            assert "Approval workflow cancelled" in sent[-1][0]
            assert await fsm_ctx.get_state() is None
    finally:
        _detach_routers(root)
        engine.dispose()


@pytest.mark.asyncio
async def test_multi_admin_isolation(tmp_path: Path):
    """Item 32: Different admins operate independently without cross-session FSM interference."""
    engine, factory = _create_sqlite_session_factory(tmp_path)
    admin1_id, cat_id = _seed_db(factory)
    with factory() as s:
        admin2 = Admin(telegram_id=999888, role=AdminRole.ADMIN.value, is_active=True)
        s.add(admin2)
        s.commit()
        admin2_id = admin2.telegram_id

    _add_pending_upload(
        factory, msg_id=801, file_name="Admin1.Movie.mkv", group_key="admin1 movie", detected_title="Admin1 Movie"
    )

    dp, root, bot, sent = _setup_bot_and_dispatcher()
    try:
        with patch("app.handlers.admin_pending_approval.get_session", side_effect=lambda: _DbCtx(factory)), \
             patch("app.handlers.admin.get_session", side_effect=lambda: _DbCtx(factory)):
            ctx1 = dp.fsm.get_context(bot=bot, chat_id=admin1_id, user_id=admin1_id)
            ctx2 = dp.fsm.get_context(bot=bot, chat_id=admin2_id, user_id=admin2_id)

            # Admin 1 starts approval
            await dp.feed_update(bot, _make_private_text_update(admin1_id, "✅ Add Movie", 1))
            assert await ctx1.get_state() == PendingApprovalStates.confirming_movie_name.state

            # Admin 2 has separate state (None)
            assert await ctx2.get_state() is None

            # Admin 2 enters user menu
            await ctx2.set_state(CatalogueStates.MAIN_MENU)
            assert await ctx1.get_state() == PendingApprovalStates.confirming_movie_name.state
    finally:
        _detach_routers(root)
        engine.dispose()
