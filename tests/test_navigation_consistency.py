"""Tests for consistent navigation labels, single bottom nav row, and single-reply warnings."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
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
from app.handlers import setup_routers
from app.keyboards.admin_menu import (
    get_admin_detail_keyboard,
    get_admin_list_keyboard,
    get_admin_management_keyboard,
    get_admin_request_detail_keyboard,
    get_admin_request_list_keyboard,
    get_audit_logs_keyboard,
    get_back_to_dashboard_keyboard,
    get_movie_delete_confirm_keyboard,
    get_movie_delete_success_keyboard,
    get_movie_management_keyboard,
    get_pending_group_selection_keyboard,
    get_reject_confirmation_keyboard,
)
from app.keyboards.movie_list import get_movie_list_keyboard
from app.keyboards.movie_request import (
    get_request_cancel_keyboard,
    get_request_details_keyboard,
    get_request_language_keyboard,
    get_request_year_keyboard,
)
from app.keyboards.navigation import BTN_GO_BACK, BTN_MAIN_MENU
from app.keyboards.year_menu import get_year_keyboard
from app.services import admin_service, catalogue_service, subscription_service
from app.services.catalogue_service import PaginationResult
from app.services.mongo_fsm_storage import MongoFSMStorage
from app.states.catalogue import CatalogueStates
from app.states.movie_request import MovieRequestStates

USER_ID = 777111222
BOT_TOKEN = "123456789:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"


def _rows(kb: ReplyKeyboardMarkup) -> list[list[str]]:
    return [[btn.text for btn in row] for row in kb.keyboard]


def test_user_keyboards_have_single_bottom_nav_row() -> None:
    year_rows = _rows(get_year_keyboard([2026, 2025, 2024], "malayalam-movies"))
    assert year_rows[-1] == [BTN_GO_BACK, BTN_MAIN_MENU]
    assert sum(1 for r in year_rows if BTN_GO_BACK in r or BTN_MAIN_MENU in r) == 1

    movie = SimpleNamespace(id=1, title="Premalu", release_year=2026)
    pag = PaginationResult(items=[movie], total_count=1, page=1, page_size=10, total_pages=1)
    movie_rows = _rows(get_movie_list_keyboard(pag, "malayalam-movies", 2026))
    assert movie_rows[-1] == [BTN_GO_BACK, BTN_MAIN_MENU]
    assert sum(1 for r in movie_rows if BTN_GO_BACK in r or BTN_MAIN_MENU in r) == 1

    for kb in (
        get_request_cancel_keyboard(),
        get_request_year_keyboard(),
        get_request_language_keyboard(),
        get_request_details_keyboard(),
    ):
        r = _rows(kb)
        assert r[-1] == [BTN_GO_BACK, BTN_MAIN_MENU]
        assert sum(1 for row in r if BTN_GO_BACK in row or BTN_MAIN_MENU in row) == 1


def test_admin_keyboards_use_go_back_and_admin_dashboard() -> None:
    adm = SimpleNamespace(id=1, telegram_id=123, role=AdminRole.ADMIN.value, is_active=True)
    for kb in (
        get_movie_management_keyboard(),
        get_admin_management_keyboard(),
        get_admin_list_keyboard([adm]),
        get_admin_detail_keyboard(adm, viewer_is_owner=True),
        get_back_to_dashboard_keyboard(),
        get_audit_logs_keyboard(has_prev=True, has_next=True),
        get_pending_group_selection_keyboard(["Group 1"]),
        get_admin_request_list_keyboard(["Req 1"]),
        get_admin_request_detail_keyboard(),
    ):
        assert _rows(kb)[-1] == ["⬅️ Go Back", "🏠 Admin Dashboard"]

    assert _rows(get_movie_delete_confirm_keyboard())[-1] == ["⬅️ Go Back", "❌ CANCEL"]
    assert _rows(get_movie_delete_success_keyboard())[-1] == ["🏠 Admin Dashboard"]
    assert _rows(get_reject_confirmation_keyboard())[-1] == ["❌ Confirm Rejection", "⬅️ Go Back"]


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
            date=datetime.now(timezone.utc),
            chat=Chat(id=getattr(method, "chat_id", USER_ID), type="private"),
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
async def test_invalid_year_and_movie_send_single_merged_reply_and_go_back_levels(monkeypatch) -> None:
    client = AsyncMongoMockClient()
    db = client["nav_consistency_test"]
    now = datetime.now(timezone.utc)
    await db.categories.insert_one(
        {
            "id": 1,
            "name": "Malayalam Movies",
            "slug": "malayalam-movies",
            "description": "Original",
            "is_active": True,
            "display_order": 0,
            "created_at": now,
        }
    )
    await db.movies.insert_one(
        {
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
        }
    )

    monkeypatch.setattr(db_connection, "_client", client)
    monkeypatch.setattr(db_connection, "_database", db)
    admin_service.invalidate_menu_admin_cache()
    catalogue_service.clear_catalogue_cache()
    subscription_service.invalidate_fsub_config_cache()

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
    key = StorageKey(bot_id=bot.id, chat_id=USER_ID, user_id=USER_ID)

    try:
        # Enter Latest Movies -> years screen
        sent.clear()
        await dp.feed_update(bot, _make_update(USER_ID, "🎬 Malayalam Latest Movies", 1))
        assert await storage.get_state(key) == CatalogueStates.BROWSING_YEAR.state

        # Invalid year -> EXACTLY ONE merged reply with warning + year list
        sent.clear()
        await dp.feed_update(bot, _make_update(USER_ID, "not-a-year", 2))
        assert len(sent) == 1
        assert "valid year" in (sent[0]["text"] or "").lower()
        assert "select a release year" in (sent[0]["text"] or "").lower()
        assert _rows(sent[0]["reply_markup"])[-1] == [BTN_GO_BACK, BTN_MAIN_MENU]

        # Select 2026 -> movies screen
        sent.clear()
        await dp.feed_update(bot, _make_update(USER_ID, "📅 2026", 3))
        assert await storage.get_state(key) == CatalogueStates.BROWSING_MOVIES.state

        # Invalid movie -> EXACTLY ONE merged reply with warning + movie list
        sent.clear()
        await dp.feed_update(bot, _make_update(USER_ID, "not-a-movie", 4))
        assert len(sent) == 1
        assert "select a movie" in (sent[0]["text"] or "").lower()
        assert "premalu" in str(_rows(sent[0]["reply_markup"])).lower()

        # Go Back: movies -> years
        sent.clear()
        await dp.feed_update(bot, _make_update(USER_ID, BTN_GO_BACK, 5))
        assert await storage.get_state(key) == CatalogueStates.BROWSING_YEAR.state

        # Go Back: years -> main menu
        sent.clear()
        await dp.feed_update(bot, _make_update(USER_ID, BTN_GO_BACK, 6))
        assert await storage.get_state(key) == CatalogueStates.MAIN_MENU.state

        # Old label "🔙 BACK" still accepted in MovieRequestStates
        await storage.set_state(key, MovieRequestStates.waiting_for_title)
        sent.clear()
        await dp.feed_update(bot, _make_update(USER_ID, "🔙 BACK", 7))
        assert await storage.get_state(key) == CatalogueStates.MAIN_MENU.state
    finally:
        _detach_all(root)
        admin_service.invalidate_menu_admin_cache()
        catalogue_service.clear_catalogue_cache()
        subscription_service.invalidate_fsub_config_cache()
