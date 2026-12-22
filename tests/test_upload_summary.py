"""Tests for debounced Add Movie upload summary (3-second idle batching)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import SimpleEventIsolation
from aiogram.fsm.storage.base import StorageKey
from aiogram.types import Chat, Document, Message, PhotoSize, ReplyKeyboardMarkup, Update, User, Video

from app.core.constants import AdminRole, MAX_FILES_PER_MOVIE
from app.handlers import admin_movie, setup_routers
from app.services.mongo_fsm_storage import MongoFSMStorage
from app.states.movie import MovieAddStates

ADMIN_1 = 7412083181
ADMIN_2 = 7412083182
BOT_TOKEN = "123456789:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"


class _FakeBotSession:
    def __init__(self, sent: list[dict[str, Any]], copy_delay: float = 0.0, fail_copy_ids: set[int] | None = None) -> None:
        self.sent = sent
        self.copy_delay = copy_delay
        self.fail_copy_ids = fail_copy_ids or set()
        self.copy_calls = 0

    async def __call__(self, _bot: Bot, method: Any, timeout: int | None = None) -> Any:
        name = type(method).__name__
        if name == "CopyMessage":
            self.copy_calls += 1
            if self.copy_delay > 0:
                await asyncio.sleep(self.copy_delay)
            if getattr(method, "message_id", None) in self.fail_copy_ids:
                raise RuntimeError("Simulated storage copy failure")
            return type("MsgId", (), {"message_id": 9000 + self.copy_calls})()
        chat_id = getattr(method, "chat_id", ADMIN_1)
        text = getattr(method, "text", None)
        reply_markup = getattr(method, "reply_markup", None)
        self.sent.append(
            {
                "chat_id": chat_id,
                "text": text,
                "reply_markup": reply_markup,
            }
        )
        return Message(
            message_id=len(self.sent),
            date=datetime.now(UTC),
            chat=Chat(id=chat_id, type="private"),
            text=text or "ok",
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


def _msg_update(update_id: int, user_id: int = ADMIN_1, **kwargs: Any) -> Update:
    return Update(
        update_id=update_id,
        message=Message(
            message_id=update_id,
            date=datetime.now(UTC),
            chat=Chat(id=user_id, type="private"),
            from_user=User(id=user_id, is_bot=False, first_name=f"Admin{user_id}"),
            **kwargs,
        ),
    )


def _video(idx: int, name: str | None = None, uid: str | None = None) -> Video:
    return Video(
        file_id=f"vid_{idx}",
        file_unique_id=uid or f"u_vid_{idx}",
        width=1280,
        height=720,
        duration=60,
        file_name=name or f"Part.{idx:02d}.mkv",
        file_size=1024 * (idx + 1),
    )


@pytest.fixture
async def summary_env(mongomock_db, monkeypatch):
    monkeypatch.setattr(admin_movie, "SUMMARY_DEBOUNCE_SECONDS", 0.08)

    now = datetime.now(UTC)
    await mongomock_db.admins.insert_many(
        [
            {
                "id": 1,
                "telegram_id": ADMIN_1,
                "role": AdminRole.OWNER.value,
                "is_active": True,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": 2,
                "telegram_id": ADMIN_2,
                "role": AdminRole.OWNER.value,
                "is_active": True,
                "created_at": now,
                "updated_at": now,
            },
        ]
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
    session = _FakeBotSession(sent)
    bot = Bot(
        token=BOT_TOKEN,
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    storage = MongoFSMStorage()
    dp = Dispatcher(storage=storage, events_isolation=SimpleEventIsolation())
    root = setup_routers()
    dp.include_router(root)
    seq = {"n": 1}

    async def feed(user_id: int = ADMIN_1, **kwargs: Any) -> int:
        uid = seq["n"]
        seq["n"] += 1
        await dp.feed_update(bot, _msg_update(uid, user_id=user_id, **kwargs))
        return uid

    async def state_and_data(user_id: int = ADMIN_1) -> tuple[str | None, dict[str, Any]]:
        key = StorageKey(bot_id=bot.id, chat_id=user_id, user_id=user_id)
        return await storage.get_state(key), await storage.get_data(key)

    async def enter_upload(title: str = "TestMovie", user_id: int = ADMIN_1) -> None:
        await feed(user_id=user_id, text="🎬 Add Movie")
        await feed(user_id=user_id, text="📁 Malayalam Movies")
        await feed(user_id=user_id, text="📅 2026")
        await feed(user_id=user_id, text=title)
        assert (await state_and_data(user_id))[0] == MovieAddStates.waiting_for_files.state

    try:
        yield mongomock_db, sent, session, feed, dp, bot, state_and_data, enter_upload
    finally:
        for task in list(admin_movie._summary_tasks.values()):
            if not task.done():
                task.cancel()
        if admin_movie._summary_tasks:
            await asyncio.gather(*admin_movie._summary_tasks.values(), return_exceptions=True)
        admin_movie._summary_tasks.clear()
        admin_movie._pending_batches.clear()
        _detach_all(root)


@pytest.mark.asyncio
async def test_ten_file_album_sends_single_summary(summary_env) -> None:
    _, sent, _, _, dp, bot, state_and_data, enter_upload = summary_env
    await enter_upload("AlbumMovie")
    sent.clear()

    tasks = [
        dp.feed_update(bot, _msg_update(100 + i, video=_video(i, f"Album.Part{i}.mkv")))
        for i in range(1, 11)
    ]
    await asyncio.gather(*tasks)

    # No immediate per-file replies
    assert len(sent) == 0

    await asyncio.sleep(0.20)

    assert len(sent) == 1
    text = sent[0]["text"] or ""
    assert "Total Files:</b> 10" in text
    assert "Poster:</b> No" in text
    for i in range(1, 11):
        assert f"Album.Part{i}.mkv" in text
    btns = _kb_texts(sent[0]["reply_markup"])
    assert "✅ DONE" in btns
    assert "🗑 Remove Last File" in btns
    assert "⬅️ Go Back" in btns
    assert "❌ CANCEL" in btns

    _, data = await state_and_data()
    assert len(data["media_files"]) == 10


@pytest.mark.asyncio
async def test_done_right_after_files_cancels_summary_and_saves_all(summary_env) -> None:
    db, sent, _, feed, _, _, state_and_data, enter_upload = summary_env
    await enter_upload("FastDoneMovie")
    sent.clear()

    await feed(video=_video(1, "Fast.1.mkv"))
    await feed(video=_video(2, "Fast.2.mkv"))
    await feed(video=_video(3, "Fast.3.mkv"))
    await feed(text="✅ DONE")

    assert (await state_and_data())[0] is None
    assert len(sent) == 1
    assert "Movie Successfully Added" in (sent[0]["text"] or "")
    assert "Files:</b> 3" in (sent[0]["text"] or "")

    # Wait past debounce — no delayed summary should arrive
    await asyncio.sleep(0.20)
    assert len(sent) == 1

    movie = await db.movies.find_one({"title": "FastDoneMovie"})
    assert movie is not None
    assert await db.media_items.count_documents({"movie_id": movie["id"]}) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "action_text",
    ["❌ CANCEL", "⬅️ Go Back", "/admin", "🎬 Malayalam Latest Movies"],
)
async def test_leaving_upload_cancels_pending_summary(summary_env, action_text: str) -> None:
    _, sent, _, feed, _, _, _, enter_upload = summary_env
    await enter_upload("EscapeMovie")
    sent.clear()

    await feed(video=_video(1, "Esc.1.mkv"))
    assert len(sent) == 0

    await feed(text=action_text)
    replies_after_action = len(sent)
    assert replies_after_action == 1

    await asyncio.sleep(0.20)
    assert len(sent) == replies_after_action
    assert all("Upload Summary" not in (m["text"] or "") for m in sent)


@pytest.mark.asyncio
async def test_slow_copy_restarts_timer_and_sends_one_summary(summary_env) -> None:
    _, sent, session, _, dp, bot, state_and_data, enter_upload = summary_env
    await enter_upload("SlowCopyMovie")
    sent.clear()
    session.copy_delay = 0.14  # > debounce (0.08s)

    await asyncio.gather(
        dp.feed_update(bot, _msg_update(201, video=_video(1, "Slow.1.mkv"))),
        dp.feed_update(bot, _msg_update(202, video=_video(2, "Slow.2.mkv"))),
    )
    # While copy finishes, debounce must not have fired prematurely
    assert len(sent) == 0

    await asyncio.sleep(0.22)
    assert len(sent) == 1
    text = sent[0]["text"] or ""
    assert "Total Files:</b> 2" in text
    assert "Slow.1.mkv" in text
    assert "Slow.2.mkv" in text
    assert len((await state_and_data())[1]["media_files"]) == 2


@pytest.mark.asyncio
async def test_twenty_one_files_reports_one_over_limit(summary_env) -> None:
    _, sent, _, feed, _, _, state_and_data, enter_upload = summary_env
    await enter_upload("Limit21Movie")
    sent.clear()

    for i in range(1, MAX_FILES_PER_MOVIE + 2):
        await feed(video=_video(i, f"F{i:02d}.mkv"))

    assert len(sent) == 0
    await asyncio.sleep(0.20)

    assert len(sent) == 1
    text = sent[0]["text"] or ""
    assert f"Total Files:</b> {MAX_FILES_PER_MOVIE}" in text
    assert f"Over limit (max {MAX_FILES_PER_MOVIE}):</b> 1 skipped" in text
    assert len((await state_and_data())[1]["media_files"]) == MAX_FILES_PER_MOVIE


@pytest.mark.asyncio
async def test_two_admins_uploading_simultaneously_isolated(summary_env) -> None:
    _, sent, _, _, dp, bot, state_and_data, enter_upload = summary_env
    await enter_upload("Admin1Movie", user_id=ADMIN_1)
    await enter_upload("Admin2Movie", user_id=ADMIN_2)
    sent.clear()

    await asyncio.gather(
        dp.feed_update(bot, _msg_update(301, user_id=ADMIN_1, video=_video(1, "A1.One.mkv", uid="u_a1_1"))),
        dp.feed_update(bot, _msg_update(302, user_id=ADMIN_2, video=_video(2, "A2.One.mkv", uid="u_a2_1"))),
        dp.feed_update(bot, _msg_update(303, user_id=ADMIN_1, photo=[PhotoSize(file_id="p_a1", file_unique_id="up_a1", width=100, height=100)])),
    )

    await asyncio.sleep(0.20)

    a1_msgs = [m for m in sent if m["chat_id"] == ADMIN_1]
    a2_msgs = [m for m in sent if m["chat_id"] == ADMIN_2]
    assert len(a1_msgs) == 1
    assert len(a2_msgs) == 1
    assert "A1.One.mkv" in (a1_msgs[0]["text"] or "")
    assert "A2.One.mkv" not in (a1_msgs[0]["text"] or "")
    assert "Poster:</b> Yes (updated)" in (a1_msgs[0]["text"] or "")
    assert "A2.One.mkv" in (a2_msgs[0]["text"] or "")
    assert "A1.One.mkv" not in (a2_msgs[0]["text"] or "")
    assert "Poster:</b> No" in (a2_msgs[0]["text"] or "")

    assert len((await state_and_data(ADMIN_1))[1]["media_files"]) == 1
    assert len((await state_and_data(ADMIN_2))[1]["media_files"]) == 1


@pytest.mark.asyncio
async def test_duplicates_storage_failure_html_escape_and_length_cap(summary_env) -> None:
    _, sent, session, feed, _, _, _, enter_upload = summary_env
    await enter_upload("EdgeMovie")
    sent.clear()
    session.fail_copy_ids.add(4)

    await feed(video=_video(1, "<script>alert(1)</script>.mkv", uid="dup_u"))
    await feed(video=_video(2, "dup.mkv", uid="dup_u"))  # duplicate
    # Update id 4 fails copy_message
    await feed(video=_video(3, "fail_copy.mkv", uid="fail_u"))

    await asyncio.sleep(0.20)
    assert len(sent) == 1
    text = sent[0]["text"] or ""
    assert "&lt;script&gt;alert(1)&lt;/script&gt;.mkv" in text
    assert "<script>" not in text
    assert "Duplicates skipped:</b> 1" in text
    assert "Total Files:</b> 2" in text
    assert len(text) < 4096

    # Verify formatting stays under Telegram 4096 limit even for huge label batches
    batch = admin_movie._UploadBatch(
        session_token="t",
        added_labels=["X" * 200 for _ in range(100)],
        skipped_duplicates=3,
        over_limit_count=2,
        storage_failures=1,
    )
    rendered = admin_movie._format_upload_summary(batch, 20, True)
    assert len(rendered) < 4096
    assert "more file(s)" in rendered


@pytest.mark.asyncio
async def test_remove_last_file_cancels_pending_summary(summary_env) -> None:
    _, sent, _, feed, _, _, state_and_data, enter_upload = summary_env
    await enter_upload("RemoveMovie")
    sent.clear()

    await feed(video=_video(1, "Keep.mkv"))
    await feed(video=_video(2, "Drop.mkv"))
    await feed(text="🗑 Remove Last File")

    assert len(sent) == 1
    assert "Removed <b>Drop.mkv</b>" in (sent[0]["text"] or "")
    await asyncio.sleep(0.20)
    assert len(sent) == 1
    assert len((await state_and_data())[1]["media_files"]) == 1
