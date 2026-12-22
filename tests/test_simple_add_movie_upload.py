"""Tests for simplified Add Movie upload step: files, albums, photo poster, DONE."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.base import StorageKey
from aiogram.types import Chat, Document, Message, PhotoSize, ReplyKeyboardMarkup, Update, User, Video

from app.core.constants import AdminRole, MAX_FILES_PER_MOVIE
from app.handlers import admin_movie, setup_routers
from app.services import movie_admin_service
from app.services.mongo_fsm_storage import MongoFSMStorage
from app.states.movie import MovieAddStates

OWNER_ID = 7412083181
BOT_TOKEN = "123456789:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"


class _FakeBotSession:
    def __init__(self, sent: list[dict[str, Any]]) -> None:
        self._sent = sent

    async def __call__(self, _bot: Bot, method: Any, timeout: int | None = None) -> Any:
        name = type(method).__name__
        if name == "CopyMessage":
            return type("MsgId", (), {"message_id": 9000 + len(self._sent)})()
        self._sent.append(
            {
                "text": getattr(method, "text", None),
                "reply_markup": getattr(method, "reply_markup", None),
            }
        )
        return Message(
            message_id=len(self._sent),
            date=datetime.now(UTC),
            chat=Chat(id=getattr(method, "chat_id", OWNER_ID), type="private"),
            text=getattr(method, "text", "ok"),
        )

    async def close(self) -> None:
        return None


def _kb_texts(reply_markup: Any) -> list[str]:
    if not isinstance(reply_markup, ReplyKeyboardMarkup):
        return []
    return [btn.text for row in reply_markup.keyboard for btn in row]


def _detach_all(root_router: Any) -> None:
    for child in list(root_router.sub_routers):
        child._parent_router = None
    root_router.sub_routers.clear()
    root_router._parent_router = None


def _msg_update(update_id: int, **kwargs: Any) -> Update:
    return Update(
        update_id=update_id,
        message=Message(
            message_id=update_id,
            date=datetime.now(UTC),
            chat=Chat(id=OWNER_ID, type="private"),
            from_user=User(id=OWNER_ID, is_bot=False, first_name="Owner"),
            **kwargs,
        ),
    )


@pytest.fixture
async def upload_env(mongomock_db, monkeypatch):
    monkeypatch.setattr(admin_movie, "SUMMARY_DEBOUNCE_SECONDS", 0.05)
    now = datetime.now(UTC)
    await mongomock_db.admins.insert_one(
        {
            "id": 1,
            "telegram_id": OWNER_ID,
            "role": AdminRole.OWNER.value,
            "is_active": True,
            "created_at": now,
            "updated_at": now,
        }
    )
    await mongomock_db.categories.insert_one(
        {
            "id": 1,
            "name": "Malayalam Movies",
            "slug": "malayalam-movies",
            "is_active": True,
            "display_order": 0,
            "created_at": now,
        }
    )

    sent: list[dict[str, Any]] = []
    bot = Bot(
        token=BOT_TOKEN,
        session=_FakeBotSession(sent),
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    storage = MongoFSMStorage()
    dp = Dispatcher(storage=storage)
    root = setup_routers()
    dp.include_router(root)
    seq = {"n": 1}

    async def feed(**kwargs: Any) -> list[dict[str, Any]]:
        sent.clear()
        uid = seq["n"]
        seq["n"] += 1
        await dp.feed_update(bot, _msg_update(uid, **kwargs))
        return list(sent)

    async def state_and_data() -> tuple[str | None, dict[str, Any]]:
        key = StorageKey(bot_id=bot.id, chat_id=OWNER_ID, user_id=OWNER_ID)
        return await storage.get_state(key), await storage.get_data(key)

    async def enter_upload(title: str = "Premalu") -> None:
        await feed(text="🎬 Add Movie")
        await feed(text="📁 Malayalam Movies")
        await feed(text="📅 2026")
        await feed(text=title)
        assert (await state_and_data())[0] == MovieAddStates.waiting_for_files.state

    try:
        yield mongomock_db, feed, state_and_data, enter_upload, dp, bot
    finally:
        for task in list(admin_movie._summary_tasks.values()):
            if not task.done():
                task.cancel()
        if admin_movie._summary_tasks:
            await asyncio.gather(*admin_movie._summary_tasks.values(), return_exceptions=True)
        admin_movie._summary_tasks.clear()
        admin_movie._pending_batches.clear()
        _detach_all(root)


def test_old_states_removed() -> None:
    assert [s.state for s in MovieAddStates.__states__] == [
        "MovieAddStates:waiting_for_category",
        "MovieAddStates:waiting_for_year",
        "MovieAddStates:waiting_for_title",
        "MovieAddStates:waiting_for_files",
    ]


@pytest.mark.asyncio
async def test_full_upload_with_video_document_photos_and_done_saves(upload_env) -> None:
    db, feed, state_and_data, enter_upload, _, _ = upload_env
    await enter_upload("Premalu")

    # DONE with 0 files rejected
    replies = await feed(text="✅ DONE")
    assert (await state_and_data())[0] == MovieAddStates.waiting_for_files.state
    assert "at least one" in (replies[-1]["text"] or "").lower()

    # Upload video + document + 2 photos (last photo wins, not counted as file)
    await feed(
        video=Video(
            file_id="vid_1",
            file_unique_id="u_vid_1",
            width=1920,
            height=1080,
            duration=120,
            file_name="Premalu.Part1.mkv",
            file_size=1024,
        )
    )
    await feed(
        document=Document(
            file_id="doc_1",
            file_unique_id="u_doc_1",
            file_name="Premalu.Part2.mkv",
            mime_type="video/x-matroska",
            file_size=2048,
        )
    )
    await feed(photo=[PhotoSize(file_id="poster_1", file_unique_id="up1", width=100, height=100)])
    await feed(photo=[PhotoSize(file_id="poster_2", file_unique_id="up2", width=200, height=200)])
    await asyncio.sleep(0.12)

    _, data = await state_and_data()
    assert len(data["media_files"]) == 2
    assert data["poster_file_id"] == "poster_2"
    sent_log = upload_env[5].session._sent
    assert len(sent_log) == 1
    summary_text = sent_log[-1]["text"] or ""
    assert "Total Files:</b> 2" in summary_text
    assert "Poster:</b> Yes" in summary_text

    # Image sent as document rejected
    replies = await feed(
        document=Document(
            file_id="img_doc",
            file_unique_id="u_img_doc",
            file_name="poster.jpg",
            mime_type="image/jpeg",
        )
    )
    assert "resend it as a <b>photo</b>" in (replies[-1]["text"] or "").lower()
    assert len((await state_and_data())[1]["media_files"]) == 2

    # DONE saves immediately
    replies = await feed(text="✅ DONE")
    assert (await state_and_data())[0] is None
    text = replies[-1]["text"] or ""
    assert "Malayalam Movies" in text
    assert "2026" in text
    assert "Premalu" in text
    assert "Files:</b> 2" in text
    assert "Poster:</b> Yes" in text
    btns = _kb_texts(replies[-1]["reply_markup"])
    assert "🎬 Add Movie" in btns
    assert "🏠 Admin Dashboard" in btns

    movie = await db.movies.find_one({"title": "Premalu"})
    assert movie is not None
    assert movie["description"] is None
    assert movie["poster_file_id"] == "poster_2"
    assert movie["release_year"] == 2026
    assert await db.media_items.count_documents({"movie_id": movie["id"]}) == 2


@pytest.mark.asyncio
async def test_remove_last_file_keeps_poster_and_duplicate_skipped(upload_env) -> None:
    db, feed, state_and_data, enter_upload, _, _ = upload_env
    await enter_upload("Aavesham")

    await feed(photo=[PhotoSize(file_id="poster_a", file_unique_id="upa", width=100, height=100)])
    vid = Video(file_id="vid_a", file_unique_id="u_vid_a", width=1280, height=720, duration=60, file_name="A.mkv")
    await feed(video=vid)
    # Duplicate file_unique_id skipped
    await feed(video=vid)
    assert len((await state_and_data())[1]["media_files"]) == 1

    await feed(text="🗑 Remove Last File")
    _, data = await state_and_data()
    assert data["media_files"] == []
    assert data["poster_file_id"] == "poster_a"


@pytest.mark.asyncio
async def test_double_done_saves_only_once(upload_env) -> None:
    db, feed, state_and_data, enter_upload, dp, bot = upload_env
    await enter_upload("Manjummel")
    await feed(
        video=Video(file_id="vid_m", file_unique_id="u_vid_m", width=1280, height=720, duration=60, file_name="M.mkv")
    )

    await asyncio.gather(
        dp.feed_update(bot, _msg_update(901, text="✅ DONE")),
        dp.feed_update(bot, _msg_update(902, text="✅ DONE")),
    )
    assert await db.movies.count_documents({"title": "Manjummel"}) == 1


@pytest.mark.asyncio
async def test_save_failure_preserves_data_for_retry(upload_env) -> None:
    db, feed, state_and_data, enter_upload, _, _ = upload_env
    await enter_upload("Bramayugam")
    await feed(
        video=Video(file_id="vid_b", file_unique_id="u_vid_b", width=1280, height=720, duration=60, file_name="B.mkv")
    )

    with patch.object(
        movie_admin_service,
        "create_movie",
        new=AsyncMock(return_value=(False, "Temporary DB error", None)),
    ):
        replies = await feed(text="✅ DONE")

    state, data = await state_and_data()
    assert state == MovieAddStates.waiting_for_files.state
    assert data["title"] == "Bramayugam"
    assert len(data["media_files"]) == 1
    assert "preserved" in (replies[-1]["text"] or "").lower()

    # Retry succeeds and shows Poster: No
    replies = await feed(text="✅ DONE UPLOADING")
    assert (await state_and_data())[0] is None
    assert "Poster:</b> No" in (replies[-1]["text"] or "")
    assert await db.movies.count_documents({"title": "Bramayugam"}) == 1


@pytest.mark.asyncio
async def test_file_limit_enforced(upload_env) -> None:
    _, feed, state_and_data, enter_upload, _, _ = upload_env
    await enter_upload("LimitTest")

    for i in range(MAX_FILES_PER_MOVIE):
        await feed(
            video=Video(
                file_id=f"vf_{i}",
                file_unique_id=f"uv_{i}",
                width=640,
                height=360,
                duration=10,
                file_name=f"P{i}.mkv",
            )
        )
    await feed(
        video=Video(file_id="vf_over", file_unique_id="uv_over", width=640, height=360, duration=10, file_name="Over.mkv")
    )
    await asyncio.sleep(0.12)
    sent_log = upload_env[5].session._sent
    assert len((await state_and_data())[1]["media_files"]) == MAX_FILES_PER_MOVIE
    assert "over limit" in (sent_log[-1]["text"] or "").lower()


@pytest.mark.asyncio
async def test_saved_movie_appears_in_user_year_list_and_sends_poster_and_files(upload_env) -> None:
    db, feed, state_and_data, enter_upload, dp, bot = upload_env
    await enter_upload("Kishkindha")
    await feed(photo=[PhotoSize(file_id="poster_k", file_unique_id="upk", width=400, height=600)])
    await feed(
        video=Video(
            file_id="vid_k1",
            file_unique_id="u_vid_k1",
            width=1920,
            height=1080,
            duration=120,
            file_name="K.Part1.mkv",
        )
    )
    await feed(
        document=Document(
            file_id="doc_k2",
            file_unique_id="u_doc_k2",
            file_name="K.Part2.mkv",
            mime_type="video/x-matroska",
        )
    )
    await feed(text="✅ DONE")
    assert (await state_and_data())[0] is None

    # Regular user browses Latest Movies -> 2026 -> Kishkindha
    user_id = 333222111
    delivered: list[str] = []
    orig_session = bot.session

    class _TrackingSession:
        async def __call__(self, _bot: Bot, method: Any, timeout: int | None = None) -> Any:
            delivered.append(type(method).__name__)
            return await orig_session(_bot, method, timeout)

        async def close(self) -> None:
            return None

    bot.session = _TrackingSession()
    try:
        # 1. Category -> year list includes 2026
        await dp.feed_update(bot, _msg_update(801, text="🎬 Malayalam Latest Movies"))
        # Actually use regular user id via inline message
        await dp.feed_update(
            bot,
            Update(
                update_id=802,
                message=Message(
                    message_id=802,
                    date=datetime.now(UTC),
                    chat=Chat(id=user_id, type="private"),
                    from_user=User(id=user_id, is_bot=False, first_name="Viewer"),
                    text="🎬 Malayalam Latest Movies",
                ),
            ),
        )
        await dp.feed_update(
            bot,
            Update(
                update_id=803,
                message=Message(
                    message_id=803,
                    date=datetime.now(UTC),
                    chat=Chat(id=user_id, type="private"),
                    from_user=User(id=user_id, is_bot=False, first_name="Viewer"),
                    text="📅 2026",
                ),
            ),
        )
        await dp.feed_update(
            bot,
            Update(
                update_id=804,
                message=Message(
                    message_id=804,
                    date=datetime.now(UTC),
                    chat=Chat(id=user_id, type="private"),
                    from_user=User(id=user_id, is_bot=False, first_name="Viewer"),
                    text="🎬 Kishkindha (2026)",
                ),
            ),
        )
    finally:
        bot.session = orig_session

    assert "SendPhoto" in delivered
    assert "SendVideo" in delivered
    assert "SendDocument" in delivered
