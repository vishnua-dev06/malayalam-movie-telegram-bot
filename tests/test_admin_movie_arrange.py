"""End-to-end tests for Arrange Movies FSM, pagination, public guard, and wizard escape."""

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
from app.handlers import setup_public_routers, setup_routers
from app.keyboards.admin_menu import get_admin_dashboard_keyboard
from app.keyboards.navigation import (
    BTN_ARRANGE_MOVIES,
    BTN_GO_BACK,
    BTN_MALAYALAM_LATEST,
    BTN_NEXT_PAGE,
)
from app.services.mongo_fsm_storage import MongoFSMStorage
from app.states.catalogue import CatalogueStates
from app.states.movie import MovieArrangeStates

OWNER_ID = 7412083181
USER_ID = 666777888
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


def _kb_texts(reply_markup: Any) -> list[str]:
    if not isinstance(reply_markup, ReplyKeyboardMarkup):
        return []
    return [btn.text for row in reply_markup.keyboard for btn in row]


def _detach_all(root_router: Any) -> None:
    for child in list(root_router.sub_routers):
        child._parent_router = None
    root_router.sub_routers.clear()
    root_router._parent_router = None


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


async def _seed(db: Any) -> None:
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
    await db.categories.insert_one(
        {
            "id": 1,
            "name": "Malayalam Movies",
            "slug": "malayalam-movies",
            "is_active": True,
            "display_order": 0,
            "created_at": now,
        }
    )
    await db.settings.insert_one({"key": "movies_per_row", "value": "2"})
    # 12 active movies in 2026 (2 pages), 1 inactive movie in 2020 (must NOT show 2020)
    await db.movies.insert_many(
        [
            {
                "id": i,
                "title": f"Film {i}",
                "release_year": 2026,
                "category_id": 1,
                "is_active": True,
                "display_order": 0,
                "created_at": now,
                "updated_at": now,
            }
            for i in range(1, 13)
        ]
        + [
            {
                "id": 99,
                "title": "Inactive Old",
                "release_year": 2020,
                "category_id": 1,
                "is_active": False,
                "display_order": 0,
                "created_at": now,
                "updated_at": now,
            }
        ]
    )


@pytest.fixture
async def env(mongomock_db):
    await _seed(mongomock_db)
    created: list[Any] = []

    def _build(public: bool = False):
        sent: list[dict[str, Any]] = []
        bot = Bot(
            token=BOT_TOKEN,
            session=_FakeBotSession(sent),
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        setattr(bot, "_public_clone", public)
        storage = MongoFSMStorage()
        dp = Dispatcher(storage=storage)
        root = setup_public_routers() if public else setup_routers()
        created.append(root)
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

        return send, state_and_data

    try:
        yield mongomock_db, _build
    finally:
        for r in created:
            _detach_all(r)


def test_admin_dashboard_includes_arrange_movies_without_movie_management() -> None:
    for role in (AdminRole.OWNER.value, AdminRole.ADMIN.value, AdminRole.CONTENT_ADMIN.value):
        btns = _kb_texts(get_admin_dashboard_keyboard(role))
        assert BTN_ARRANGE_MOVIES in btns
        assert "📂 Movie Management" not in btns


@pytest.mark.asyncio
async def test_full_arrange_movies_flow_pagination_moves_and_done(env) -> None:
    db, build = env
    send, sd = build(public=False)

    # Start -> Category
    replies = await send(OWNER_ID, BTN_ARRANGE_MOVIES)
    assert (await sd(OWNER_ID))[0] == MovieArrangeStates.waiting_for_category.state
    assert "📁 Malayalam Movies" in _kb_texts(replies[-1]["reply_markup"])

    # Category -> Year (only 2026 shown, NOT inactive 2020)
    replies = await send(OWNER_ID, "📁 Malayalam Movies")
    assert (await sd(OWNER_ID))[0] == MovieArrangeStates.waiting_for_year.state
    year_btns = _kb_texts(replies[-1]["reply_markup"])
    assert "📅 2026" in year_btns
    assert "📅 2020" not in year_btns

    # Year -> all 12 movies on 1 scrollable keyboard (3 per row, no Next Page, no year in labels)
    replies = await send(OWNER_ID, "📅 2026")
    assert (await sd(OWNER_ID))[0] == MovieArrangeStates.selecting_movie.state
    grid_btns = _kb_texts(replies[-1]["reply_markup"])
    assert BTN_NEXT_PAGE not in grid_btns
    assert "🎬 Film 1" in grid_btns

    # Select Film 1 (also verify move controls)
    replies = await send(OWNER_ID, "🎬 Film 1")
    assert (await sd(OWNER_ID))[0] == MovieArrangeStates.moving_movie.state
    assert "👉 12. Film 1" in (replies[-1]["text"] or "")
    move_btns = _kb_texts(replies[-1]["reply_markup"])
    for expected in ("◀️ Left", "▶️ Right", "🔼 Up", "🔽 Down", "⏫ Top", "✅ Done", BTN_GO_BACK, "❌ CANCEL"):
        assert expected in move_btns

    # Move Left (12 -> 11)
    replies = await send(OWNER_ID, "◀️ Left")
    assert "👉 11. Film 1" in (replies[-1]["text"] or "")

    # Move Up (row 3 col 1 of 3 -> row 2 col 1 = pos 8)
    replies = await send(OWNER_ID, "🔼 Up")
    assert "👉 8. Film 1" in (replies[-1]["text"] or "")

    # Move Right (8 -> 9)
    replies = await send(OWNER_ID, "▶️ Right")
    assert "👉 9. Film 1" in (replies[-1]["text"] or "")

    # Move Down (9 -> 12)
    replies = await send(OWNER_ID, "🔽 Down")
    assert "👉 12. Film 1" in (replies[-1]["text"] or "")

    # Move Top (12 -> 1)
    replies = await send(OWNER_ID, "⏫ Top")
    assert "👉 1. Film 1" in (replies[-1]["text"] or "")

    # Verify DB persisted display_order=1 for Film 1
    doc = await db.movies.find_one({"id": 1})
    assert doc["display_order"] == 1

    # Invalid/stale input in moving_movie keeps state safely
    replies = await send(OWNER_ID, "old random button")
    assert (await sd(OWNER_ID))[0] == MovieArrangeStates.moving_movie.state
    assert "move buttons" in (replies[-1]["text"] or "").lower()

    # Done returns to Admin Dashboard and clears state
    replies = await send(OWNER_ID, "✅ Done")
    assert (await sd(OWNER_ID))[0] is None
    assert "Admin Dashboard" in (replies[-1]["text"] or "")


@pytest.mark.asyncio
async def test_old_buttons_menu_escape_and_non_admin_guard(env) -> None:
    _, build = env
    send, sd = build(public=False)

    # Non-admin blocked
    replies = await send(USER_ID, BTN_ARRANGE_MOVIES)
    assert (await sd(USER_ID))[0] is None
    assert any(r["text"] == UNAUTHORIZED_MESSAGE for r in replies)

    # Old BACK / Cancel buttons work
    await send(OWNER_ID, BTN_ARRANGE_MOVIES)
    await send(OWNER_ID, "📁 Malayalam Movies")
    await send(OWNER_ID, "🔙 BACK")
    assert (await sd(OWNER_ID))[0] == MovieArrangeStates.waiting_for_category.state
    await send(OWNER_ID, "❌ Cancel")
    assert (await sd(OWNER_ID))[0] is None

    # Menu button and /admin cancel arrange flow via wizard_escape
    await send(OWNER_ID, BTN_ARRANGE_MOVIES)
    await send(OWNER_ID, "📁 Malayalam Movies")
    await send(OWNER_ID, BTN_MALAYALAM_LATEST)
    assert (await sd(OWNER_ID))[0] == CatalogueStates.BROWSING_YEAR.state

    await send(OWNER_ID, BTN_ARRANGE_MOVIES)
    replies = await send(OWNER_ID, "/admin")
    assert (await sd(OWNER_ID))[0] is None
    assert any("Admin Control Panel" in (r["text"] or "") for r in replies)


@pytest.mark.asyncio
async def test_public_mode_never_exposes_or_runs_arrange_movies(env) -> None:
    _, build = env
    send, sd = build(public=True)

    for payload in (BTN_ARRANGE_MOVIES, "/arrangemovies"):
        replies = await send(OWNER_ID, payload)
        assert (await sd(OWNER_ID))[0] == CatalogueStates.MAIN_MENU.state
        assert replies[-1]["text"] == "This option is not available in this bot."
