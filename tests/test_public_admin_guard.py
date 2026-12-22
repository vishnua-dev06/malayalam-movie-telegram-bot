"""Tests verifying admin buttons/commands are rejected in public mode and work in single mode."""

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
    BTN_ADD_MOVIE,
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
        self._sent.append({
            "method": type(method).__name__,
            "text": getattr(method, "text", None),
            "reply_markup": getattr(method, "reply_markup", None),
        })
        return Message(
            message_id=len(self._sent),
            date=datetime.now(timezone.utc),
            chat=Chat(id=getattr(method, "chat_id", OWNER_ID), type="private"),
            text=getattr(method, "text", "ok"),
        )

    async def close(self) -> None:
        return None


def _keyboard_texts(reply_markup: Any) -> list[str]:
    assert isinstance(reply_markup, ReplyKeyboardMarkup)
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


async def _setup_env(router_factory):
    mock_client = AsyncMongoMockClient()
    mock_db = mock_client["test_public_admin_guard"]

    old_client = db_connection._client
    old_db = db_connection._database
    db_connection._client = mock_client
    db_connection._database = mock_db

    catalogue_service.clear_catalogue_cache()
    admin_service.invalidate_menu_admin_cache()
    subscription_service.invalidate_fsub_config_cache()

    now = datetime.now(timezone.utc)
    await db_connection.get_database().categories.insert_one({
        "id": 1,
        "name": "Malayalam Movies",
        "slug": "malayalam-movies",
        "is_active": True,
        "display_order": 0,
        "created_at": now,
    })
    await db_connection.get_database().movies.insert_one({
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
    await db_connection.get_database().admins.insert_one({
        "id": 1,
        "telegram_id": OWNER_ID,
        "role": AdminRole.OWNER.value,
        "is_active": True,
        "created_at": now,
        "updated_at": now,
    })

    sent: list[dict[str, Any]] = []
    bot = Bot(
        token=BOT_TOKEN,
        session=_FakeBotSession(sent),  # type: ignore[arg-type]
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    setattr(bot, "_public_clone", router_factory is setup_public_routers)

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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "start_state,admin_input",
    [
        (None, BTN_ADD_MOVIE),
        (CatalogueStates.MAIN_MENU, BTN_ADD_MOVIE),
        (CatalogueStates.BROWSING_YEAR, BTN_ADD_MOVIE),
        (CatalogueStates.BROWSING_MOVIES, BTN_ADD_MOVIE),
        (CatalogueStates.HOW_TO_DOWNLOAD, BTN_ADD_MOVIE),
        (CatalogueStates.BROWSING_YEAR, "/admin"),
        (CatalogueStates.BROWSING_MOVIES, "/addmovie"),
        (CatalogueStates.MAIN_MENU, "🔐 Admin Panel"),
        (CatalogueStates.BROWSING_YEAR, "✏️ Edit Movie"),
        (CatalogueStates.BROWSING_MOVIES, "🗑 Delete Movie"),
    ],
)
async def test_public_mode_rejects_admin_buttons_and_commands_once_and_resets_to_main_menu(
    start_state, admin_input: str
) -> None:
    dp, bot, storage, key, sent, restore = await _setup_env(setup_public_routers)
    try:
        await storage.set_state(key, start_state.state if start_state else None)
        await storage.set_data(key, {"category_id": 1, "year": 2026})
        sent.clear()

        await dp.feed_update(bot, _make_update(OWNER_ID, admin_input, 1))

        assert len(sent) == 1
        assert sent[0]["text"] == "This option is not available in this bot."
        btns = _keyboard_texts(sent[0]["reply_markup"])
        assert BTN_MALAYALAM_LATEST in btns
        assert BTN_MALAYALAM_DUBBED in btns
        assert "🔐 Admin Panel" not in btns
        assert await storage.get_state(key) == CatalogueStates.MAIN_MENU.state
        assert (await storage.get_data(key))["category_id"] is None
    finally:
        restore()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "start_state",
    [
        None,
        CatalogueStates.MAIN_MENU,
        CatalogueStates.BROWSING_YEAR,
        CatalogueStates.BROWSING_MOVIES,
        CatalogueStates.HOW_TO_DOWNLOAD,
    ],
)
async def test_single_mode_add_movie_opens_title_step_from_every_user_screen(start_state) -> None:
    dp, bot, storage, key, sent, restore = await _setup_env(setup_routers)
    try:
        await storage.set_state(key, start_state.state if start_state else None)
        await storage.set_data(key, {"category_id": 1, "year": 2026})
        sent.clear()

        await dp.feed_update(bot, _make_update(OWNER_ID, BTN_ADD_MOVIE, 1))

        assert await storage.get_state(key) == MovieAddStates.waiting_for_category.state
        assert len(sent) == 1
        assert "Step 1/4: Category" in (sent[0]["text"] or "")
        assert "❌ CANCEL" in _keyboard_texts(sent[0]["reply_markup"])
    finally:
        restore()
