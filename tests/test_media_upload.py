"""Tests for Telegram video/document upload in Add Movie and user file delivery."""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Document, Message, ReplyKeyboardMarkup, User as TelegramUser, Video

from app.core.constants import AdminRole
from app.database.models.admin import Admin
from app.database.models.media import MediaItem
from app.database.models.movie import Movie
from app.services.media_service import send_media_item
from app.services.movie_admin_service import create_movie
from app.states.catalogue import CatalogueStates, NavigationContext
from app.states.movie import MovieAddStates


@pytest.fixture
def memory_fsm_context() -> FSMContext:
    storage = MemoryStorage()
    key = StorageKey(bot_id=1, chat_id=100, user_id=7412083181)
    return FSMContext(storage=storage, key=key)


def _make_admin_msg(text: str | None = None, user_id: int = 7412083181) -> Message:
    msg = AsyncMock(spec=Message)
    msg.text = text
    msg.caption = None
    msg.video = None
    msg.document = None
    msg.photo = None
    msg.message_id = 500
    msg.chat = SimpleNamespace(id=100)
    msg.from_user = TelegramUser(id=user_id, is_bot=False, first_name="Owner")
    msg.bot = AsyncMock()
    msg.answer = AsyncMock()
    msg.answer_photo = AsyncMock()
    return msg


# ==============================================================================
# 1. ADMIN ADD MOVIE — UPLOAD MOVIE FILES (VIDEO / DOCUMENT / PARTS / CANCEL)
# ==============================================================================


@pytest.mark.asyncio
async def test_add_movie_upload_three_files_continuously_no_label_step(
    memory_fsm_context: FSMContext,
):
    """Upload screen -> photo poster + 3 files continuously (no label prompt) -> debounced summary -> DONE."""
    import asyncio
    from app.handlers import admin_movie
    from app.handlers.admin_movie import (
        done_movie_files,
        process_movie_file_upload,
        process_movie_poster_in_upload,
        remove_last_movie_file,
    )
    from aiogram.types import PhotoSize

    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    mock_session = AsyncMock()
    fake_settings = SimpleNamespace(STORAGE_CHANNEL_ID=-1003763910569)

    await memory_fsm_context.set_state(MovieAddStates.waiting_for_files)
    await memory_fsm_context.set_data({"title": "Aavesham", "category_id": 1, "release_year": 2024, "links": []})

    with patch("app.handlers.admin_movie.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie.get_settings", return_value=fake_settings), \
         patch("app.handlers.admin_movie.SUMMARY_DEBOUNCE_SECONDS", 0.05), \
         patch("app.handlers.admin_movie.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        # 0. Poster upload stays in waiting_for_files and sets poster_file_id
        msg_poster = _make_admin_msg()
        msg_poster.photo = [PhotoSize(file_id="poster_fid", file_unique_id="pu1", width=800, height=800)]
        await process_movie_poster_in_upload(msg_poster, memory_fsm_context)
        assert await memory_fsm_context.get_state() == MovieAddStates.waiting_for_files.state
        assert (await memory_fsm_context.get_data())["poster_file_id"] == "poster_fid"

        # 1. Upload File 1 (video with original filename) -> stays in waiting_for_files immediately
        msg_f1 = _make_admin_msg()
        msg_f1.message_id = 501
        msg_f1.video = Video(
            file_id="vid_file_1",
            file_unique_id="v_uniq_1",
            width=1920,
            height=1080,
            duration=7200,
            file_name="Movie.720p.mp4",
            file_size=1_500_000_000,
        )
        msg_f1.bot.copy_message = AsyncMock(return_value=SimpleNamespace(message_id=9001))
        await process_movie_file_upload(msg_f1, memory_fsm_context)
        assert await memory_fsm_context.get_state() == MovieAddStates.waiting_for_files.state

        # 2. Upload File 2 (video without filename, with caption) -> label from caption
        msg_f2 = _make_admin_msg()
        msg_f2.message_id = 502
        msg_f2.caption = "Director Cut"
        msg_f2.video = Video(
            file_id="vid_file_2",
            file_unique_id="v_uniq_2",
            width=1280,
            height=720,
            duration=3600,
            file_name=None,
            file_size=800_000_000,
        )
        msg_f2.bot.copy_message = AsyncMock(return_value=SimpleNamespace(message_id=9002))
        await process_movie_file_upload(msg_f2, memory_fsm_context)
        assert await memory_fsm_context.get_state() == MovieAddStates.waiting_for_files.state

        # 3. Upload File 3 (document without filename or caption) -> auto-generated "File 3"
        msg_f3 = _make_admin_msg()
        msg_f3.message_id = 503
        msg_f3.document = Document(
            file_id="doc_file_3",
            file_unique_id="d_uniq_3",
            file_name=None,
            file_size=120_000,
        )
        msg_f3.bot.copy_message = AsyncMock(return_value=SimpleNamespace(message_id=9003))
        await process_movie_file_upload(msg_f3, memory_fsm_context)
        assert await memory_fsm_context.get_state() == MovieAddStates.waiting_for_files.state

        # Wait for debounced summary
        await asyncio.sleep(0.15)
        summary_text = msg_f3.answer.call_args[0][0]
        assert "Total Files:</b> 3" in summary_text
        assert "Movie.720p.mp4" in summary_text
        assert "Director Cut" in summary_text
        assert "File 3" in summary_text
        upload_kb = msg_f3.answer.call_args[1]["reply_markup"]
        upload_btns = [b.text for r in upload_kb.keyboard for b in r]
        assert "✅ DONE" in upload_btns
        assert "🗑 Remove Last File" in upload_btns
        assert "⬅️ Go Back" in upload_btns
        assert "❌ CANCEL" in upload_btns

        data = await memory_fsm_context.get_data()
        assert [mf["label"] for mf in data["media_files"]] == [
            "Movie.720p.mp4",
            "Director Cut",
            "File 3",
        ]
        assert [mf["storage_message_id"] for mf in data["media_files"]] == [9001, 9002, 9003]

        # 4. Remove last file & DONE -> saves immediately
        msg_rem = _make_admin_msg("🗑 Remove Last File")
        await remove_last_movie_file(msg_rem, memory_fsm_context)
        assert len((await memory_fsm_context.get_data())["media_files"]) == 2

        saved = Movie(id=99, title="Aavesham", release_year=2024, category_id=1, is_active=True)
        msg_done = _make_admin_msg("✅ DONE")
        with patch("app.handlers.admin_movie.movie_admin_service.create_movie", AsyncMock(return_value=(True, "ok", saved))):
            await done_movie_files(msg_done, memory_fsm_context)
        assert await memory_fsm_context.get_state() is None


@pytest.mark.asyncio
async def test_add_movie_file_upload_storage_fallback_and_cancel(memory_fsm_context: FSMContext):
    """Storage copy failure logs warning without blocking upload; ❌ CANCEL clears FSM."""
    from app.handlers.admin_movie import cancel_add_movie, process_movie_file_upload

    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    fake_settings = SimpleNamespace(STORAGE_CHANNEL_ID=-1003763910569)

    await memory_fsm_context.set_state(MovieAddStates.waiting_for_files)
    await memory_fsm_context.set_data({"title": "Test", "links": []})

    with patch("app.handlers.admin_movie.guard_admin", return_value=admin), \
         patch("app.handlers.admin_movie.get_settings", return_value=fake_settings), \
         patch("app.handlers.admin_movie.audit_service.log_audit_event"), \
         patch("app.handlers.admin_movie.get_session") as mock_get_session:
        @asynccontextmanager
        async def fake_get_session():
            yield mock_session
        mock_get_session.side_effect = fake_get_session

        msg_vid = _make_admin_msg()
        msg_vid.video = Video(file_id="vid_1", file_unique_id="u1", width=1280, height=720, duration=100)
        msg_vid.bot.copy_message = AsyncMock(side_effect=RuntimeError("Bot not in channel"))

        await process_movie_file_upload(msg_vid, memory_fsm_context)
        assert await memory_fsm_context.get_state() == MovieAddStates.waiting_for_files.state
        media_files = (await memory_fsm_context.get_data())["media_files"]
        assert media_files[0]["telegram_file_id"] == "vid_1"
        assert media_files[0]["storage_message_id"] is None
        assert media_files[0]["label"] == "File 1"

        msg_cancel = _make_admin_msg("❌ CANCEL")
        await cancel_add_movie(msg_cancel, memory_fsm_context)
        assert await memory_fsm_context.get_state() is None


# ==============================================================================
# 2. SERVICE PERSISTENCE OF MEDIA ITEMS
# ==============================================================================


@pytest.mark.asyncio
async def test_create_movie_persists_media_items():
    """create_movie persists MediaItem rows alongside Movie inside one transaction."""
    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    admin = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)

    async def fake_flush():
        for call in mock_session.add.call_args_list:
            obj = call[0][0]
            if isinstance(obj, Movie) and obj.id is None:
                obj.id = 777

    mock_session.flush = AsyncMock(side_effect=fake_flush)

    payload = {
        "title": "Manjummel Boys",
        "release_year": 2024,
        "links": [],
        "media_files": [
            {
                "media_type": "video",
                "telegram_file_id": "vid_p1",
                "telegram_file_unique_id": "u_p1",
                "storage_channel_id": -1003763910569,
                "storage_message_id": 101,
                "label": "Part 1",
                "file_name": "mb_p1.mp4",
                "file_size": 500_000_000,
            },
            {
                "media_type": "document",
                "telegram_file_id": "doc_p2",
                "telegram_file_unique_id": "u_p2",
                "storage_channel_id": -1003763910569,
                "storage_message_id": 102,
                "label": "Part 2",
                "file_name": "mb_p2.mkv",
                "file_size": 600_000_000,
            },
        ],
    }

    with patch("app.services.movie_admin_service.admin_service.get_admin", return_value=admin), \
         patch("app.services.movie_admin_service.audit_service.log_audit_event"):
        ok, msg, movie = await create_movie(mock_session, 7412083181, payload)

    assert ok is True
    assert movie is not None
    added_items = [
        call[0][0] for call in mock_session.add.call_args_list if isinstance(call[0][0], MediaItem)
    ]
    assert len(added_items) == 2
    assert added_items[0].movie_id == 777
    assert added_items[0].label == "Part 1"
    assert added_items[1].media_type == "document"
    assert added_items[1].sort_order == 1


# ==============================================================================
# 3. STORAGE FALLBACK & DIRECT MOVIE DELIVERY TESTS
# ==============================================================================


@pytest.mark.asyncio
async def test_send_media_item_falls_back_to_storage_channel():
    """If direct file_id send fails, send_media_item copies from STORAGE_CHANNEL_ID."""
    bot = AsyncMock()
    bot.send_document = AsyncMock(side_effect=RuntimeError("Expired file_id"))
    bot.copy_message = AsyncMock()

    item = MediaItem(
        id=99,
        movie_id=1,
        media_type="document",
        telegram_file_id="old_fid",
        storage_channel_id=-1003763910569,
        storage_message_id=333,
        is_active=True,
    )
    with patch("app.services.media_service.get_configured_delivery_caption", return_value=""):
        ok = await send_media_item(bot, 12345, item, caption="Test")
    assert ok is True
    bot.copy_message.assert_awaited_once_with(
        chat_id=12345,
        from_chat_id=-1003763910569,
        message_id=333,
        caption="Test",
    )


# ==============================================================================
# 4. DIRECT MOVIE DELIVERY TESTS (POSTER FIRST -> ALL FILES ORDERED)
# ==============================================================================


@pytest.mark.asyncio
async def test_direct_movie_delivery_poster_first_and_all_files_ordered(
    memory_fsm_context: FSMContext,
):
    """Tapping a movie sends poster first, then all uploaded files in sort_order, preserving FSM list state."""
    movie = Movie(id=55, title="Premalu", release_year=2024, is_active=True)
    item1 = MediaItem(
        id=1, movie_id=55, media_type="video", telegram_file_id="vid_480",
        telegram_file_unique_id="u_480", label="480p", sort_order=0, is_active=True,
    )
    item2 = MediaItem(
        id=2, movie_id=55, media_type="video", telegram_file_id="vid_720",
        telegram_file_unique_id="u_720", label="720p", sort_order=1, is_active=True,
    )
    item3 = MediaItem(
        id=3, movie_id=55, media_type="document", telegram_file_id="doc_sub",
        telegram_file_unique_id="u_sub", label="Subtitle", sort_order=2, is_active=True,
    )
    item_dup = MediaItem(
        id=4, movie_id=55, media_type="video", telegram_file_id="vid_720",
        telegram_file_unique_id="u_720", label="720p dup", sort_order=3, is_active=True,
    )

    await memory_fsm_context.set_state(CatalogueStates.BROWSING_MOVIES)
    await memory_fsm_context.set_data(
        NavigationContext(
            current_state="browsing_movies",
            category_id=1,
            year=2024,
            page=1,
            displayed_movies={"🎬 Premalu (2024)": 55},
        ).to_dict()
    )

    @asynccontextmanager
    async def fake_session():
        yield AsyncMock()

    call_order: list[str] = []
    msg = _make_admin_msg("🎬 Premalu (2024)", user_id=12345)

    async def rec_photo(*args, **kwargs):
        call_order.append("poster")

    async def rec_video(*args, **kwargs):
        call_order.append(f"video:{kwargs.get('video')}:{kwargs.get('caption')}")

    async def rec_doc(*args, **kwargs):
        call_order.append(f"doc:{kwargs.get('document')}:{kwargs.get('caption')}")

    msg.bot.send_photo = AsyncMock(side_effect=rec_photo)
    msg.bot.send_video = AsyncMock(side_effect=rec_video)
    msg.bot.send_document = AsyncMock(side_effect=rec_doc)

    from app.handlers.movies import deliver_movie_directly

    with patch("app.handlers.movies.get_session", fake_session), \
         patch("app.handlers.movies.get_movie_delivery_bundle", new_callable=AsyncMock, return_value=(movie, "poster_fid_55", [item1, item2, item3, item_dup])), \
         patch("app.services.media_service.get_configured_delivery_caption", return_value=""), \
         patch("app.handlers.movies.asyncio.sleep", new_callable=AsyncMock):
        await deliver_movie_directly(msg, memory_fsm_context, 55)

    assert await memory_fsm_context.get_state() == CatalogueStates.BROWSING_MOVIES
    assert call_order == [
        "poster",
        "video:vid_480:🎬 Premalu — File 1/3",
        "video:vid_720:🎬 Premalu — File 2/3",
        "doc:doc_sub:🎬 Premalu — File 3/3",
    ]


@pytest.mark.asyncio
async def test_real_dispatcher_routing_delivers_poster_and_all_files_directly():
    """End-to-end Dispatcher + setup_routers() test: tapping movie name delivers poster + all 3 files directly."""
    from datetime import datetime, timezone
    from aiogram import Bot, Dispatcher
    from aiogram.types import Chat, Update
    from app.handlers import setup_routers

    storage = MemoryStorage()
    dp = Dispatcher(storage=storage)
    root_router = setup_routers()
    dp.include_router(root_router)

    call_order: list[str] = []

    async def rec_bot_call(method, *args, **kwargs):
        if hasattr(method, "photo"):
            call_order.append(f"photo:{method.photo}")
        return SimpleNamespace(message_id=len(call_order))

    bot = AsyncMock(side_effect=rec_bot_call)
    bot.id = 9211347702

    async def rec_photo(*args, **kwargs):
        call_order.append(f"photo:{kwargs.get('photo')}")

    async def rec_video(*args, **kwargs):
        call_order.append(f"video:{kwargs.get('video')}")

    async def rec_doc(*args, **kwargs):
        call_order.append(f"doc:{kwargs.get('document')}")

    bot.send_photo = AsyncMock(side_effect=rec_photo)
    bot.send_video = AsyncMock(side_effect=rec_video)
    bot.send_document = AsyncMock(side_effect=rec_doc)

    fsm_key = StorageKey(bot_id=bot.id, chat_id=999, user_id=12345)
    ctx = FSMContext(storage=storage, key=fsm_key)
    await ctx.set_state(CatalogueStates.BROWSING_MOVIES)
    await ctx.set_data(
        NavigationContext(
            current_state="browsing_movies",
            category_id=1,
            year=2024,
            page=1,
            displayed_movies={"🎬 Aavesham (2024)": 101},
        ).to_dict()
    )

    movie = Movie(id=101, title="Aavesham", release_year=2024, is_active=True)
    f1 = MediaItem(id=1, movie_id=101, media_type="video", telegram_file_id="v1", label="Aavesham.720p.mp4", sort_order=0, is_active=True)
    f2 = MediaItem(id=2, movie_id=101, media_type="video", telegram_file_id="v2", label="Aavesham.1080p.mp4", sort_order=1, is_active=True)
    f3 = MediaItem(id=3, movie_id=101, media_type="document", telegram_file_id="d3", label="Aavesham.srt", sort_order=2, is_active=True)

    @asynccontextmanager
    async def fake_session():
        yield AsyncMock()

    update = Update(
        update_id=1,
        message=Message(
            message_id=10,
            date=datetime.now(timezone.utc),
            chat=Chat(id=999, type="private"),
            from_user=TelegramUser(id=12345, is_bot=False, first_name="Viewer"),
            text="🎬 Aavesham (2024)",
        ),
    )

    try:
        with patch("app.handlers.movies.get_session", fake_session), \
             patch("app.handlers.movies.get_movie_delivery_bundle", new_callable=AsyncMock, return_value=(movie, "poster_101", [f1, f2, f3])), \
             patch("app.handlers.movies.asyncio.sleep", new_callable=AsyncMock):
            await dp.feed_update(bot, update)
            assert await ctx.get_state() == CatalogueStates.BROWSING_MOVIES.state
            assert call_order == ["photo:poster_101", "video:v1", "video:v2", "doc:d3"]
    finally:
        for sub in list(root_router.sub_routers):
            sub._parent_router = None
        root_router._parent_router = None
        await storage.close()


@pytest.mark.asyncio
async def test_direct_movie_delivery_no_poster_no_files_and_partial_failure(
    memory_fsm_context: FSMContext,
):
    """Handles no poster, poster-only with no files, and partial file errors gracefully."""
    from app.handlers.movies import deliver_movie_directly

    movie = Movie(id=77, title="Kumbalangi Nights", release_year=2019, is_active=True)

    @asynccontextmanager
    async def fake_session():
        yield AsyncMock()

    msg1 = _make_admin_msg(user_id=12345)
    with patch("app.handlers.movies.get_session", fake_session), \
         patch("app.handlers.movies.get_movie_delivery_bundle", new_callable=AsyncMock, return_value=(movie, "poster_77", [])):
        ok = await deliver_movie_directly(msg1, memory_fsm_context, 77)
        assert ok is True
        msg1.bot.send_photo.assert_awaited_once()
        assert "No files are currently available for this movie." in msg1.answer.call_args[0][0]

    bad_item = MediaItem(
        id=1, movie_id=77, media_type="video", telegram_file_id="bad_fid",
        label="Part 1", sort_order=0, is_active=True,
    )
    good_item = MediaItem(
        id=2, movie_id=77, media_type="document", telegram_file_id="good_fid",
        label="Part 2", sort_order=1, is_active=True,
    )
    msg2 = _make_admin_msg(user_id=12345)
    msg2.bot.send_video = AsyncMock(side_effect=RuntimeError("Deleted"))
    with patch("app.handlers.movies.get_session", fake_session), \
         patch("app.handlers.movies.get_movie_delivery_bundle", new_callable=AsyncMock, return_value=(movie, None, [bad_item, good_item])), \
         patch("app.handlers.movies.asyncio.sleep", new_callable=AsyncMock):
        ok = await deliver_movie_directly(msg2, memory_fsm_context, 77)
        assert ok is True
        msg2.bot.send_photo.assert_not_awaited()
        msg2.bot.send_document.assert_awaited_once()
        assert "1 of 2 file(s)" in msg2.answer.call_args[0][0]
