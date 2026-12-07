"""Regression tests for concurrent private-chat album/batch uploads in Admin Add Movie FSM."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram import Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Chat, Document, Message, Update, User, Video
from sqlalchemy import func, select

from app.core.constants import AdminRole
from app.database.models import Admin, Category, MediaItem, Movie
from app.handlers import setup_routers
from app.services import movie_admin_service
from app.states.movie import MovieAddStates
from tests.test_stage3_admin_approval import _detach_routers
from tests.test_stage4_concurrency import (
    RealSqliteAsyncSession,
    _create_sqlite_session_factory,
)


def _make_private_media_update(
    *,
    user_id: int,
    message_id: int,
    file_name: str,
    media_group_id: str | None,
    as_document: bool = False,
    caption: str | None = None,
) -> Update:
    now = datetime.now(timezone.utc)
    kwargs: dict = {
        "message_id": message_id,
        "date": now,
        "chat": Chat(id=user_id, type="private"),
        "from_user": User(id=user_id, is_bot=False, first_name=f"Admin{user_id}"),
        "media_group_id": media_group_id,
        "caption": caption,
    }
    if as_document:
        kwargs["document"] = Document(
            file_id=f"pm_doc_fid_{user_id}_{message_id}",
            file_unique_id=f"pm_doc_uniq_{user_id}_{message_id}",
            file_name=file_name,
            mime_type="video/x-matroska",
            file_size=1024 * 1024 * message_id,
        )
    else:
        kwargs["video"] = Video(
            file_id=f"pm_vid_fid_{user_id}_{message_id}",
            file_unique_id=f"pm_vid_uniq_{user_id}_{message_id}",
            width=1920,
            height=1080,
            duration=3600,
            file_name=file_name,
            mime_type="video/mp4",
            file_size=1024 * 1024 * message_id,
        )
    return Update(update_id=message_id, message=Message(**kwargs))


def _make_private_text_update(user_id: int, text: str, update_id: int) -> Update:
    return Update(
        update_id=update_id,
        message=Message(
            message_id=update_id,
            date=datetime.now(timezone.utc),
            chat=Chat(id=user_id, type="private"),
            from_user=User(id=user_id, is_bot=False, first_name=f"Admin{user_id}"),
            text=text,
        ),
    )


@pytest.mark.asyncio
async def test_concurrent_10_file_private_album_preserves_all_10_files_and_saves_to_db(tmp_path: Path):
    """10 concurrent video/document messages in MovieAddStates.waiting_for_files preserve all 10 files."""
    engine, factory = _create_sqlite_session_factory(tmp_path)
    dp = Dispatcher(storage=MemoryStorage())
    root = setup_routers()
    dp.include_router(root)

    sent_texts: list[str] = []
    copy_counter = 0

    async def fake_bot_call(method, *args, **kwargs):
        if hasattr(method, "text"):
            sent_texts.append(method.text)
        return SimpleNamespace(message_id=len(sent_texts))

    async def fake_copy_message(**kwargs):
        nonlocal copy_counter
        # Yield control during async I/O to maximize race-condition pressure!
        await asyncio.sleep(0.01)
        copy_counter += 1
        return SimpleNamespace(message_id=9000 + copy_counter)

    bot = AsyncMock(side_effect=fake_bot_call)
    bot.id = 9211347702
    bot.copy_message = AsyncMock(side_effect=fake_copy_message)
    bot.session = MagicMock()
    bot.session.close = AsyncMock()

    try:
        with factory() as s:
            admin = Admin(telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
            cat = Category(name="Malayalam Movies", slug="malayalam-movies", is_active=True, display_order=1)
            s.add_all([admin, cat])
            s.commit()
            cat_id = cat.id

        class _Ctx:
            def __init__(self) -> None:
                self._s = factory()

            async def __aenter__(self):
                return RealSqliteAsyncSession(self._s)

            async def __aexit__(self, *args):
                self._s.commit()
                self._s.close()
                return False

        uid = 7412083181
        ctx = dp.fsm.get_context(bot=bot, chat_id=uid, user_id=uid)
        await ctx.set_state(MovieAddStates.waiting_for_files)
        await ctx.update_data(
            title="Batch Test Movie",
            release_year=2025,
            category_id=cat_id,
            category_name="Malayalam Movies",
            media_files=[],
        )

        settings = SimpleNamespace(STORAGE_CHANNEL_ID=-1003763910569)

        updates = [
            _make_private_media_update(
                user_id=uid,
                message_id=100 + i,
                file_name=f"Batch.Movie.Part{i}.mkv",
                media_group_id="pm_album_10",
                as_document=(i % 2 == 0),
            )
            for i in range(1, 11)
        ]

        with (
            patch("app.handlers.admin_movie.get_session", side_effect=lambda: _Ctx()),
            patch("app.handlers.admin_movie.get_settings", return_value=settings),
        ):
            # Fire all 10 updates concurrently
            await asyncio.gather(*(dp.feed_update(bot, u) for u in updates))

            data_after = await ctx.get_data()
            media_files = data_after["media_files"]
            assert len(media_files) == 10
            assert len({m["telegram_file_id"] for m in media_files}) == 10
            assert len({m["telegram_file_unique_id"] for m in media_files}) == 10
            assert all(m["storage_channel_id"] == -1003763910569 for m in media_files)
            assert all(m["storage_message_id"] is not None for m in media_files)
            assert any("Files Uploaded: 10" in t or "Files Uploaded:</b> 10" in t for t in sent_texts)

            # Duplicate Telegram retry of message_id=101 must NOT add an 11th file
            await dp.feed_update(bot, updates[0])
            assert len((await ctx.get_data())["media_files"]) == 10

            # Tap DONE UPLOADING -> review screen includes all 10 files
            await dp.feed_update(bot, _make_private_text_update(uid, "✅ DONE UPLOADING", 200))
            review_msg = sent_texts[-1]
            assert "Files (10)" in review_msg
            for i in range(1, 11):
                assert f"Batch.Movie.Part{i}.mkv" in review_msg

        # Persist to real SQLite via movie_admin_service.create_movie
        with factory() as s:
            ok, msg, movie = await movie_admin_service.create_movie(
                RealSqliteAsyncSession(s),
                actor_telegram_id=uid,
                data=await ctx.get_data(),
            )
            assert ok is True, msg
            assert movie is not None
            mi_count = s.execute(
                select(func.count(MediaItem.id)).where(MediaItem.movie_id == movie.id)
            ).scalar_one()
            assert mi_count == 10
    finally:
        _detach_routers(root)
        engine.dispose()


@pytest.mark.asyncio
async def test_concurrent_2_file_album_and_multi_admin_isolation_and_copy_failure(tmp_path: Path):
    """2-file album, independent concurrent admins, and storage copy failure preservation."""
    engine, factory = _create_sqlite_session_factory(tmp_path)
    dp = Dispatcher(storage=MemoryStorage())
    root = setup_routers()
    dp.include_router(root)

    sent_by_chat: dict[int, list[str]] = {}

    async def fake_bot_call(method, *args, **kwargs):
        if hasattr(method, "text"):
            cid = getattr(method, "chat_id", 0)
            sent_by_chat.setdefault(cid, []).append(method.text)
        return SimpleNamespace(message_id=1)

    async def failing_copy_message(**kwargs):
        await asyncio.sleep(0.01)
        raise RuntimeError("Storage channel unavailable")

    bot = AsyncMock(side_effect=fake_bot_call)
    bot.id = 9211347702
    bot.copy_message = AsyncMock(side_effect=failing_copy_message)
    bot.session = MagicMock()
    bot.session.close = AsyncMock()

    try:
        with factory() as s:
            a1 = Admin(telegram_id=1111, role=AdminRole.OWNER.value, is_active=True)
            a2 = Admin(telegram_id=2222, role=AdminRole.ADMIN.value, is_active=True)
            s.add_all([a1, a2])
            s.commit()

        class _Ctx:
            def __init__(self) -> None:
                self._s = factory()

            async def __aenter__(self):
                return RealSqliteAsyncSession(self._s)

            async def __aexit__(self, *args):
                self._s.commit()
                self._s.close()
                return False

        ctx1 = dp.fsm.get_context(bot=bot, chat_id=1111, user_id=1111)
        ctx2 = dp.fsm.get_context(bot=bot, chat_id=2222, user_id=2222)
        await ctx1.set_state(MovieAddStates.waiting_for_files)
        await ctx1.update_data(title="Admin1 Movie", media_files=[])
        await ctx2.set_state(MovieAddStates.waiting_for_files)
        await ctx2.update_data(title="Admin2 Movie", media_files=[])

        settings = SimpleNamespace(STORAGE_CHANNEL_ID=-1003763910569)

        updates_a1 = [
            _make_private_media_update(
                user_id=1111, message_id=10 + i, file_name=f"A1.Part{i}.mkv", media_group_id="grp_a1"
            )
            for i in (1, 2)
        ]
        updates_a2 = [
            _make_private_media_update(
                user_id=2222, message_id=20 + i, file_name=f"A2.Part{i}.mkv", media_group_id="grp_a2"
            )
            for i in (1, 2, 3)
        ]

        with (
            patch("app.handlers.admin_movie.get_session", side_effect=lambda: _Ctx()),
            patch("app.handlers.admin_movie.get_settings", return_value=settings),
        ):
            await asyncio.gather(*(dp.feed_update(bot, u) for u in (updates_a1 + updates_a2)))

        d1 = (await ctx1.get_data())["media_files"]
        d2 = (await ctx2.get_data())["media_files"]
        assert len(d1) == 2
        assert len(d2) == 3
        assert all(m["telegram_file_id"].startswith("pm_vid_fid_1111_") for m in d1)
        assert all(m["telegram_file_id"].startswith("pm_vid_fid_2222_") for m in d2)
        # Copy failure preserved file IDs and reported warning
        assert all(m["storage_channel_id"] is None for m in d1)
        assert any("Storage channel copy failed" in t for t in sent_by_chat.get(1111, []))
    finally:
        _detach_routers(root)
        engine.dispose()
