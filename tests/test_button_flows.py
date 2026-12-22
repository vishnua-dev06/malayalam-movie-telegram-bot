"""End-to-end button flow tests using mongomock-motor and MongoFSMStorage.

Feeds real aiogram Update objects through a Dispatcher backed by
MongoFSMStorage, once with setup_routers() and once with setup_public_routers().
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.base import StorageKey
from aiogram.types import Chat, Message, ReplyKeyboardMarkup, Update, User
from mongomock_motor import AsyncMongoMockClient

from app.core.constants import AdminRole
from app.database import connection as db_connection
from app.handlers import setup_public_routers, setup_routers
from app.keyboards.navigation import (
    BTN_GO_BACK,
    BTN_MAIN_MENU,
    BTN_MALAYALAM_DUBBED,
    BTN_MALAYALAM_LATEST,
)
from app.services import admin_service, catalogue_service, subscription_service
from app.services.mongo_fsm_storage import MongoFSMStorage
from app.states.catalogue import CatalogueStates
from app.states.movie import MovieAddStates

OWNER_ID = 7412083181
BOT_TOKEN = "123456789:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"


class _FakeBotSession:
    def __init__(self, sent: list[dict[str, Any]]) -> None:
        self._sent = sent

    async def __call__(self, _bot: Bot, method: Any, timeout: int | None = None) -> Message:
        entry = {
            "method": type(method).__name__,
            "text": getattr(method, "text", None),
            "reply_markup": getattr(method, "reply_markup", None),
        }
        self._sent.append(entry)
        return Message(
            message_id=len(self._sent),
            date=datetime.now(timezone.utc),
            chat=Chat(id=getattr(method, "chat_id", OWNER_ID), type="private"),
            text=getattr(method, "text", "ok"),
        )

    async def close(self) -> None:
        return None


def _keyboard_texts(reply_markup: Any) -> list[str]:
    assert isinstance(reply_markup, ReplyKeyboardMarkup), (
        f"Expected ReplyKeyboardMarkup, got {type(reply_markup).__name__}"
    )
    return [btn.text for row in reply_markup.keyboard for btn in row]


def _make_update(user_id: int, text: str, update_id: int) -> Update:
    return Update(
        update_id=update_id,
        message=Message(
            message_id=update_id,
            date=datetime.now(timezone.utc),
            chat=Chat(id=user_id, type="private"),
            from_user=User(id=user_id, is_bot=False, first_name="Owner"),
            text=text,
        ),
    )


def _detach_all(root_router: Any) -> None:
    for child in list(root_router.sub_routers):
        child._parent_router = None
    root_router.sub_routers.clear()
    root_router._parent_router = None


async def _seed_db(db: Any) -> None:
    now = datetime.now(timezone.utc)
    await db.categories.insert_many([
        {
            "id": 1,
            "name": "Malayalam Movies",
            "slug": "malayalam-movies",
            "description": "Original Malayalam releases",
            "is_active": True,
            "display_order": 0,
            "created_at": now,
        },
        {
            "id": 2,
            "name": "Malayalam Dubbed Movies",
            "slug": "malayalam-dubbed",
            "description": "Movies dubbed into Malayalam",
            "is_active": True,
            "display_order": 1,
            "created_at": now,
        },
    ])
    await db.movies.insert_one({
        "id": 101,
        "title": "Premalu",
        "release_year": 2026,
        "category_id": 1,
        "is_active": True,
        "is_latest": True,
        "is_featured": False,
        "display_order": 0,
        "created_at": now,
        "updated_at": now,
    })
    await db.admins.insert_one({
        "id": 1,
        "telegram_id": OWNER_ID,
        "role": AdminRole.OWNER.value,
        "is_active": True,
        "created_at": now,
        "updated_at": now,
    })
    await db.settings.insert_many([
        {"id": 1, "key": "catalogue_page_size", "value": "20", "created_at": now, "updated_at": now},
        {"id": 2, "key": "movies_per_row", "value": "2", "created_at": now, "updated_at": now},
    ])


async def _setup_env(router_factory):
    mock_client = AsyncMongoMockClient()
    mock_db = mock_client["test_button_flows"]

    old_client = db_connection._client
    old_db = db_connection._database
    db_connection._client = mock_client
    db_connection._database = mock_db

    catalogue_service.clear_catalogue_cache()
    admin_service.invalidate_menu_admin_cache()
    subscription_service.invalidate_fsub_config_cache()

    await _seed_db(mock_db)

    sent: list[dict[str, Any]] = []
    bot = Bot(
        token=BOT_TOKEN,
        session=_FakeBotSession(sent),  # type: ignore[arg-type]
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    is_public = router_factory is setup_public_routers
    setattr(bot, "_public_clone", is_public)

    storage = MongoFSMStorage()
    dp = Dispatcher(storage=storage)
    root = router_factory()
    dp.include_router(root)

    key = StorageKey(bot_id=bot.id, chat_id=OWNER_ID, user_id=OWNER_ID)

    def restore() -> None:
        _detach_all(root)
        db_connection._client = old_client
        db_connection._database = old_db
        catalogue_service.clear_catalogue_cache()
        admin_service.invalidate_menu_admin_cache()
        subscription_service.invalidate_fsub_config_cache()

    return dp, bot, storage, key, sent, restore


ROUTER_MODES = [
    pytest.param(setup_routers, id="setup_routers"),
    pytest.param(setup_public_routers, id="setup_public_routers"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("router_factory", ROUTER_MODES)
async def test_1_latest_movies_to_year_to_movie_list(router_factory) -> None:
    dp, bot, storage, key, sent, restore = await _setup_env(router_factory)
    try:
        # Press Latest Movies
        await dp.feed_update(bot, _make_update(OWNER_ID, BTN_MALAYALAM_LATEST, 1))
        assert await storage.get_state(key) == CatalogueStates.BROWSING_YEAR.state
        last = sent[-1]
        assert "Malayalam Movies" in (last["text"] or "")
        assert "year" in (last["text"] or "").lower()
        rows = [[btn.text for btn in row] for row in last["reply_markup"].keyboard]
        assert rows[-1] == [BTN_GO_BACK, BTN_MAIN_MENU]
        assert sum(1 for r in rows if BTN_GO_BACK in r or BTN_MAIN_MENU in r) == 1
        btns = _keyboard_texts(last["reply_markup"])
        assert "📅 2026" in btns

        # Press "📅 2026"
        await dp.feed_update(bot, _make_update(OWNER_ID, "📅 2026", 2))
        assert await storage.get_state(key) == CatalogueStates.BROWSING_MOVIES.state
        last = sent[-1]
        assert "2026" in (last["text"] or "")
        rows = [[btn.text for btn in row] for row in last["reply_markup"].keyboard]
        assert rows[-1] == [BTN_GO_BACK, BTN_MAIN_MENU]
        assert sum(1 for r in rows if BTN_GO_BACK in r or BTN_MAIN_MENU in r) == 1
        btns = _keyboard_texts(last["reply_markup"])
        assert "🎬 Premalu (2026)" in btns
    finally:
        restore()


@pytest.mark.asyncio
@pytest.mark.parametrize("router_factory", ROUTER_MODES)
async def test_2_on_year_screen_press_add_movie(router_factory) -> None:
    dp, bot, storage, key, sent, restore = await _setup_env(router_factory)
    try:
        await dp.feed_update(bot, _make_update(OWNER_ID, BTN_MALAYALAM_LATEST, 1))
        assert await storage.get_state(key) == CatalogueStates.BROWSING_YEAR.state

        await dp.feed_update(bot, _make_update(OWNER_ID, "🎬 Add Movie", 2))
        state = await storage.get_state(key)
        last = sent[-1]
        btns = _keyboard_texts(last["reply_markup"])

        if router_factory is setup_public_routers:
            assert state == CatalogueStates.MAIN_MENU.state
            assert last["text"] == "This option is not available in this bot."
            assert BTN_MALAYALAM_LATEST in btns
            assert BTN_MALAYALAM_DUBBED in btns
        else:
            assert state == MovieAddStates.waiting_for_category.state, (
                f"state={state!r}, reply={last['text']!r}, btns={btns!r}"
            )
            assert "Step 1/4: Category" in (last["text"] or "")
            assert "❌ CANCEL" in btns
    finally:
        restore()


@pytest.mark.asyncio
@pytest.mark.parametrize("router_factory", ROUTER_MODES)
async def test_3_during_add_movie_send_admin_and_latest_movies(router_factory) -> None:
    dp, bot, storage, key, sent, restore = await _setup_env(router_factory)
    try:
        await dp.feed_update(bot, _make_update(OWNER_ID, "🎬 Add Movie", 1))
        state_after_start = await storage.get_state(key)
        last_start = sent[-1]
        btns_start = _keyboard_texts(last_start["reply_markup"])
        if router_factory is setup_public_routers:
            assert state_after_start == CatalogueStates.MAIN_MENU.state
            assert last_start["text"] == "This option is not available in this bot."
            assert BTN_MALAYALAM_LATEST in btns_start
            return

        assert state_after_start == MovieAddStates.waiting_for_category.state, (
            f"Add Movie failed to enter waiting_for_category: state={state_after_start!r}, "
            f"reply={last_start['text']!r}, btns={btns_start!r}"
        )
        assert "Step 1/4: Category" in (last_start["text"] or "")
        assert "❌ CANCEL" in btns_start

        # Send "/admin" while in Add Movie -> cancels flow and opens Admin Control Panel
        await dp.feed_update(bot, _make_update(OWNER_ID, "/admin", 2))
        state_after_admin = await storage.get_state(key)
        data_after_admin = await storage.get_data(key)
        last_admin = sent[-1]
        btns_admin = _keyboard_texts(last_admin["reply_markup"])
        assert data_after_admin.get("title") != "/admin"
        assert state_after_admin is None
        assert "Admin Control Panel" in (last_admin["text"] or "")
        assert "🎬 Add Movie" in btns_admin

        # Re-enter Add Movie, then send "🎬 Malayalam Latest Movies" -> cancels and opens year screen
        await dp.feed_update(bot, _make_update(OWNER_ID, "🎬 Add Movie", 3))
        assert await storage.get_state(key) == MovieAddStates.waiting_for_category.state

        await dp.feed_update(bot, _make_update(OWNER_ID, BTN_MALAYALAM_LATEST, 4))
        state_after_latest = await storage.get_state(key)
        data_after_latest = await storage.get_data(key)
        last_latest = sent[-1]
        btns_latest = _keyboard_texts(last_latest["reply_markup"])
        assert data_after_latest.get("title") != BTN_MALAYALAM_LATEST
        assert data_after_latest.get("description") != BTN_MALAYALAM_LATEST
        assert state_after_latest == CatalogueStates.BROWSING_YEAR.state
        assert "📅 2026" in btns_latest
    finally:
        restore()


@pytest.mark.asyncio
@pytest.mark.parametrize("router_factory", ROUTER_MODES)
async def test_4_on_year_screen_press_go_back_and_main_menu(router_factory) -> None:
    dp, bot, storage, key, sent, restore = await _setup_env(router_factory)
    try:
        # Year screen -> Go Back
        await dp.feed_update(bot, _make_update(OWNER_ID, BTN_MALAYALAM_LATEST, 1))
        assert await storage.get_state(key) == CatalogueStates.BROWSING_YEAR.state

        await dp.feed_update(bot, _make_update(OWNER_ID, BTN_GO_BACK, 2))
        assert await storage.get_state(key) == CatalogueStates.MAIN_MENU.state
        last = sent[-1]
        assert "Main Menu" in (last["text"] or "")
        btns = _keyboard_texts(last["reply_markup"])
        assert BTN_MALAYALAM_LATEST in btns
        assert BTN_MALAYALAM_DUBBED in btns

        # Year screen -> Main Menu
        await dp.feed_update(bot, _make_update(OWNER_ID, BTN_MALAYALAM_LATEST, 3))
        assert await storage.get_state(key) == CatalogueStates.BROWSING_YEAR.state

        await dp.feed_update(bot, _make_update(OWNER_ID, BTN_MAIN_MENU, 4))
        assert await storage.get_state(key) == CatalogueStates.MAIN_MENU.state
        last = sent[-1]
        assert "Main Menu" in (last["text"] or "")
        btns = _keyboard_texts(last["reply_markup"])
        assert BTN_MALAYALAM_LATEST in btns
        assert BTN_MALAYALAM_DUBBED in btns
    finally:
        restore()
