"""Tests for SimpleEventIsolation middleware logging, expired year reply, and non-admin state preservation."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage, SimpleEventIsolation
from aiogram.types import Chat, Message, ReplyKeyboardMarkup, Update, User
from mongomock_motor import AsyncMongoMockClient

import bot as bot_module
from app.database import connection as db_connection
from app.handlers import setup_routers
from app.keyboards.navigation import BTN_MALAYALAM_DUBBED, BTN_MALAYALAM_LATEST
from app.services import admin_service, catalogue_service, subscription_service
from app.states.catalogue import CatalogueStates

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
            chat=Chat(id=getattr(method, "chat_id", 1), type="private"),
            text=getattr(method, "text", "ok"),
        )

    async def close(self) -> None:
        return None


def _make_update(user_id: int, text: str, update_id: int) -> Update:
    return Update(
        update_id=update_id,
        message=Message(
            message_id=update_id,
            date=datetime.now(timezone.utc),
            chat=Chat(id=user_id, type="private"),
            from_user=User(id=user_id, is_bot=False, first_name="User"),
            text=text,
        ),
    )


def _detach_all(root_router: Any) -> None:
    for child in list(root_router.sub_routers):
        child._parent_router = None
    root_router.sub_routers.clear()
    root_router._parent_router = None


@pytest.mark.asyncio
async def test_state_transition_logging_middleware_logs_all_fields(caplog) -> None:
    storage = MemoryStorage()
    dp = Dispatcher(storage=storage, events_isolation=SimpleEventIsolation())
    dp.message.middleware(bot_module.StateTransitionLoggingMiddleware())
    sent: list[dict[str, Any]] = []
    bot = Bot(
        token=BOT_TOKEN,
        session=_FakeBotSession(sent),  # type: ignore[arg-type]
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )

    @dp.message()
    async def sample_handler(message: Message, state) -> None:
        await state.set_state(CatalogueStates.BROWSING_YEAR)
        await message.answer("ok")

    with caplog.at_level(logging.INFO, logger="fsm_trace"):
        await dp.feed_update(bot, _make_update(42, "🎬 Malayalam Latest Movies", 1))

    records = [r.getMessage() for r in caplog.records if "FSM_TRACE" in r.getMessage()]
    assert len(records) == 1
    line = records[0]
    assert "user_id=42" in line
    assert "old_state=None" in line
    assert "new_state=CatalogueStates:BROWSING_YEAR" in line
    assert "handler=sample_handler" in line
    assert "Malayalam Latest Movies" in line


@pytest.mark.asyncio
@pytest.mark.parametrize("start_state", [None, CatalogueStates.MAIN_MENU])
async def test_year_button_without_browsing_state_replies_once_with_main_menu(start_state) -> None:
    mock_client = AsyncMongoMockClient()
    mock_db = mock_client["test_expired_year"]
    old_client, old_db = db_connection._client, db_connection._database
    db_connection._client, db_connection._database = mock_client, mock_db
    catalogue_service.clear_catalogue_cache()
    admin_service.invalidate_menu_admin_cache()
    subscription_service.invalidate_fsub_config_cache()

    sent: list[dict[str, Any]] = []
    bot = Bot(
        token=BOT_TOKEN,
        session=_FakeBotSession(sent),  # type: ignore[arg-type]
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=MemoryStorage(), events_isolation=SimpleEventIsolation())
    root = setup_routers()
    dp.include_router(root)

    try:
        uid = 5001
        ctx = dp.fsm.get_context(bot=bot, chat_id=uid, user_id=uid)
        await ctx.set_state(start_state)
        await dp.feed_update(bot, _make_update(uid, "📅 2026", 1))

        assert len(sent) == 1
        assert sent[0]["text"] == "That menu expired, please choose a category again."
        assert isinstance(sent[0]["reply_markup"], ReplyKeyboardMarkup)
        btns = [b.text for row in sent[0]["reply_markup"].keyboard for b in row]
        assert BTN_MALAYALAM_LATEST in btns
        assert BTN_MALAYALAM_DUBBED in btns
    finally:
        _detach_all(root)
        db_connection._client, db_connection._database = old_client, old_db


@pytest.mark.asyncio
async def test_non_admin_sending_admin_does_not_clear_browsing_state() -> None:
    mock_client = AsyncMongoMockClient()
    mock_db = mock_client["test_non_admin_clear"]
    old_client, old_db = db_connection._client, db_connection._database
    db_connection._client, db_connection._database = mock_client, mock_db
    catalogue_service.clear_catalogue_cache()
    admin_service.invalidate_menu_admin_cache()
    subscription_service.invalidate_fsub_config_cache()

    sent: list[dict[str, Any]] = []
    bot = Bot(
        token=BOT_TOKEN,
        session=_FakeBotSession(sent),  # type: ignore[arg-type]
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=MemoryStorage(), events_isolation=SimpleEventIsolation())
    root = setup_routers()
    dp.include_router(root)

    try:
        uid = 5002
        ctx = dp.fsm.get_context(bot=bot, chat_id=uid, user_id=uid)
        await ctx.set_state(CatalogueStates.BROWSING_YEAR)
        await ctx.set_data({"category_id": 1, "displayed_years": {"📅 2026": 2026}})

        await dp.feed_update(bot, _make_update(uid, "/admin", 1))

        assert await ctx.get_state() == CatalogueStates.BROWSING_YEAR.state
        data = await ctx.get_data()
        assert data["category_id"] == 1
        assert data["displayed_years"] == {"📅 2026": 2026}
    finally:
        _detach_all(root)
        db_connection._client, db_connection._database = old_client, old_db
