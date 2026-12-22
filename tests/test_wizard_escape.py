"""Regression tests for wizard escape handling across all 5 multi-step flows.

Covers Add Movie, Edit Movie, Delete Movie, Movie Request, and Pending Approval:
- Slash commands (e.g. /admin, /start, /unknowncmd) cancel the flow and open
  the target screen instead of being saved as movie/request data.
- Main Menu / Admin Dashboard buttons cancel the flow and open that screen.
- /cancel, CANCEL, Skip, and Confirm buttons keep working normally.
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
from app.keyboards.movie_request import BTN_REQ_SKIP
from app.keyboards.navigation import (
    BTN_ADMIN_DASHBOARD,
    BTN_MAIN_MENU,
    BTN_MALAYALAM_DUBBED,
    BTN_MALAYALAM_LATEST,
)
from app.services import admin_service, catalogue_service, subscription_service
from app.services.mongo_fsm_storage import MongoFSMStorage
from app.states.catalogue import CatalogueStates
from app.states.movie import MovieAddStates, MovieDeleteStates, MovieEditStates
from app.states.movie_request import MovieRequestStates
from app.states.pending_upload import PendingApprovalStates

OWNER_ID = 7412083181
USER_ID = 888999000
BOT_TOKEN = "123456789:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"


class _FakeBotSession:
    def __init__(self, sent: list[dict[str, Any]]) -> None:
        self._sent = sent

    async def __call__(
        self, _bot: Bot, method: Any, timeout: int | None = None
    ) -> Message:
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


def _make_update(user_id: int, text: str, update_id: int) -> Update:
    return Update(
        update_id=update_id,
        message=Message(
            message_id=update_id,
            date=datetime.now(timezone.utc),
            chat=Chat(id=user_id, type="private"),
            from_user=User(id=user_id, is_bot=False, first_name="Tester"),
            text=text,
        ),
    )


def _detach_all(root_router: Any) -> None:
    for child in list(root_router.sub_routers):
        child._parent_router = None
    root_router.sub_routers.clear()
    root_router._parent_router = None


def _kb_texts(reply_markup: Any) -> list[str]:
    if not isinstance(reply_markup, ReplyKeyboardMarkup):
        return []
    return [btn.text for row in reply_markup.keyboard for btn in row]


async def _seed_db(db: Any) -> None:
    now = datetime.now(timezone.utc)
    await db.categories.insert_many(
        [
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
        ]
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


@pytest.fixture
async def harness(monkeypatch):
    async def _build(public_mode: bool = False):
        client = AsyncMongoMockClient()
        db = client["wizard_escape_test"]
        await _seed_db(db)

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
        setattr(bot, "_public_clone", public_mode)
        storage = MongoFSMStorage()
        dp = Dispatcher(storage=storage)
        root = setup_public_routers() if public_mode else setup_routers()
        dp.include_router(root)

        state_holder = {"uid": 1}

        async def send(user_id: int, text: str) -> list[dict[str, Any]]:
            sent.clear()
            uid = state_holder["uid"]
            state_holder["uid"] += 1
            await dp.feed_update(bot, _make_update(user_id, text, uid))
            return list(sent)

        async def get_state_and_data(user_id: int) -> tuple[str | None, dict[str, Any]]:
            key = StorageKey(bot_id=bot.id, chat_id=user_id, user_id=user_id)
            return await storage.get_state(key), await storage.get_data(key)

        async def set_state_and_data(
            user_id: int, state: Any, data: dict[str, Any] | None = None
        ) -> None:
            key = StorageKey(bot_id=bot.id, chat_id=user_id, user_id=user_id)
            await storage.set_state(key, state)
            if data is not None:
                await storage.set_data(key, data)

        return send, get_state_and_data, set_state_and_data, root

    created_roots: list[Any] = []

    async def _factory(public_mode: bool = False):
        res = await _build(public_mode=public_mode)
        created_roots.append(res[3])
        return res[:3]

    try:
        yield _factory
    finally:
        for root in created_roots:
            _detach_all(root)
        admin_service.invalidate_menu_admin_cache()
        catalogue_service.clear_catalogue_cache()
        subscription_service.invalidate_fsub_config_cache()


# ------------------------------------------------------------------------------
# 1. Add Movie Flow
# ------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_add_movie_admin_command_in_description_cancels_and_opens_admin(harness):
    send, get_sd, set_sd = await harness()
    await set_sd(OWNER_ID, MovieAddStates.waiting_for_description, {"title": "Test Film", "links": []})

    replies = await send(OWNER_ID, "/admin")
    state, data = await get_sd(OWNER_ID)

    assert state is None
    assert "description" not in data
    assert any("Admin Control Panel" in (r["text"] or "") for r in replies)


@pytest.mark.asyncio
async def test_add_movie_main_menu_category_button_cancels_and_opens_years(harness):
    send, get_sd, set_sd = await harness()
    await set_sd(OWNER_ID, MovieAddStates.waiting_for_title, {"links": []})

    replies = await send(OWNER_ID, BTN_MALAYALAM_LATEST)
    state, data = await get_sd(OWNER_ID)

    assert state == CatalogueStates.BROWSING_YEAR.state
    assert "title" not in data
    assert any("2026" in b for r in replies for b in _kb_texts(r["reply_markup"]))


@pytest.mark.asyncio
async def test_add_movie_skip_and_cancel_still_work(harness):
    send, get_sd, set_sd = await harness()
    await set_sd(OWNER_ID, MovieAddStates.waiting_for_description, {"title": "Test Film", "links": []})

    replies = await send(OWNER_ID, "⏭ Skip Description")
    state, data = await get_sd(OWNER_ID)
    assert state == MovieAddStates.waiting_for_year.state
    assert data.get("description") is None
    assert any("Release Year" in (r["text"] or "") for r in replies)

    replies = await send(OWNER_ID, "/cancel")
    state, _ = await get_sd(OWNER_ID)
    assert state is None
    assert any("Add Movie Cancelled" in (r["text"] or "") for r in replies)

    await set_sd(OWNER_ID, MovieAddStates.waiting_for_title, {"links": []})
    replies = await send(OWNER_ID, "❌ CANCEL")
    state, _ = await get_sd(OWNER_ID)
    assert state is None
    assert any("Add Movie Cancelled" in (r["text"] or "") for r in replies)


# ------------------------------------------------------------------------------
# 2. Edit Movie Flow
# ------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_edit_movie_slash_command_and_main_menu_escape(harness):
    send, get_sd, set_sd = await harness()
    await set_sd(OWNER_ID, MovieEditStates.editing_title, {"movie_id": 101, "title": "Premalu"})

    replies = await send(OWNER_ID, "/admin")
    state, data = await get_sd(OWNER_ID)
    assert state is None
    assert "movie_id" not in data
    assert any("Admin Control Panel" in (r["text"] or "") for r in replies)

    await set_sd(OWNER_ID, MovieEditStates.editing_description, {"movie_id": 101})
    replies = await send(OWNER_ID, BTN_MAIN_MENU)
    state, _ = await get_sd(OWNER_ID)
    assert state == CatalogueStates.MAIN_MENU.state
    assert any("Main Menu" in (r["text"] or "") for r in replies)

    await set_sd(OWNER_ID, MovieEditStates.waiting_for_search_query, {})
    replies = await send(OWNER_ID, "/unknowncmd")
    state, _ = await get_sd(OWNER_ID)
    assert state is None
    assert any("cancelled" in (r["text"] or "").lower() for r in replies)


@pytest.mark.asyncio
async def test_edit_movie_cancel_still_works(harness):
    send, get_sd, set_sd = await harness()
    await set_sd(OWNER_ID, MovieEditStates.waiting_for_search_query, {})

    replies = await send(OWNER_ID, "❌ CANCEL")
    state, _ = await get_sd(OWNER_ID)
    assert state is None
    assert any("cancelled" in (r["text"] or "").lower() for r in replies)


# ------------------------------------------------------------------------------
# 3. Delete Movie Flow
# ------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_delete_movie_command_menu_and_cancel(harness):
    send, get_sd, set_sd = await harness()
    await set_sd(OWNER_ID, MovieDeleteStates.waiting_for_search_query, {})

    replies = await send(OWNER_ID, "/admin")
    state, _ = await get_sd(OWNER_ID)
    assert state is None
    assert any("Admin Control Panel" in (r["text"] or "") for r in replies)

    await set_sd(OWNER_ID, MovieDeleteStates.waiting_for_search_query, {})
    replies = await send(OWNER_ID, BTN_MALAYALAM_DUBBED)
    state, _ = await get_sd(OWNER_ID)
    assert state in {CatalogueStates.BROWSING_YEAR.state, CatalogueStates.MAIN_MENU.state}

    await set_sd(OWNER_ID, MovieDeleteStates.waiting_for_search_query, {})
    replies = await send(OWNER_ID, "❌ CANCEL")
    state, _ = await get_sd(OWNER_ID)
    assert state is None
    assert any("Delete Movie workflow cancelled" in (r["text"] or "") for r in replies)


# ------------------------------------------------------------------------------
# 4. Movie Request Flow
# ------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_movie_request_command_menu_and_skip(harness):
    send, get_sd, set_sd = await harness()
    await set_sd(USER_ID, MovieRequestStates.waiting_for_title, {})

    replies = await send(USER_ID, BTN_MALAYALAM_LATEST)
    state, data = await get_sd(USER_ID)
    assert state == CatalogueStates.BROWSING_YEAR.state
    assert "req_title" not in data
    assert any("2026" in b for r in replies for b in _kb_texts(r["reply_markup"]))

    await set_sd(USER_ID, MovieRequestStates.waiting_for_details, {"req_title": "Aavesham"})
    replies = await send(USER_ID, "/start")
    state, data = await get_sd(USER_ID)
    assert state == CatalogueStates.MAIN_MENU.state
    assert "req_title" not in data
    assert any("Welcome" in (r["text"] or "") for r in replies)

    await set_sd(USER_ID, MovieRequestStates.waiting_for_year, {"req_title": "Aavesham"})
    replies = await send(USER_ID, BTN_REQ_SKIP)
    state, data = await get_sd(USER_ID)
    assert state == MovieRequestStates.waiting_for_language.state
    assert data.get("req_year") is None


@pytest.mark.asyncio
async def test_movie_request_public_mode_blocks_admin_command(harness):
    send, get_sd, set_sd = await harness(public_mode=True)
    await set_sd(USER_ID, MovieRequestStates.waiting_for_title, {})

    replies = await send(USER_ID, "/admin")
    state, _ = await get_sd(USER_ID)
    assert state == CatalogueStates.MAIN_MENU.state
    assert any("This option is not available in this bot." in (r["text"] or "") for r in replies)


# ------------------------------------------------------------------------------
# 5. Pending Approval Flow
# ------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pending_approval_command_dashboard_and_confirm(harness):
    send, get_sd, set_sd = await harness()
    await set_sd(
        OWNER_ID,
        PendingApprovalStates.entering_movie_name,
        {"pending_group_token": "tok-1", "approval_title": "Old"},
    )

    replies = await send(OWNER_ID, "/admin")
    state, data = await get_sd(OWNER_ID)
    assert state is None
    assert "approval_title" not in data
    assert any("Admin Control Panel" in (r["text"] or "") for r in replies)

    await set_sd(
        OWNER_ID,
        PendingApprovalStates.entering_release_year,
        {"pending_group_token": "tok-1"},
    )
    replies = await send(OWNER_ID, BTN_MAIN_MENU)
    state, _ = await get_sd(OWNER_ID)
    assert state == CatalogueStates.MAIN_MENU.state
    assert any("Main Menu" in (r["text"] or "") for r in replies)

    await set_sd(
        OWNER_ID,
        PendingApprovalStates.entering_release_year,
        {"pending_group_token": "tok-1"},
    )
    replies = await send(OWNER_ID, BTN_ADMIN_DASHBOARD)
    state, _ = await get_sd(OWNER_ID)
    assert state is None
    assert any("Admin Control Panel" in (r["text"] or "") for r in replies)

    await set_sd(
        OWNER_ID,
        PendingApprovalStates.confirming_movie_name,
        {"pending_group_token": "tok-1", "approval_title": "Premalu", "approval_year": 2026},
    )
    replies = await send(OWNER_ID, "✅ Confirm Name")
    state, _ = await get_sd(OWNER_ID)
    assert state == PendingApprovalStates.confirming_release_year.state
    assert any("Release Year" in (r["text"] or "") for r in replies)
