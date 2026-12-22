"""Tests for simplified Add Movie entry flow: Category -> Year -> Name -> Upload screen."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.base import StorageKey
from aiogram.types import Chat, Message, ReplyKeyboardMarkup, Update, User

from app.core.constants import AdminRole
from app.core.guards import UNAUTHORIZED_MESSAGE
from app.handlers import setup_routers
from app.keyboards.navigation import BTN_GO_BACK, BTN_MALAYALAM_LATEST
from app.services.mongo_fsm_storage import MongoFSMStorage
from app.states.catalogue import CatalogueStates
from app.states.movie import MovieAddStates

OWNER_ID = 7412083181
USER_ID = 555444333
BOT_TOKEN = "123456789:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"


class _FakeBotSession:
    def __init__(self, sent: list[dict[str, Any]]) -> None:
        self._sent = sent

    async def __call__(self, _bot: Bot, method: Any, timeout: int | None = None) -> Message:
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


def _make_update(user_id: int, text: str, update_id: int) -> Update:
    return Update(
        update_id=update_id,
        message=Message(
            message_id=update_id,
            date=datetime.now(UTC),
            chat=Chat(id=user_id, type="private"),
            from_user=User(id=user_id, is_bot=False, first_name="Tester"),
            text=text,
        ),
    )


def _kb_texts(reply_markup: Any) -> list[str]:
    if not isinstance(reply_markup, ReplyKeyboardMarkup):
        return []
    return [btn.text for row in reply_markup.keyboard for btn in row]


def _detach_all(root_router: Any) -> None:
    for child in list(root_router.sub_routers):
        child._parent_router = None
    root_router.sub_routers.clear()
    root_router._parent_router = None


async def _seed(db: Any, *, with_categories: bool = True) -> None:
    now = datetime.now(UTC)
    await db.admins.insert_one(
        {
            "id": 1,
            "telegram_id": OWNER_ID,
            "role": AdminRole.OWNER.value,
            "is_active": True,
            "created_at": now,
            "updated_at": now,
        }
    )
    if with_categories:
        await db.categories.insert_many(
            [
                {
                    "id": 1,
                    "name": "Malayalam Movies",
                    "slug": "malayalam-movies",
                    "is_active": True,
                    "display_order": 0,
                    "created_at": now,
                },
                {
                    "id": 2,
                    "name": "Malayalam Dubbed Movies",
                    "slug": "malayalam-dubbed",
                    "is_active": True,
                    "display_order": 1,
                    "created_at": now,
                },
            ]
        )


@pytest.fixture
async def bot_env(mongomock_db):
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

    async def send(user_id: int, text: str) -> list[dict[str, Any]]:
        sent.clear()
        uid = seq["n"]
        seq["n"] += 1
        await dp.feed_update(bot, _make_update(user_id, text, uid))
        return list(sent)

    async def state_and_data(user_id: int) -> tuple[str | None, dict[str, Any]]:
        key = StorageKey(bot_id=bot.id, chat_id=user_id, user_id=user_id)
        return await storage.get_state(key), await storage.get_data(key)

    async def set_data(user_id: int, data: dict[str, Any]) -> None:
        key = StorageKey(bot_id=bot.id, chat_id=user_id, user_id=user_id)
        await storage.set_data(key, data)

    try:
        yield mongomock_db, send, state_and_data, set_data
    finally:
        _detach_all(root)


def test_description_state_removed() -> None:
    assert not hasattr(MovieAddStates, "waiting_for_description")
    assert hasattr(MovieAddStates, "waiting_for_files")


@pytest.mark.asyncio
async def test_entry_flow_from_button_uses_year_button_and_reaches_upload(bot_env) -> None:
    db, send, state_and_data, _ = bot_env
    await _seed(db)

    # Start via button -> Step 1: Category
    replies = await send(OWNER_ID, "🎬 Add Movie")
    state, data = await state_and_data(OWNER_ID)
    assert state == MovieAddStates.waiting_for_category.state
    btns = _kb_texts(replies[-1]["reply_markup"])
    assert "📁 Malayalam Movies" in btns
    assert "❌ CANCEL" in btns

    # Select category -> Step 2: Year (always shows 2027..2023)
    replies = await send(OWNER_ID, "📁 Malayalam Movies")
    state, data = await state_and_data(OWNER_ID)
    assert state == MovieAddStates.waiting_for_year.state
    assert data["category_id"] == 1
    assert data["category_name"] == "Malayalam Movies"
    year_btns = _kb_texts(replies[-1]["reply_markup"])
    for yr in ("📅 2027", "📅 2026", "📅 2025", "📅 2024", "📅 2023"):
        assert yr in year_btns
    assert BTN_GO_BACK in year_btns
    assert "❌ CANCEL" in year_btns

    # Select year button -> Step 3: Movie Name
    replies = await send(OWNER_ID, "📅 2026")
    state, data = await state_and_data(OWNER_ID)
    assert state == MovieAddStates.waiting_for_title.state
    assert data["release_year"] == 2026
    title_btns = _kb_texts(replies[-1]["reply_markup"])
    assert BTN_GO_BACK in title_btns
    assert "❌ CANCEL" in title_btns

    # Enter movie name -> Step 4: Upload screen
    replies = await send(OWNER_ID, "Premalu")
    state, data = await state_and_data(OWNER_ID)
    assert state == MovieAddStates.waiting_for_files.state
    assert data["title"] == "Premalu"
    assert "Step 4/4: Upload" in (replies[-1]["text"] or "")
    upload_btns = _kb_texts(replies[-1]["reply_markup"])
    assert BTN_GO_BACK in upload_btns
    assert "❌ CANCEL" in upload_btns


@pytest.mark.asyncio
async def test_entry_flow_from_command_allows_typed_year_and_rejects_invalid(bot_env) -> None:
    db, send, state_and_data, _ = bot_env
    await _seed(db)

    await send(OWNER_ID, "/addmovie")
    state, _ = await state_and_data(OWNER_ID)
    assert state == MovieAddStates.waiting_for_category.state

    await send(OWNER_ID, "📁 Malayalam Dubbed Movies")
    state, _ = await state_and_data(OWNER_ID)
    assert state == MovieAddStates.waiting_for_year.state

    # Invalid years stay on waiting_for_year
    replies = await send(OWNER_ID, "1800")
    assert (await state_and_data(OWNER_ID))[0] == MovieAddStates.waiting_for_year.state
    assert "out of range" in (replies[-1]["text"] or "").lower()

    replies = await send(OWNER_ID, "notayear")
    assert (await state_and_data(OWNER_ID))[0] == MovieAddStates.waiting_for_year.state
    assert "invalid" in (replies[-1]["text"] or "").lower()

    # Typed valid year advances to Movie Name
    await send(OWNER_ID, "1998")
    state, data = await state_and_data(OWNER_ID)
    assert state == MovieAddStates.waiting_for_title.state
    assert data["release_year"] == 1998


@pytest.mark.asyncio
async def test_non_admin_blocked_and_no_categories_returns_dashboard(bot_env) -> None:
    db, send, state_and_data, _ = bot_env
    await _seed(db, with_categories=False)

    # Non-admin rejected
    replies = await send(USER_ID, "/addmovie")
    assert (await state_and_data(USER_ID))[0] is None
    assert any(r["text"] == UNAUTHORIZED_MESSAGE for r in replies)

    replies = await send(USER_ID, "🎬 Add Movie")
    assert (await state_and_data(USER_ID))[0] is None
    assert any(r["text"] == UNAUTHORIZED_MESSAGE for r in replies)

    # Admin with zero active categories returns to dashboard without entering FSM
    replies = await send(OWNER_ID, "🎬 Add Movie")
    assert (await state_and_data(OWNER_ID))[0] is None
    assert "no active categories" in (replies[-1]["text"] or "").lower()


@pytest.mark.asyncio
async def test_go_back_preserves_data_and_files_and_cancel_works_everywhere(bot_env) -> None:
    db, send, state_and_data, set_data = bot_env
    await _seed(db)

    await send(OWNER_ID, "🎬 Add Movie")
    await send(OWNER_ID, "📁 Malayalam Movies")
    await send(OWNER_ID, "📅 2025")
    await send(OWNER_ID, "Aavesham")

    # Simulate an uploaded file sitting in FSM
    _, cur = await state_and_data(OWNER_ID)
    cur["media_files"] = [{"media_type": "video", "telegram_file_id": "fid1", "label": "Part1.mkv"}]
    await set_data(OWNER_ID, cur)

    # Go Back: Upload -> Name (files preserved)
    await send(OWNER_ID, BTN_GO_BACK)
    state, data = await state_and_data(OWNER_ID)
    assert state == MovieAddStates.waiting_for_title.state
    assert data["title"] == "Aavesham"
    assert len(data["media_files"]) == 1

    # Go Back: Name -> Year (title & files preserved)
    await send(OWNER_ID, BTN_GO_BACK)
    state, data = await state_and_data(OWNER_ID)
    assert state == MovieAddStates.waiting_for_year.state
    assert data["release_year"] == 2025
    assert len(data["media_files"]) == 1

    # Go Back: Year -> Category (data preserved)
    await send(OWNER_ID, BTN_GO_BACK)
    state, data = await state_and_data(OWNER_ID)
    assert state == MovieAddStates.waiting_for_category.state
    assert data["category_id"] == 1
    assert len(data["media_files"]) == 1

    # Cancel works from every step
    for step_setup in (
        [],
        ["📁 Malayalam Movies"],
        ["📁 Malayalam Movies", "📅 2024"],
        ["📁 Malayalam Movies", "📅 2024", "Test"],
    ):
        await send(OWNER_ID, "🎬 Add Movie")
        for msg in step_setup:
            await send(OWNER_ID, msg)
        await send(OWNER_ID, "❌ CANCEL")
        assert (await state_and_data(OWNER_ID))[0] is None


@pytest.mark.asyncio
async def test_menu_buttons_and_commands_never_saved_as_title(bot_env) -> None:
    db, send, state_and_data, _ = bot_env
    await _seed(db)

    await send(OWNER_ID, "🎬 Add Movie")
    await send(OWNER_ID, "📁 Malayalam Movies")
    await send(OWNER_ID, "📅 2026")
    assert (await state_and_data(OWNER_ID))[0] == MovieAddStates.waiting_for_title.state

    # Reserved approval button rejected in title step
    replies = await send(OWNER_ID, "✅ Confirm Existing Movie")
    state, data = await state_and_data(OWNER_ID)
    assert state == MovieAddStates.waiting_for_title.state
    assert "title" not in data
    assert "menu button" in (replies[-1]["text"] or "").lower()

    # Slash command cancels flow and never saves as title
    await send(OWNER_ID, "/admin")
    state, data = await state_and_data(OWNER_ID)
    assert state is None
    assert data.get("title") != "/admin"

    # Main menu button cancels flow and opens year browsing
    await send(OWNER_ID, "🎬 Add Movie")
    await send(OWNER_ID, "📁 Malayalam Movies")
    await send(OWNER_ID, "📅 2026")
    await send(OWNER_ID, BTN_MALAYALAM_LATEST)
    state, data = await state_and_data(OWNER_ID)
    assert state == CatalogueStates.BROWSING_YEAR.state
    assert data.get("title") != BTN_MALAYALAM_LATEST
