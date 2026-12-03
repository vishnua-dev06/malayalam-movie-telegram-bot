"""Stage 1 Tests — Storage Channel Monitor & PendingUpload System."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram import Bot, Dispatcher
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Chat, Document, Message, Update, User as TelegramUser, Video
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.core.constants import AdminRole, PendingUploadStatus
from app.database.models.admin import Admin
from app.database.models.pending_upload import PendingUpload
from app.handlers import setup_routers
from app.handlers.channel_upload import UploadNotificationBatcher, notification_batcher
from app.services import pending_upload_service


class InMemoryPendingUploadSession:
    """Stateful in-memory async session backing PendingUpload persistence & uniqueness."""

    def __init__(self) -> None:
        self.rows: list[PendingUpload] = []
        self.movies: list = []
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
            return MagicMock(scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=self.movies))))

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

        rows = list(self.rows)
        params = stmt.compile().params
        if "pending_uploads.group_key =" in sql:
            gk = params.get("group_key_1")
            rows = [r for r in rows if r.group_key == gk]
        elif "pending_uploads.media_group_id =" in sql:
            mg = params.get("media_group_id_1")
            rows = [r for r in rows if r.media_group_id == mg]

        ordered = sorted(rows, key=lambda r: (r.detected_at, r.id or 0), reverse=True)
        return MagicMock(scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=ordered))))


@pytest.fixture
def fake_db_session() -> InMemoryPendingUploadSession:
    return InMemoryPendingUploadSession()


def _detach_routers(root_router) -> None:
    for sub in list(root_router.sub_routers):
        sub._parent_router = None
    root_router._parent_router = None


# ==============================================================================
# 1. CONFIGURATION & ROUTER REGISTRATION TESTS
# ==============================================================================


def test_movie_upload_channel_id_config_validation():
    """MOVIE_UPLOAD_CHANNEL_ID accepts 0 or valid channel IDs and rejects invalid positive IDs."""
    s_ok = Settings(
        BOT_TOKEN="123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZ1234567890",
        MOVIE_UPLOAD_CHANNEL_ID=-1003763910569,
    )
    assert s_ok.MOVIE_UPLOAD_CHANNEL_ID == -1003763910569

    s_disabled = Settings(
        BOT_TOKEN="123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZ1234567890",
        MOVIE_UPLOAD_CHANNEL_ID=0,
    )
    assert s_disabled.MOVIE_UPLOAD_CHANNEL_ID == 0

    with pytest.raises(Exception):
        Settings(
            BOT_TOKEN="123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZ1234567890",
            MOVIE_UPLOAD_CHANNEL_ID=123456789,
        )


def test_dispatcher_resolves_channel_post_update_type():
    """setup_routers() registers channel_upload so polling receives channel_post updates."""
    dp = Dispatcher(storage=MemoryStorage())
    root = setup_routers()
    try:
        dp.include_router(root)
        used = dp.resolve_used_update_types()
        assert "channel_post" in used
        assert "message" in used
    finally:
        _detach_routers(root)


# ==============================================================================
# 2. PRELIMINARY GROUPING & DB PERSISTENCE TESTS
# ==============================================================================


def test_preliminary_group_key_groups_similar_movie_files():
    """Files with shared movie title/year and different parts/qualities share a group_key."""
    k1 = pending_upload_service.compute_preliminary_group_key("Pushpa.2.2024.Part1.mkv", None)
    k2 = pending_upload_service.compute_preliminary_group_key("Pushpa.2.2024.Part2.mkv", None)
    k3 = pending_upload_service.compute_preliminary_group_key("Pushpa.2.2024.1080p.mkv", None)
    assert k1 == k2 == k3 == "pushpa 2 2024"


@pytest.mark.asyncio
async def test_record_channel_upload_persistence_and_duplicate_protection(
    fake_db_session: InMemoryPendingUploadSession,
):
    """Persists PendingUpload in DB and prevents duplicate (channel_id, message_id) rows."""
    rec1, created1 = await pending_upload_service.record_channel_upload(
        fake_db_session,  # type: ignore[arg-type]
        channel_id=-1003763910569,
        message_id=42,
        telegram_file_id="fid_42",
        telegram_file_unique_id="uniq_42",
        media_type="video",
        file_name="Pushpa.2.2024.Part1.mkv",
        caption="Pushpa 2 Part 1",
        mime_type="video/x-matroska",
        file_size=1_200_000_000,
        media_group_id="grp_1",
        uploaded_at=datetime.now(timezone.utc),
    )
    assert created1 is True
    assert rec1 is not None
    assert rec1.status == PendingUploadStatus.DETECTED.value
    assert rec1.group_key == "pushpa 2 2024"

    # Retry with same (channel_id, message_id) -> must NOT create duplicate
    rec2, created2 = await pending_upload_service.record_channel_upload(
        fake_db_session,  # type: ignore[arg-type]
        channel_id=-1003763910569,
        message_id=42,
        telegram_file_id="fid_42",
        media_type="video",
        file_name="Pushpa.2.2024.Part1.mkv",
    )
    assert created2 is False
    assert rec2 is not None
    assert rec2.id == rec1.id

    items = await pending_upload_service.get_recent_pending_uploads(fake_db_session)  # type: ignore[arg-type]
    assert len(items) == 1


# ==============================================================================
# 3. REAL DISPATCHER CHANNEL_POST HANDLER -> SERVICE -> DB TESTS
# ==============================================================================


@pytest.mark.asyncio
async def test_channel_post_detects_video_document_media_group_and_ignores_other_channels(
    fake_db_session: InMemoryPendingUploadSession,
):
    """End-to-end Dispatcher test: separate & album uploads batch by group_key, DB persists immediately."""
    notification_batcher.clear()
    orig_window = notification_batcher.window_seconds
    notification_batcher.window_seconds = 0.05

    storage = MemoryStorage()
    dp = Dispatcher(storage=storage)
    root = setup_routers()
    dp.include_router(root)

    bot = AsyncMock(spec=Bot)
    bot.id = 9211347702
    bot.send_message = AsyncMock()

    monitored_id = -1003763910569
    fake_settings = SimpleNamespace(
        MOVIE_UPLOAD_CHANNEL_ID=monitored_id,
        owner_telegram_id=7412083181,
    )

    @asynccontextmanager
    async def real_db_session():
        yield fake_db_session
        await fake_db_session.commit()

    now = datetime.now(timezone.utc)

    # 1. Separate video upload for Pushpa 2 2024
    upd_video = Update(
        update_id=1,
        channel_post=Message(
            message_id=101,
            date=now,
            chat=Chat(id=monitored_id, type="channel", title="Upload Channel"),
            video=Video(
                file_id="vid_fid_101",
                file_unique_id="vid_uniq_101",
                width=1920,
                height=1080,
                duration=7200,
                file_name="Pushpa.2.2024.Part1.mp4",
                mime_type="video/mp4",
                file_size=1_400_000_000,
            ),
            caption="Pushpa 2 Part 1",
        ),
    )

    # 2. Two more separate document uploads with SAME group_key ("pushpa 2 2024")
    upd_doc1 = Update(
        update_id=2,
        channel_post=Message(
            message_id=102,
            date=now,
            chat=Chat(id=monitored_id, type="channel", title="Upload Channel"),
            document=Document(
                file_id="doc_fid_102",
                file_unique_id="doc_uniq_102",
                file_name="Pushpa.2.2024.Part2.mkv",
                mime_type="video/x-matroska",
                file_size=1_500_000_000,
            ),
        ),
    )
    upd_doc2 = Update(
        update_id=3,
        channel_post=Message(
            message_id=103,
            date=now,
            chat=Chat(id=monitored_id, type="channel", title="Upload Channel"),
            document=Document(
                file_id="doc_fid_103",
                file_unique_id="doc_uniq_103",
                file_name="Pushpa.2.2024.1080p.mkv",
                mime_type="video/x-matroska",
                file_size=2_100_000_000,
            ),
        ),
    )

    # 3. Unrelated channel -> must be ignored
    upd_other = Update(
        update_id=4,
        channel_post=Message(
            message_id=200,
            date=now,
            chat=Chat(id=-100999888777, type="channel", title="Other Channel"),
            video=Video(
                file_id="other_fid",
                file_unique_id="other_uniq",
                width=1280,
                height=720,
                duration=100,
                file_name="Other.mp4",
            ),
        ),
    )

    # 4. Text-only post in monitored channel -> must be ignored
    upd_text = Update(
        update_id=5,
        channel_post=Message(
            message_id=104,
            date=now,
            chat=Chat(id=monitored_id, type="channel", title="Upload Channel"),
            text="Just a random text announcement",
        ),
    )

    # 5. Different movie upload -> separate group_key ("aavesham 2024")
    upd_diff = Update(
        update_id=6,
        channel_post=Message(
            message_id=105,
            date=now,
            chat=Chat(id=monitored_id, type="channel", title="Upload Channel"),
            document=Document(
                file_id="doc_fid_105",
                file_unique_id="doc_uniq_105",
                file_name="Aavesham.2024.1080p.mkv",
                file_size=950_000_000,
            ),
        ),
    )

    try:
        with patch("app.handlers.channel_upload.get_settings", return_value=fake_settings), \
             patch("app.handlers.channel_upload.get_session", real_db_session):
            await dp.feed_update(bot, upd_video)
            await dp.feed_update(bot, upd_doc1)
            await dp.feed_update(bot, upd_doc2)
            await dp.feed_update(bot, upd_other)
            await dp.feed_update(bot, upd_text)
            await dp.feed_update(bot, upd_diff)

            # DB records MUST be persisted immediately BEFORE notification timer fires
            rows_immediate = await pending_upload_service.get_recent_pending_uploads(
                fake_db_session, limit=10  # type: ignore[arg-type]
            )
            assert len(rows_immediate) == 4

            # Duplicate Telegram retry of message_id=101 must NOT create duplicate DB row or notification
            await dp.feed_update(bot, upd_video)
            assert len(fake_db_session.rows) == 4

            # Flush batched notifications
            await notification_batcher.flush_all()

            # Exactly 2 consolidated notifications: 1 for Pushpa 2 (3 files), 1 for Aavesham (1 file)
            assert bot.send_message.await_count == 2
            texts = [call.kwargs["text"] for call in bot.send_message.await_args_list]
            pushpa_notif = next(t for t in texts if "Pushpa 2 2024" in t)
            assert "Files detected:</b> 3" in pushpa_notif
            assert "Pushpa.2.2024.Part1.mp4" in pushpa_notif
            assert "Pushpa.2.2024.Part2.mkv" in pushpa_notif
            assert "Pushpa.2.2024.1080p.mkv" in pushpa_notif
            assert "101, 102, 103" in pushpa_notif

            # 6. Notification failure must NOT prevent DB persistence
            bot.send_message = AsyncMock(side_effect=RuntimeError("Telegram blocked"))
            upd_fail_notif = Update(
                update_id=7,
                channel_post=Message(
                    message_id=106,
                    date=now,
                    chat=Chat(id=monitored_id, type="channel", title="Upload Channel"),
                    document=Document(
                        file_id="doc_fid_106",
                        file_unique_id="doc_uniq_106",
                        file_name="Premalu.2024.720p.mkv",
                        file_size=800_000_000,
                    ),
                ),
            )
            await dp.feed_update(bot, upd_fail_notif)
            await notification_batcher.flush_all()

        rows = await pending_upload_service.get_recent_pending_uploads(
            fake_db_session, limit=10  # type: ignore[arg-type]
        )
        assert len(rows) == 5
        by_msg = {r.message_id: r for r in rows}
        assert by_msg[101].media_type == "video"
        assert by_msg[101].caption == "Pushpa 2 Part 1"
        assert by_msg[101].group_key == "pushpa 2 2024"
        assert by_msg[106].file_name == "Premalu.2024.720p.mkv"
        assert 200 not in by_msg
        assert 104 not in by_msg
    finally:
        notification_batcher.clear()
        notification_batcher.window_seconds = orig_window
        _detach_routers(root)
        await storage.close()


# ==============================================================================
# 4. ADMIN INSPECTION HANDLER TEST
# ==============================================================================


@pytest.mark.asyncio
async def test_admin_pending_uploads_inspection_handler(
    fake_db_session: InMemoryPendingUploadSession,
):
    """Authorized admin can inspect detected pending uploads via Reply Keyboard."""
    from app.handlers.admin import handle_pending_uploads_view

    await pending_upload_service.record_channel_upload(
        fake_db_session,  # type: ignore[arg-type]
        channel_id=-1003763910569,
        message_id=77,
        telegram_file_id="fid_77",
        media_type="document",
        file_name="Movie.Name.2025.1080p.mp4",
    )
    await fake_db_session.commit()

    owner = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    msg = AsyncMock(spec=Message)
    msg.text = "📥 Pending Uploads"
    msg.from_user = TelegramUser(id=7412083181, is_bot=False, first_name="Owner")
    msg.answer = AsyncMock()

    storage = MemoryStorage()
    fsm = FSMContext(storage=storage, key=StorageKey(bot_id=1, chat_id=1, user_id=7412083181))

    @asynccontextmanager
    async def real_db_session():
        yield fake_db_session

    with patch("app.handlers.admin.guard_admin", return_value=owner), \
         patch("app.handlers.admin.get_session", real_db_session):
        await handle_pending_uploads_view(msg, fsm)

    text = msg.answer.call_args[0][0]
    assert "Pending Uploads" in text
    assert "Movie.Name.2025.1080p.mp4" in text
    await storage.close()
