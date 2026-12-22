"""Stage 3 tests — Admin Approval & Movie Publishing Workflow (Reply Keyboard Only)."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram import Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Chat, Message, ReplyKeyboardMarkup, Update, User

from app.core.constants import (
    AdminRole,
    MatchingStatus,
    PendingApprovalStatus,
    PendingProcessingStatus,
    PendingUploadStatus,
)
from app.database.models import Admin, AuditLog, Category, MediaItem, Movie, PendingUpload
from app.handlers import setup_routers
from app.handlers.channel_upload import UploadNotificationBatcher
from app.services import pending_approval_service, pending_upload_service


# ==============================================================================
# In-Memory Async Session for Stage 3 Tests (no aiosqlite dependency needed)
# ==============================================================================


class _ScalarResult:
    def __init__(self, rows: list[object]) -> None:
        self._rows = rows

    def all(self) -> list[object]:
        return list(self._rows)


class _ExecuteResult:
    def __init__(self, rows: list[object]) -> None:
        self._rows = rows

    def scalars(self) -> _ScalarResult:
        return _ScalarResult(self._rows)

    def scalar_one_or_none(self):
        return self._rows[0] if self._rows else None

    def all(self) -> list[object]:
        return list(self._rows)


class Stage3InMemorySession:
    """Stateful async SQLAlchemy session mock supporting Admin, Category, Movie, MediaItem, PendingUpload, AuditLog."""

    def __init__(self) -> None:
        self.admins: list[Admin] = []
        self.categories: list[Category] = []
        self.movies: list[Movie] = []
        self.media_items: list[MediaItem] = []
        self.pending_uploads: list[PendingUpload] = []
        self.audit_logs: list[AuditLog] = []
        self._next_id = 1
        self.fail_on_commit = False
        self.rolled_back = False

    def _alloc(self) -> int:
        val = self._next_id
        self._next_id += 1
        return val

    def add(self, obj: object) -> None:
        if isinstance(obj, Admin) and obj not in self.admins:
            if not getattr(obj, "id", None):
                obj.id = self._alloc()
            self.admins.append(obj)
        elif isinstance(obj, Category) and obj not in self.categories:
            if not getattr(obj, "id", None):
                obj.id = self._alloc()
            self.categories.append(obj)
        elif isinstance(obj, Movie) and obj not in self.movies:
            if not getattr(obj, "id", None):
                obj.id = self._alloc()
            self.movies.append(obj)
        elif isinstance(obj, MediaItem) and obj not in self.media_items:
            if not getattr(obj, "id", None):
                obj.id = self._alloc()
            self.media_items.append(obj)
        elif isinstance(obj, PendingUpload) and obj not in self.pending_uploads:
            if not getattr(obj, "id", None):
                obj.id = self._alloc()
            if not getattr(obj, "approval_status", None):
                obj.approval_status = PendingApprovalStatus.PENDING_APPROVAL.value
            if not getattr(obj, "processing_status", None):
                obj.processing_status = PendingProcessingStatus.PENDING.value
            if not getattr(obj, "detected_at", None):
                obj.detected_at = datetime.now(timezone.utc)
            self.pending_uploads.append(obj)
        elif isinstance(obj, AuditLog) and obj not in self.audit_logs:
            if not getattr(obj, "id", None):
                obj.id = self._alloc()
            self.audit_logs.append(obj)

    async def get(self, model: type, ident: int):
        if model is Movie:
            return next((m for m in self.movies if m.id == ident), None)
        if model is Category:
            return next((c for c in self.categories if c.id == ident), None)
        if model is Admin:
            return next((a for a in self.admins if a.id == ident), None)
        if model is PendingUpload:
            return next((p for p in self.pending_uploads if p.id == ident), None)
        return None

    async def flush(self) -> None:
        return None

    async def commit(self) -> None:
        if self.fail_on_commit:
            raise RuntimeError("Simulated DB commit failure")
        return None

    async def rollback(self) -> None:
        self.rolled_back = True
        return None

    def begin_nested(self):
        class _Savepoint:
            async def __aenter__(self_sp):
                return self_sp

            async def __aexit__(self_sp, exc_type, exc, tb):
                return False

        return _Savepoint()

    async def execute(self, stmt) -> _ExecuteResult:
        sql = str(stmt)
        params = stmt.compile().params

        if "FROM admins" in sql:
            rows = list(self.admins)
            if "telegram_id" in sql:
                tg_ids = [v for k, v in params.items() if "telegram_id" in k]
                if tg_ids:
                    rows = [a for a in rows if a.telegram_id == tg_ids[0]]
            if "is_active" in sql:
                rows = [a for a in rows if a.is_active]
            return _ExecuteResult(rows)

        if "FROM categories" in sql:
            rows = [c for c in self.categories if c.is_active]
            return _ExecuteResult(rows)

        if "FROM media_items" in sql:
            rows = list(self.media_items)
            mids = [v for k, v in params.items() if "movie_id" in k]
            if mids:
                rows = [m for m in rows if m.movie_id == mids[0]]
            if "is_active" in sql:
                rows = [m for m in rows if m.is_active]
            return _ExecuteResult(rows)

        if "FROM movies" in sql:
            rows = [m for m in self.movies if m.is_active]
            if "deleted_at IS NULL" in sql:
                rows = [m for m in rows if getattr(m, "deleted_at", None) is None]
            return _ExecuteResult(rows)

        if "FROM pending_uploads" in sql:
            rows = list(self.pending_uploads)
            for k, v in params.items():
                if "group_key" in k and v is not None:
                    rows = [p for p in rows if p.group_key == v]
                elif "media_group_id" in k and v is not None:
                    rows = [p for p in rows if p.media_group_id == v]
                elif k.startswith("id_") or k == "id":
                    rows = [p for p in rows if p.id == v]
                elif "channel_id" in k:
                    rows = [p for p in rows if p.channel_id == v]
                elif "message_id" in k:
                    rows = [p for p in rows if p.message_id == v]
                elif "approval_status" in k:
                    rows = [p for p in rows if p.approval_status == v]
            if "detected_at DESC" in sql:
                rows.sort(key=lambda p: (p.detected_at, p.id), reverse=True)
            else:
                rows.sort(key=lambda p: (p.message_id, p.id))
            return _ExecuteResult(rows)

        return _ExecuteResult([])


class _SessionCtx:
    def __init__(self, session: Stage3InMemorySession) -> None:
        self.session = session

    async def __aenter__(self) -> Stage3InMemorySession:
        return self.session

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        return False


@pytest.fixture(autouse=True)
async def _seed_stage3_mongo_admin(mongomock_db):
    """Ensure the Stage 3 test OWNER admin and categories exist in mongomock_db."""
    now = datetime.now(timezone.utc)
    await mongomock_db.admins.update_one(
        {"telegram_id": 999001},
        {
            "$setOnInsert": {
                "id": 1,
                "telegram_id": 999001,
                "role": AdminRole.OWNER.value,
                "is_active": True,
                "created_at": now,
                "updated_at": now,
            }
        },
        upsert=True,
    )
    for cat_id, name, slug, order in (
        (2, "Malayalam Movies", "malayalam-movies", 1),
        (3, "Malayalam Dubbed Movies", "malayalam-dubbed", 2),
    ):
        await mongomock_db.categories.update_one(
            {"id": cat_id},
            {
                "$setOnInsert": {
                    "id": cat_id,
                    "name": name,
                    "slug": slug,
                    "is_active": True,
                    "display_order": order,
                    "created_at": now,
                    "updated_at": now,
                }
            },
            upsert=True,
        )


def _seed_session() -> tuple[Stage3InMemorySession, Admin, Category]:
    s = Stage3InMemorySession()
    admin = Admin(telegram_id=999001, role=AdminRole.OWNER.value, is_active=True)
    s.add(admin)
    cat1 = Category(name="Malayalam Movies", slug="malayalam-movies", is_active=True, display_order=1)
    cat2 = Category(name="Malayalam Dubbed Movies", slug="malayalam-dubbed", is_active=True, display_order=2)
    s.add(cat1)
    s.add(cat2)
    return s, admin, cat1


def _make_pending(
    s: Stage3InMemorySession,
    *,
    msg_id: int,
    file_name: str,
    group_key: str | None,
    detected_title: str | None,
    detected_year: int | None,
    matching_status: str,
    matched_movie_id: int | None = None,
    candidate_matches: str | None = None,
    quality: str | None = "1080p",
    language: str | None = "Malayalam",
) -> PendingUpload:
    up = PendingUpload(
        channel_id=-100123456,
        message_id=msg_id,
        telegram_file_id=f"file_id_{msg_id}",
        telegram_file_unique_id=f"uniq_{msg_id}",
        media_type="video",
        file_name=file_name,
        file_size=1024 * 1024 * msg_id,
        group_key=group_key,
        detected_title=detected_title,
        detected_year=detected_year,
        detected_quality=quality,
        detected_language=language,
        matching_status=matching_status,
        matched_movie_id=matched_movie_id,
        candidate_matches=candidate_matches,
        status=PendingUploadStatus.DETECTED.value,
        approval_status=PendingApprovalStatus.PENDING_APPROVAL.value,
        processing_status=PendingProcessingStatus.PENDING.value,
    )
    s.add(up)
    return up


def _detach_routers(root) -> None:
    for sub in list(root.sub_routers):
        sub._parent_router = None
    root._parent_router = None


def _make_private_text_update(user_id: int, text: str, update_id: int = 1) -> Update:
    msg = Message(
        message_id=update_id,
        date=datetime.now(timezone.utc),
        chat=Chat(id=user_id, type="private"),
        from_user=User(id=user_id, is_bot=False, first_name="Admin"),
        text=text,
    )
    return Update(update_id=update_id, message=msg)


# ==============================================================================
# 1. Service-Level Tests (Workflow A, B, C, D, Duplicate & Idempotency)
# ==============================================================================


@pytest.mark.asyncio
async def test_existing_movie_approval_association_and_idempotency():
    s, admin, cat = _seed_session()
    existing = Movie(title="Aavesham", release_year=2024, category_id=cat.id, is_active=True)
    s.add(existing)

    _make_pending(
        s,
        msg_id=101,
        file_name="Aavesham.2024.720p.mkv",
        group_key="aavesham 2024",
        detected_title="Aavesham",
        detected_year=2024,
        matching_status=MatchingStatus.MATCHED.value,
        matched_movie_id=existing.id,
    )
    _make_pending(
        s,
        msg_id=102,
        file_name="Aavesham.2024.1080p.mkv",
        group_key="aavesham 2024",
        detected_title="Aavesham",
        detected_year=2024,
        matching_status=MatchingStatus.MATCHED.value,
        matched_movie_id=existing.id,
    )

    res = await pending_approval_service.approve_existing_movie_uploads(
        s, admin.telegram_id, "aavesham 2024", existing.id
    )
    assert res.success is True
    assert res.processed_count == 2
    assert res.attached_count == 2
    assert len(s.movies) == 1  # No duplicate movie created
    assert len(s.media_items) == 2
    assert all(u.approval_status == PendingApprovalStatus.APPROVED.value for u in s.pending_uploads)
    assert all(u.processing_status == PendingProcessingStatus.PROCESSED.value for u in s.pending_uploads)
    assert all(u.approved_by_admin_id == admin.id for u in s.pending_uploads)
    assert all(u.approved_at is not None for u in s.pending_uploads)
    assert all(u.movie_id == existing.id for u in s.pending_uploads)

    # Telegram retry / duplicate approval call must be idempotent
    res_retry = await pending_approval_service.approve_existing_movie_uploads(
        s, admin.telegram_id, "aavesham 2024", existing.id
    )
    assert res_retry.success is True
    assert res_retry.already_processed is True
    assert len(s.media_items) == 2


@pytest.mark.asyncio
async def test_duplicate_upload_association_prevention():
    s, admin, cat = _seed_session()
    existing = Movie(title="Premalu", release_year=2024, category_id=cat.id, is_active=True)
    s.add(existing)
    s.add(
        MediaItem(
            movie_id=existing.id,
            media_type="video",
            telegram_file_id="file_id_201",
            telegram_file_unique_id="uniq_201",
            storage_channel_id=-100123456,
            storage_message_id=201,
            file_name="Premalu.2024.mkv",
            sort_order=0,
            is_active=True,
        )
    )
    _make_pending(
        s,
        msg_id=201,
        file_name="Premalu.2024.mkv",
        group_key="premalu 2024",
        detected_title="Premalu",
        detected_year=2024,
        matching_status=MatchingStatus.MATCHED.value,
        matched_movie_id=existing.id,
    )

    res = await pending_approval_service.approve_existing_movie_uploads(
        s, admin.telegram_id, "premalu 2024", existing.id
    )
    assert res.success is True
    assert res.attached_count == 0
    assert len(s.media_items) == 1  # Same file never attached twice


@pytest.mark.asyncio
async def test_new_movie_publish_duplicate_protection_and_transaction_rollback():
    s, admin, cat = _seed_session()
    _make_pending(
        s,
        msg_id=301,
        file_name="Manjummel.Boys.2024.1080p.mkv",
        group_key="manjummel boys 2024",
        detected_title="Manjummel Boys",
        detected_year=2024,
        matching_status=MatchingStatus.NEW_MOVIE.value,
    )

    # Simulated DB failure rolls back cleanly
    s.fail_on_commit = True
    fail_res = await pending_approval_service.publish_new_movie_from_uploads(
        s,
        admin.telegram_id,
        "manjummel boys 2024",
        title="Manjummel Boys",
        release_year=2024,
        category_id=cat.id,
    )
    assert fail_res.success is False
    assert s.rolled_back is True

    # Succeed on normal commit
    s.fail_on_commit = False
    ok_res = await pending_approval_service.publish_new_movie_from_uploads(
        s,
        admin.telegram_id,
        "manjummel boys 2024",
        title="Manjummel Boys",
        release_year=2024,
        category_id=cat.id,
    )
    assert ok_res.success is True
    assert ok_res.movie is not None
    assert ok_res.movie.title == "Manjummel Boys"
    assert len(s.media_items) == 1

    # Duplicate publish / retry on same group is idempotent
    retry_res = await pending_approval_service.publish_new_movie_from_uploads(
        s,
        admin.telegram_id,
        "manjummel boys 2024",
        title="Manjummel Boys",
        release_year=2024,
        category_id=cat.id,
    )
    assert retry_res.success is True
    assert retry_res.already_processed is True

    # Another upload group with same movie triggers duplicate protection before creating duplicate Movie
    _make_pending(
        s,
        msg_id=302,
        file_name="Manjummel.Boys.2024.720p.mkv",
        group_key="manjummel boys 2024 dup",
        detected_title="Manjummel Boys",
        detected_year=2024,
        matching_status=MatchingStatus.NEW_MOVIE.value,
    )
    dup_res = await pending_approval_service.publish_new_movie_from_uploads(
        s,
        admin.telegram_id,
        "manjummel boys 2024 dup",
        title="Manjummel Boys",
        release_year=2024,
        category_id=cat.id,
        force_duplicate_check=True,
    )
    assert dup_res.success is False
    assert dup_res.duplicate_movie is not None
    assert dup_res.duplicate_movie.id == ok_res.movie.id


@pytest.mark.asyncio
async def test_unauthorized_user_cannot_approve_publish_or_reject():
    s, _admin, cat = _seed_session()
    _make_pending(
        s,
        msg_id=401,
        file_name="Kishkindha.Kaandam.2024.mkv",
        group_key="kishkindha kaandam 2024",
        detected_title="Kishkindha Kaandam",
        detected_year=2024,
        matching_status=MatchingStatus.NEW_MOVIE.value,
    )
    r1 = await pending_approval_service.publish_new_movie_from_uploads(
        s, 111222333, "kishkindha kaandam 2024", title="Kishkindha Kaandam", release_year=2024, category_id=cat.id
    )
    r2 = await pending_approval_service.reject_pending_uploads(s, 111222333, "kishkindha kaandam 2024")
    assert r1.success is False
    assert r2.success is False
    assert s.pending_uploads[0].approval_status == PendingApprovalStatus.PENDING_APPROVAL.value


# ==============================================================================
# 2. Handler & ReplyKeyboardMarkup End-to-End FSM Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_notification_batcher_sends_reply_keyboard_for_workflows():
    bot = MagicMock()
    bot.send_message = AsyncMock()
    batcher = UploadNotificationBatcher(window_seconds=60.0)

    await batcher.enqueue(
        bot=bot,
        owner_id=999001,
        channel_id=-100123456,
        message_id=10,
        file_name="Pushpa.2.2024.1080p.mkv",
        media_type="video",
        file_size=5000,
        group_key="pushpa 2 2024",
        media_group_id=None,
        status=MatchingStatus.NEW_MOVIE.value,
        detected_title="Pushpa 2",
        detected_year=2024,
        quality="1080p",
        language="Malayalam",
    )
    await batcher.flush_batch("group:pushpa 2 2024")

    assert bot.send_message.await_count == 1
    kwargs = bot.send_message.await_args.kwargs
    assert "NEW MOVIE DETECTED" in kwargs["text"]
    assert isinstance(kwargs["reply_markup"], ReplyKeyboardMarkup)


@pytest.mark.asyncio
async def test_handler_new_movie_full_fsm_with_corrected_title_year_and_invalid_year():
    s, admin, cat = _seed_session()
    up_m1 = _make_pending(
        s,
        msg_id=501,
        file_name="Marco.Part1.2023.mkv",
        group_key="marco 2023",
        detected_title="Marco",
        detected_year=2023,
        matching_status=MatchingStatus.NEW_MOVIE.value,
    )
    up_m2 = _make_pending(
        s,
        msg_id=502,
        file_name="Marco.Part2.2023.mkv",
        group_key="marco 2023",
        detected_title="Marco",
        detected_year=2023,
        matching_status=MatchingStatus.NEW_MOVIE.value,
    )
    up_other = _make_pending(
        s,
        msg_id=503,
        file_name="Second.Batch.mkv",
        group_key="second batch",
        detected_title="Second Batch",
        detected_year=2024,
        matching_status=MatchingStatus.NEW_MOVIE.value,
    )
    up_m1.detected_at = datetime(2026, 11, 28, 12, 1, tzinfo=timezone.utc)
    up_m2.detected_at = datetime(2026, 11, 28, 12, 1, tzinfo=timezone.utc)
    up_other.detected_at = datetime(2026, 11, 28, 11, 0, tzinfo=timezone.utc)

    dp = Dispatcher(storage=MemoryStorage())
    root = setup_routers()
    dp.include_router(root)
    sent_messages: list[tuple[str, object]] = []

    async def fake_bot_call(method, *args, **kwargs):
        if hasattr(method, "text"):
            sent_messages.append((method.text, getattr(method, "reply_markup", None)))
        return SimpleNamespace(message_id=len(sent_messages))

    bot = AsyncMock(side_effect=fake_bot_call)
    bot.send_message = AsyncMock(side_effect=lambda chat_id, text, **kw: fake_bot_call(SimpleNamespace(text=text, reply_markup=kw.get("reply_markup"))))
    bot.session = MagicMock()
    bot.session.close = AsyncMock()

    try:
        with patch("app.handlers.admin_pending_approval.get_session", side_effect=lambda: _SessionCtx(s)), \
             patch("app.handlers.admin.get_session", side_effect=lambda: _SessionCtx(s)):
            uid = admin.telegram_id
            # Start Add Movie -> prompts explicit group selection -> select Marco
            await dp.feed_update(bot, _make_private_text_update(uid, "✅ Add Movie", 1))
            assert "Select which upload group" in sent_messages[-1][0]
            await dp.feed_update(bot, _make_private_text_update(uid, "📁 1. Marco (2023) [2 files]", 2))
            # Step 1: Enter Correct Name
            await dp.feed_update(bot, _make_private_text_update(uid, "✏️ Enter Correct Name", 3))
            await dp.feed_update(bot, _make_private_text_update(uid, "Marco Uncut", 4))
            # Step 2: Invalid year then valid corrected year
            await dp.feed_update(bot, _make_private_text_update(uid, "✏️ Enter Correct Year", 5))
            await dp.feed_update(bot, _make_private_text_update(uid, "1850", 6))
            assert "Invalid release year" in sent_messages[-1][0]
            await dp.feed_update(bot, _make_private_text_update(uid, "2024", 7))
            # Step 3: Select existing category
            await dp.feed_update(bot, _make_private_text_update(uid, cat.name, 8))
            assert "MOVIE REVIEW" in sent_messages[-1][0]
            assert "Marco Uncut" in sent_messages[-1][0]
            assert "Total files:</b> 2" in sent_messages[-1][0]
            # Step 4: Publish
            await dp.feed_update(bot, _make_private_text_update(uid, "🚀 Publish Movie", 9))
            assert "MOVIE SUCCESSFULLY ADDED" in sent_messages[-1][0]
    finally:
        _detach_routers(root)

    assert len(s.movies) == 1
    assert s.movies[0].title == "Marco Uncut"
    assert s.movies[0].release_year == 2024
    assert len(s.media_items) == 2
    assert all(isinstance(rk, ReplyKeyboardMarkup) for _, rk in sent_messages if rk is not None)


@pytest.mark.asyncio
async def test_handler_cancel_rejection_and_review_required_workflows():
    s, admin, cat = _seed_session()
    m1 = Movie(title="Drishyam", release_year=2013, category_id=cat.id, is_active=True)
    m2 = Movie(title="Drishyam", release_year=2021, category_id=cat.id, is_active=True)
    s.add(m1)
    s.add(m2)

    cands_json = (
        f'[{{"id": {m1.id}, "title": "Drishyam", "release_year": 2013}}, '
        f'{{"id": {m2.id}, "title": "Drishyam", "release_year": 2021}}]'
    )
    up_d = _make_pending(
        s,
        msg_id=601,
        file_name="Drishyam.1080p.mkv",
        group_key="drishyam",
        detected_title="Drishyam",
        detected_year=None,
        matching_status=MatchingStatus.REVIEW_REQUIRED.value,
        candidate_matches=cands_json,
    )
    up_second = _make_pending(
        s,
        msg_id=600,
        file_name="Dummy.Group.mkv",
        group_key="dummy group",
        detected_title="Dummy Group",
        detected_year=None,
        matching_status=MatchingStatus.REVIEW_REQUIRED.value,
    )
    up_d.detected_at = datetime(2026, 11, 28, 12, 1, tzinfo=timezone.utc)
    up_second.detected_at = datetime(2026, 11, 28, 11, 0, tzinfo=timezone.utc)

    dp = Dispatcher(storage=MemoryStorage())
    root = setup_routers()
    dp.include_router(root)
    sent_messages: list[tuple[str, object]] = []

    async def fake_bot_call(method, *args, **kwargs):
        if hasattr(method, "text"):
            sent_messages.append((method.text, getattr(method, "reply_markup", None)))
        return SimpleNamespace(message_id=len(sent_messages))

    bot = AsyncMock(side_effect=fake_bot_call)
    bot.send_message = AsyncMock(side_effect=lambda chat_id, text, **kw: fake_bot_call(SimpleNamespace(text=text, reply_markup=kw.get("reply_markup"))))
    bot.session = MagicMock()
    bot.session.close = AsyncMock()

    try:
        with patch("app.handlers.admin_pending_approval.get_session", side_effect=lambda: _SessionCtx(s)), \
             patch("app.handlers.admin.get_session", side_effect=lambda: _SessionCtx(s)):
            uid = admin.telegram_id
            # Cancel mid-flow (from group selection -> Cancel)
            await dp.feed_update(bot, _make_private_text_update(uid, "➕ Add as New Movie", 10))
            assert "Select which upload group" in sent_messages[-1][0]
            await dp.feed_update(bot, _make_private_text_update(uid, "⬅️ Cancel", 11))
            assert "cancelled" in sent_messages[-1][0].lower()

            # Select existing candidate (with explicit group selection first)
            await dp.feed_update(bot, _make_private_text_update(uid, "🔍 Select Existing Movie", 12))
            await dp.feed_update(bot, _make_private_text_update(uid, "📁 1. Drishyam [1 file]", 13))
            await dp.feed_update(bot, _make_private_text_update(uid, "🎬 1. Drishyam (2013)", 14))
            await dp.feed_update(bot, _make_private_text_update(uid, "✅ Confirm Association", 15))
            assert s.pending_uploads[0].movie_id == m1.id
            assert len(s.movies) == 2

            # Missing metadata upload -> Reject workflow (with explicit group selection first)
            _make_pending(
                s,
                msg_id=602,
                file_name="___---.mkv",
                group_key=None,
                detected_title=None,
                detected_year=None,
                matching_status=MatchingStatus.REVIEW_REQUIRED.value,
            )
            await dp.feed_update(bot, _make_private_text_update(uid, "❌ Reject Upload", 16))
            await dp.feed_update(bot, _make_private_text_update(uid, "📁 1. ___---.mkv [1 file]", 17))
            await dp.feed_update(bot, _make_private_text_update(uid, "❌ Confirm Rejection", 18))
            rejected_up = [u for u in s.pending_uploads if u.file_name == "___---.mkv"][0]
            assert rejected_up.approval_status == PendingApprovalStatus.REJECTED.value
            assert rejected_up.rejected_by_admin_id == admin.id
            assert rejected_up.rejected_at is not None
            assert len(s.pending_uploads) == 3  # Records preserved!
    finally:
        _detach_routers(root)


# ==============================================================================
# 3. BUG 1 & BUG 2 Regression Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_bug1_notification_actions_require_explicit_group_selection_and_leave_other_untouched():
    """Simulate Group A uploaded first, Group B uploaded later; actions on A never touch B."""
    s, admin, cat = _seed_session()
    existing_a = Movie(title="Movie A", release_year=2024, category_id=cat.id, is_active=True)
    existing_b = Movie(title="Movie B", release_year=2025, category_id=cat.id, is_active=True)
    s.add(existing_a)
    s.add(existing_b)

    up_a = _make_pending(
        s,
        msg_id=701,
        file_name="Movie.A.2024.mkv",
        group_key="movie a 2024",
        detected_title="Movie A",
        detected_year=2024,
        matching_status=MatchingStatus.MATCHED.value,
        matched_movie_id=existing_a.id,
    )
    up_b = _make_pending(
        s,
        msg_id=702,
        file_name="Movie.B.2025.mkv",
        group_key="movie b 2025",
        detected_title="Movie B",
        detected_year=2025,
        matching_status=MatchingStatus.MATCHED.value,
        matched_movie_id=existing_b.id,
    )
    # Make Group B newer than Group A
    up_a.detected_at = datetime(2026, 11, 28, 10, 0, tzinfo=timezone.utc)
    up_b.detected_at = datetime(2026, 11, 28, 10, 5, tzinfo=timezone.utc)

    dp = Dispatcher(storage=MemoryStorage())
    root = setup_routers()
    dp.include_router(root)
    sent_messages: list[tuple[str, object]] = []

    async def fake_bot_call(method, *args, **kwargs):
        if hasattr(method, "text"):
            sent_messages.append((method.text, getattr(method, "reply_markup", None)))
        return SimpleNamespace(message_id=len(sent_messages))

    bot = AsyncMock(side_effect=fake_bot_call)
    bot.session = MagicMock()
    bot.session.close = AsyncMock()

    try:
        with patch("app.handlers.admin_pending_approval.get_session", side_effect=lambda: _SessionCtx(s)), \
             patch("app.handlers.admin.get_session", side_effect=lambda: _SessionCtx(s)):
            uid = admin.telegram_id

            # Unauthorized user cannot trigger group selection or approval
            await dp.feed_update(bot, _make_private_text_update(123456789, "✅ Confirm Existing Movie", 1))
            assert up_a.approval_status == PendingApprovalStatus.PENDING_APPROVAL.value
            assert up_b.approval_status == PendingApprovalStatus.PENDING_APPROVAL.value

            # Admin taps Confirm Existing Movie from notification -> must ask which group
            await dp.feed_update(bot, _make_private_text_update(uid, "✅ Confirm Existing Movie", 2))
            assert "Select which upload group" in sent_messages[-1][0]
            assert up_a.approval_status == PendingApprovalStatus.PENDING_APPROVAL.value
            assert up_b.approval_status == PendingApprovalStatus.PENDING_APPROVAL.value

            # Wrong group label -> stays in selecting_group, modifies nothing
            await dp.feed_update(bot, _make_private_text_update(uid, "📁 Not A Real Group", 3))
            assert "Invalid selection" in sent_messages[-1][0]

            # Select Group A (2nd in newest-first list) -> approves ONLY A, leaves B untouched!
            await dp.feed_update(bot, _make_private_text_update(uid, "📁 2. Movie A (2024) [1 file]", 4))
            assert "Existing Movie Confirmed" in sent_messages[-1][0]
            assert up_a.approval_status == PendingApprovalStatus.APPROVED.value
            assert up_a.movie_id == existing_a.id
            assert up_b.approval_status == PendingApprovalStatus.PENDING_APPROVAL.value
            assert up_b.movie_id is None
    finally:
        _detach_routers(root)


@pytest.mark.asyncio
async def test_bug1_selected_group_already_processed_before_confirmation_and_reject_isolation():
    s, admin, cat = _seed_session()
    up_a = _make_pending(
        s,
        msg_id=801,
        file_name="Alpha.2024.mkv",
        group_key="alpha 2024",
        detected_title="Alpha",
        detected_year=2024,
        matching_status=MatchingStatus.NEW_MOVIE.value,
    )
    up_b = _make_pending(
        s,
        msg_id=802,
        file_name="Beta.2025.mkv",
        group_key="beta 2025",
        detected_title="Beta",
        detected_year=2025,
        matching_status=MatchingStatus.NEW_MOVIE.value,
    )
    up_a.detected_at = datetime(2026, 11, 28, 10, 0, tzinfo=timezone.utc)
    up_b.detected_at = datetime(2026, 11, 28, 10, 5, tzinfo=timezone.utc)

    dp = Dispatcher(storage=MemoryStorage())
    root = setup_routers()
    dp.include_router(root)
    sent_messages: list[tuple[str, object]] = []

    async def fake_bot_call(method, *args, **kwargs):
        if hasattr(method, "text"):
            sent_messages.append((method.text, getattr(method, "reply_markup", None)))
        return SimpleNamespace(message_id=len(sent_messages))

    bot = AsyncMock(side_effect=fake_bot_call)
    bot.session = MagicMock()
    bot.session.close = AsyncMock()

    try:
        with patch("app.handlers.admin_pending_approval.get_session", side_effect=lambda: _SessionCtx(s)), \
             patch("app.handlers.admin.get_session", side_effect=lambda: _SessionCtx(s)):
            uid = admin.telegram_id

            # Start Reject Upload -> select Alpha -> Alpha becomes processed externally before tap
            await dp.feed_update(bot, _make_private_text_update(uid, "❌ Reject Upload", 1))
            # Simulate Alpha being processed before admin taps its button
            up_a.approval_status = PendingApprovalStatus.APPROVED.value
            await dp.feed_update(bot, _make_private_text_update(uid, "📁 2. Alpha (2024) [1 file]", 2))
            assert "no longer pending" in sent_messages[-1][0].lower()
            # Beta must remain untouched
            assert up_b.approval_status == PendingApprovalStatus.PENDING_APPROVAL.value

            # Now reject Beta explicitly
            await dp.feed_update(bot, _make_private_text_update(uid, "❌ Reject Upload", 3))
            await dp.feed_update(bot, _make_private_text_update(uid, "📁 1. Beta (2025) [1 file]", 4))
            await dp.feed_update(bot, _make_private_text_update(uid, "❌ Confirm Rejection", 5))
            assert up_b.approval_status == PendingApprovalStatus.REJECTED.value
    finally:
        _detach_routers(root)


@pytest.mark.asyncio
async def test_bug2_find_duplicate_movie_ambiguity_and_year_cases():
    s, _admin, cat = _seed_session()
    unique_mv = Movie(title="Manichitrathazhu", release_year=1993, category_id=cat.id, is_active=True)
    d1 = Movie(title="Drishyam", release_year=2013, category_id=cat.id, is_active=True)
    d2 = Movie(title="Drishyam", release_year=2021, category_id=cat.id, is_active=True)
    s.add(unique_mv)
    s.add(d1)
    s.add(d2)

    # 1. Unique title match without year
    r_unique = await pending_approval_service.find_duplicate_movie(s, "Manichitrathazhu", None)
    assert r_unique.status == "SINGLE"
    assert r_unique.movie is not None and r_unique.movie.id == unique_mv.id

    # 2. Multiple title matches without year -> AMBIGUOUS, never picks first!
    r_ambig = await pending_approval_service.find_duplicate_movie(s, "Drishyam", None)
    assert r_ambig.status == "AMBIGUOUS"
    assert r_ambig.movie is None
    assert len(r_ambig.candidates) == 2

    # 3. Exact title + year match
    r_exact = await pending_approval_service.find_duplicate_movie(s, "Drishyam", 2021)
    assert r_exact.status == "SINGLE"
    assert r_exact.movie is not None and r_exact.movie.id == d2.id

    # 4. Same title, different year -> NONE
    r_diff = await pending_approval_service.find_duplicate_movie(s, "Drishyam", 2026)
    assert r_diff.status == "NONE"
    assert r_diff.movie is None


@pytest.mark.asyncio
async def test_bug2_handler_title_correction_duplicate_and_ambiguous_candidate_selection():
    s, admin, cat = _seed_session()
    d1 = Movie(title="Drishyam", release_year=2013, category_id=cat.id, is_active=True)
    d2 = Movie(title="Drishyam", release_year=2021, category_id=cat.id, is_active=True)
    s.add(d1)
    s.add(d2)

    up = _make_pending(
        s,
        msg_id=901,
        file_name="Unknown.Rip.mkv",
        group_key="unknown rip",
        detected_title="Unknown Rip",
        detected_year=None,
        matching_status=MatchingStatus.NEW_MOVIE.value,
    )
    up_second = _make_pending(
        s,
        msg_id=902,
        file_name="Second.Movie.mkv",
        group_key="second movie",
        detected_title="Second Movie",
        detected_year=None,
        matching_status=MatchingStatus.NEW_MOVIE.value,
    )
    up.detected_at = datetime(2026, 11, 28, 12, 1, tzinfo=timezone.utc)
    up_second.detected_at = datetime(2026, 11, 28, 11, 0, tzinfo=timezone.utc)

    dp = Dispatcher(storage=MemoryStorage())
    root = setup_routers()
    dp.include_router(root)
    sent_messages: list[tuple[str, object]] = []

    async def fake_bot_call(method, *args, **kwargs):
        if hasattr(method, "text"):
            sent_messages.append((method.text, getattr(method, "reply_markup", None)))
        return SimpleNamespace(message_id=len(sent_messages))

    bot = AsyncMock(side_effect=fake_bot_call)
    bot.session = MagicMock()
    bot.session.close = AsyncMock()

    try:
        with patch("app.handlers.admin_pending_approval.get_session", side_effect=lambda: _SessionCtx(s)), \
             patch("app.handlers.admin.get_session", side_effect=lambda: _SessionCtx(s)):
            uid = admin.telegram_id
            await dp.feed_update(bot, _make_private_text_update(uid, "✅ Add Movie", 1))
            await dp.feed_update(bot, _make_private_text_update(uid, "📁 1. Unknown Rip [1 file]", 2))
            # Correct title to "Drishyam" and skip year -> triggers AMBIGUOUS duplicate check
            await dp.feed_update(bot, _make_private_text_update(uid, "✏️ Enter Correct Name", 3))
            await dp.feed_update(bot, _make_private_text_update(uid, "Drishyam", 4))
            await dp.feed_update(bot, _make_private_text_update(uid, "⏭ Skip Year", 5))
            await dp.feed_update(bot, _make_private_text_update(uid, cat.name, 6))
            await dp.feed_update(bot, _make_private_text_update(uid, "🚀 Publish Movie", 7))

            assert "Multiple Matching Movies Found" in sent_messages[-1][0]
            assert isinstance(sent_messages[-1][1], ReplyKeyboardMarkup)
            assert len(s.movies) == 2  # No duplicate Movie created!
            assert up.approval_status == PendingApprovalStatus.PENDING_APPROVAL.value

            # Admin explicitly selects Drishyam (2021)
            await dp.feed_update(bot, _make_private_text_update(uid, "🎬 2. Drishyam (2021)", 8))
            await dp.feed_update(bot, _make_private_text_update(uid, "✅ Confirm Association", 9))
            assert up.approval_status == PendingApprovalStatus.APPROVED.value
            assert up.movie_id == d2.id
            assert len(s.movies) == 2
    finally:
        _detach_routers(root)
