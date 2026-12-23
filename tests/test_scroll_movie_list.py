"""Tests for scrollable single-keyboard movie list, dynamic row layout, legacy buttons, and arrange moves."""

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
from app.database.connection import get_session
from app.database.models import Movie
from app.handlers import setup_routers
from app.keyboards.movie_list import (
    MAX_SCROLL_PAGE_SIZE,
    build_movie_button_map,
    layout_movie_rows,
)
from app.keyboards.navigation import (
    BTN_GO_BACK,
    BTN_MAIN_MENU,
    BTN_MALAYALAM_LATEST,
    BTN_NEXT_PAGE,
    BTN_PREV_PAGE,
)
from app.services import catalogue_service, movie_admin_service
from app.services.mongo_fsm_storage import MongoFSMStorage
from app.states.catalogue import CatalogueStates

OWNER_ID = 7412083181
USER_ID = 555666777
BOT_TOKEN = "123456789:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"


class _FakeBotSession:
    def __init__(self, sent: list[dict[str, Any]]) -> None:
        self._sent = sent

    async def __call__(self, _bot: Bot, method: Any, timeout: int | None = None) -> Message:
        self._sent.append(
            {
                "method": type(method).__name__,
                "text": getattr(method, "text", None) or getattr(method, "caption", None),
                "reply_markup": getattr(method, "reply_markup", None),
            }
        )
        return Message(
            message_id=len(self._sent),
            date=datetime.now(UTC),
            chat=Chat(id=getattr(method, "chat_id", USER_ID), type="private"),
            text=getattr(method, "text", "ok"),
        )

    async def close(self) -> None:
        return None


def _rows(reply_markup: Any) -> list[list[str]]:
    if not isinstance(reply_markup, ReplyKeyboardMarkup):
        return []
    return [[btn.text for btn in row] for row in reply_markup.keyboard]


def _flat(reply_markup: Any) -> list[str]:
    return [t for r in _rows(reply_markup) for t in r]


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


async def _seed_base(db: Any) -> None:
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


@pytest.fixture
async def bot_env(mongomock_db):
    await _seed_base(mongomock_db)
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

    try:
        yield mongomock_db, send, state_and_data
    finally:
        _detach_all(root)


def test_layout_movie_rows_mixed_lengths() -> None:
    movies = [
        Movie(id=1, title="Aavesham", release_year=2024),            # 8 -> max 3
        Movie(id=2, title="Premalu", release_year=2024),             # 7 -> max 3
        Movie(id=3, title="Lucifer", release_year=2024),             # 7 -> max 3
        Movie(id=4, title="Bramayugam", release_year=2024),          # 10 -> max 3
        Movie(id=5, title="Manjummel Boys", release_year=2024),      # 14 -> max 2
        Movie(id=6, title="Kishkindha", release_year=2024),          # 10 -> max 3
        Movie(id=7, title="A Very Long Malayalam Movie Title", release_year=2024),  # 33 -> max 1
        Movie(id=8, title="Short", release_year=2024),               # 5 -> max 3
    ]
    pairs, mapping = build_movie_button_map(movies)
    # No year in button labels, keep 🎬 prefix
    for label, mv in pairs:
        assert label.startswith("🎬 ")
        assert "(2024)" not in label
    assert len(mapping) == len(movies)

    rows = layout_movie_rows(pairs)
    row_titles = [[mv.title for _, mv in r] for r in rows]
    assert row_titles == [
        ["Aavesham", "Premalu", "Lucifer"],          # 3 short
        ["Bramayugam", "Manjummel Boys"],            # limited to 2 by Manjummel Boys
        ["Kishkindha"],                              # next is long (limit 1), so flushed
        ["A Very Long Malayalam Movie Title"],       # 1 long
        ["Short"],                                   # trailing short
    ]


def test_duplicate_names_produce_unique_labels_without_year() -> None:
    movies = [
        Movie(id=101, title="Drishyam", release_year=2026),
        Movie(id=102, title="Drishyam", release_year=2026),
        Movie(id=103, title="Drishyam", release_year=2026),
    ]
    pairs, mapping = build_movie_button_map(movies)
    labels = [lbl for lbl, _ in pairs]
    assert len(set(labels)) == 3
    assert all("(2026)" not in lbl for lbl in labels)
    assert mapping[labels[0]] == 101
    assert mapping[labels[1]] == 102
    assert mapping[labels[2]] == 103


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1, 25, 120, 260])
async def test_scroll_movie_list_counts_and_pagination_threshold(bot_env, count: int) -> None:
    db, send, _ = bot_env
    now = datetime.now(UTC)
    await db.movies.insert_many(
        [
            {
                "id": i,
                "title": f"M{i}",
                "release_year": 2026,
                "category_id": 1,
                "is_active": True,
                "display_order": 0,
                "created_at": now,
                "updated_at": now,
            }
            for i in range(1, count + 1)
        ]
    )
    catalogue_service.clear_catalogue_cache()

    await send(USER_ID, BTN_MALAYALAM_LATEST)
    replies = await send(USER_ID, "📅 2026")
    kb = replies[-1]["reply_markup"]
    all_rows = _rows(kb)
    all_btns = _flat(kb)

    # Bottom row always Go Back, Main Menu
    assert all_rows[-1] == [BTN_GO_BACK, BTN_MAIN_MENU]

    if count <= MAX_SCROLL_PAGE_SIZE:
        assert BTN_NEXT_PAGE not in all_btns
        assert BTN_PREV_PAGE not in all_btns
        movie_btns = [b for b in all_btns if b.startswith("🎬 ")]
        assert len(movie_btns) == count
        # Order preserved (id DESC)
        assert movie_btns[0] == f"🎬 M{count}"
        assert movie_btns[-1] == "🎬 M1"
    else:
        assert BTN_NEXT_PAGE in all_btns
        assert BTN_PREV_PAGE not in all_btns
        movie_btns_p1 = [b for b in all_btns if b.startswith("🎬 ")]
        assert len(movie_btns_p1) == MAX_SCROLL_PAGE_SIZE

        replies_p2 = await send(USER_ID, BTN_NEXT_PAGE)
        kb_p2 = replies_p2[-1]["reply_markup"]
        all_btns_p2 = _flat(kb_p2)
        assert BTN_PREV_PAGE in all_btns_p2
        assert BTN_NEXT_PAGE not in all_btns_p2
        movie_btns_p2 = [b for b in all_btns_p2 if b.startswith("🎬 ")]
        assert len(movie_btns_p2) == count - MAX_SCROLL_PAGE_SIZE
        assert _rows(kb_p2)[-1] == [BTN_GO_BACK, BTN_MAIN_MENU]


@pytest.mark.asyncio
async def test_legacy_year_button_and_legacy_pagination_button_work(bot_env) -> None:
    db, send, sd = bot_env
    now = datetime.now(UTC)
    await db.movies.insert_many(
        [
            {
                "id": 1,
                "title": "Premalu",
                "release_year": 2026,
                "category_id": 1,
                "is_active": True,
                "display_order": 0,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": 2,
                "title": "Aavesham",
                "release_year": 2026,
                "category_id": 1,
                "is_active": True,
                "display_order": 0,
                "created_at": now,
                "updated_at": now,
            },
        ]
    )
    catalogue_service.clear_catalogue_cache()

    await send(USER_ID, BTN_MALAYALAM_LATEST)
    await send(USER_ID, "📅 2026")
    assert (await sd(USER_ID))[0] == CatalogueStates.BROWSING_MOVIES.state

    # Old Next Page button shows full list cleanly
    replies = await send(USER_ID, BTN_NEXT_PAGE)
    btns = _flat(replies[-1]["reply_markup"])
    assert "🎬 Aavesham" in btns
    assert "🎬 Premalu" in btns

    # Old button WITH year still selects the movie
    replies = await send(USER_ID, "🎬 Premalu (2026)")
    assert any("Premalu" in (r["text"] or "") or "No files" in (r["text"] or "") for r in replies)


@pytest.mark.asyncio
async def test_arrange_moves_follow_real_mixed_length_rows(mongomock_db) -> None:
    await _seed_base(mongomock_db)
    now = datetime.now(UTC)
    # Real layout rows (order by display_order ASC, id DESC):
    # Row 0 (3 short): [10: "A1", 9: "A2", 8: "A3"]
    # Row 1 (2 med):   [7: "MediumTitle1", 6: "MediumTitle2"]
    # Row 2 (1 long):  [5: "A Very Long Movie Title Exceeding Limit"]
    await mongomock_db.movies.insert_many(
        [
            {"id": 10, "title": "A1", "release_year": 2026, "category_id": 1, "is_active": True, "display_order": 0, "created_at": now, "updated_at": now},
            {"id": 9, "title": "A2", "release_year": 2026, "category_id": 1, "is_active": True, "display_order": 0, "created_at": now, "updated_at": now},
            {"id": 8, "title": "A3", "release_year": 2026, "category_id": 1, "is_active": True, "display_order": 0, "created_at": now, "updated_at": now},
            {"id": 7, "title": "MediumTitle1", "release_year": 2026, "category_id": 1, "is_active": True, "display_order": 0, "created_at": now, "updated_at": now},
            {"id": 6, "title": "MediumTitle2", "release_year": 2026, "category_id": 1, "is_active": True, "display_order": 0, "created_at": now, "updated_at": now},
            {"id": 5, "title": "A Very Long Movie Title Exceeding Limit", "release_year": 2026, "category_id": 1, "is_active": True, "display_order": 0, "created_at": now, "updated_at": now},
        ]
    )

    async with get_session() as session:
        # Down from A3 (row 0 col 2, center 0.833) -> nearest in Row 1 is MediumTitle2 (id=6, idx=4)
        ok, _, order = await movie_admin_service.move_movie(session, OWNER_ID, 1, 2026, 8, "down")
        assert ok is True
        assert order.index(8) == 4  # [10, 9, 7, 6, 8, 5]

        # Up from long movie (id=5, row 3) -> row 2 ([8] at idx 4) -> [10, 9, 7, 6, 5, 8]
        ok, _, order = await movie_admin_service.move_movie(session, OWNER_ID, 1, 2026, 5, "up")
        assert ok is True
        assert order == [10, 9, 7, 6, 5, 8]


@pytest.mark.asyncio
async def test_user_reply_keyboard_has_no_year_across_all_paths(mongomock_db) -> None:
    """Verify real ReplyKeyboardMarkup never contains (2026) on first open, Go Back, old button, or clone mode."""
    from app.handlers import setup_public_routers

    await _seed_base(mongomock_db)
    now = datetime.now(UTC)
    await mongomock_db.movies.insert_many(
        [
            {"id": 1, "title": "Premalu", "release_year": 2026, "category_id": 1, "is_active": True, "display_order": 0, "created_at": now, "updated_at": now},
            {"id": 2, "title": "Premalu", "release_year": 2026, "category_id": 1, "is_active": True, "display_order": 0, "created_at": now, "updated_at": now},
            {"id": 3, "title": "Aadu 3", "release_year": 2026, "category_id": 1, "is_active": True, "display_order": 0, "created_at": now, "updated_at": now},
        ]
    )
    catalogue_service.clear_catalogue_cache()

    def _assert_clean_movie_buttons(reply_markup: Any) -> list[str]:
        assert isinstance(reply_markup, ReplyKeyboardMarkup)
        movie_btns = [b for b in _flat(reply_markup) if b.startswith("🎬 ")]
        assert len(movie_btns) == 3
        for label in movie_btns:
            assert "(2026)" not in label
        assert "🎬 Aadu 3" in movie_btns
        assert "🎬 Premalu" in movie_btns
        assert "🎬 Premalu [#1]" in movie_btns
        assert len(set(movie_btns)) == 3
        assert _rows(reply_markup)[-1] == [BTN_GO_BACK, BTN_MAIN_MENU]
        return movie_btns

    for is_public in (False, True):
        sent: list[dict[str, Any]] = []
        bot = Bot(
            token=BOT_TOKEN,
            session=_FakeBotSession(sent),
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        setattr(bot, "_public_clone", is_public)
        storage = MongoFSMStorage()
        dp = Dispatcher(storage=storage)
        root = setup_public_routers() if is_public else setup_routers()
        dp.include_router(root)
        seq = {"n": 1}

        async def send(text: str) -> list[dict[str, Any]]:
            sent.clear()
            uid = seq["n"]
            seq["n"] += 1
            await dp.feed_update(bot, _make_update(USER_ID, text, uid))
            return list(sent)

        try:
            # 1. First open
            await send(BTN_MALAYALAM_LATEST)
            replies = await send("📅 2026")
            _assert_clean_movie_buttons(replies[-1]["reply_markup"])

            # 2. Go Back -> reopen year
            await send(BTN_GO_BACK)
            replies = await send("📅 2026")
            _assert_clean_movie_buttons(replies[-1]["reply_markup"])

            # 3. Old Next Page button -> redraws clean keyboard without year
            replies = await send(BTN_NEXT_PAGE)
            _assert_clean_movie_buttons(replies[-1]["reply_markup"])

            # 4. Old button with year still works and does not show a (2026) keyboard
            replies = await send("🎬 Aadu 3 (2026)")
            for r in replies:
                if isinstance(r["reply_markup"], ReplyKeyboardMarkup):
                    for b in _flat(r["reply_markup"]):
                        assert "(2026)" not in b
        finally:
            _detach_all(root)
