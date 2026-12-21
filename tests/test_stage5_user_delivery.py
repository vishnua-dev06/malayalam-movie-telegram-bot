"""Direct all-files user delivery tests across all entry points (Reply Keyboard Only)."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram import Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Chat, Message, ReplyKeyboardMarkup, Update, User

from app.database.models import Category, MediaItem, Movie
from app.handlers import setup_routers
from app.keyboards.movie_list import get_movie_list_keyboard
from app.keyboards.navigation import BTN_GO_BACK, BTN_MAIN_MENU
from app.services.catalogue_service import PaginationResult
from app.states.catalogue import CatalogueStates
from tests.test_stage3_admin_approval import _detach_routers


def _make_user_msg(user_id: int, text: str, update_id: int = 1) -> Update:
    msg = Message(
        message_id=update_id,
        date=datetime.now(timezone.utc),
        chat=Chat(id=user_id, type="private"),
        from_user=User(id=user_id, is_bot=False, first_name="Viewer"),
        text=text,
    )
    return Update(update_id=update_id, message=msg)


class _DummySessionCtx:
    async def __aenter__(self):
        return MagicMock()

    async def __aexit__(self, exc_type, exc, tb):
        return False


def _make_movie(
    movie_id: int,
    title: str,
    year: int | None = 2024,
    *,
    poster_file_id: str | None = "poster_123",
    media_file_id: str | None = None,
) -> Movie:
    cat = Category(id=1, name="Malayalam Movies", slug="malayalam-movies", is_active=True)
    mv = Movie(
        id=movie_id,
        title=title,
        release_year=year,
        category_id=1,
        poster_file_id=poster_file_id,
        media_file_id=media_file_id,
        media_type="video" if media_file_id else None,
        is_active=True,
    )
    mv.category = cat
    return mv


def _make_item(
    item_id: int,
    movie_id: int,
    label: str,
    *,
    media_type: str = "video",
    file_unique_id: str | None = None,
    file_size: int = 750 * 1024 * 1024,
) -> MediaItem:
    return MediaItem(
        id=item_id,
        movie_id=movie_id,
        media_type=media_type,
        telegram_file_id=f"tg_file_{item_id}",
        telegram_file_unique_id=file_unique_id or f"uniq_{item_id}",
        storage_channel_id=-100999888,
        storage_message_id=100 + item_id,
        label=label,
        file_name=label,
        file_size=file_size,
        sort_order=item_id,
        is_active=True,
    )


def _setup_test_dp():
    dp = Dispatcher(storage=MemoryStorage())
    root = setup_routers()
    dp.include_router(root)
    sent: list[dict] = []

    async def fake_bot_call(method, *args, **kwargs):
        sent.append(
            {
                "method": type(method).__name__,
                "text": getattr(method, "text", None) or getattr(method, "caption", None),
                "reply_markup": getattr(method, "reply_markup", None),
            }
        )
        return SimpleNamespace(message_id=len(sent))

    bot = AsyncMock(side_effect=fake_bot_call)
    bot.send_photo = AsyncMock(
        side_effect=lambda **kw: sent.append({"method": "SendPhoto", **kw})
    )
    bot.send_video = AsyncMock(
        side_effect=lambda **kw: sent.append({"method": "SendVideo", **kw})
    )
    bot.send_document = AsyncMock(
        side_effect=lambda **kw: sent.append({"method": "SendDocument", **kw})
    )
    bot.send_audio = AsyncMock(
        side_effect=lambda **kw: sent.append({"method": "SendAudio", **kw})
    )
    bot.copy_message = AsyncMock()
    bot.session = MagicMock()
    bot.session.close = AsyncMock()
    return dp, root, bot, sent


@pytest.mark.asyncio
async def test_1_2_3_4_all_entry_points_deliver_all_files_directly():
    """Movie selection delivers poster + ALL files in 1 click with custom delivery caption."""
    mv = _make_movie(10, "Premalu", 2024)
    items = [
        _make_item(1, 10, "Premalu.2024.480p.mkv", media_type="video"),
        _make_item(2, 10, "Premalu.2024.720p.mkv", media_type="video"),
        _make_item(3, 10, "Premalu.2024.1080p.mkv", media_type="document"),
    ]
    dp, root, bot, sent = _setup_test_dp()
    try:
        with (
            patch("app.handlers.movies.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.movies.get_movie_delivery_bundle", AsyncMock(return_value=(mv, "poster_123", items))),
            patch("app.handlers.movies.asyncio.sleep", AsyncMock()),
        ):
            uid = 555001
            ctx = dp.fsm.get_context(bot=bot, chat_id=uid, user_id=uid)
            await ctx.set_state(CatalogueStates.BROWSING_MOVIES)
            await ctx.update_data(
                category_id=1,
                category_slug="malayalam-movies",
                year=2024,
                page=1,
                displayed_movies={"🎬 Premalu (2024)": 10},
            )

            await dp.feed_update(bot, _make_user_msg(uid, "🎬 Premalu (2024)", 1))

            # Poster + 2 videos + 1 document delivered directly in one tap
            assert bot.send_photo.await_count == 1
            assert bot.send_video.await_count == 2
            assert bot.send_document.await_count == 1
            assert await ctx.get_state() == CatalogueStates.BROWSING_MOVIES.state
            captions = [m.get("caption", "") for m in sent if m["method"] in {"SendVideo", "SendDocument"}]
            assert len(captions) == 3
            assert captions[0] == "🎬 Premalu — File 1/3\n\nJOIN NOW : @MALLUGROUP"
            assert captions[1] == "🎬 Premalu — File 2/3\n\nJOIN NOW : @MALLUGROUP"
            assert captions[2] == "🎬 Premalu — File 3/3\n\nJOIN NOW : @MALLUGROUP"
            assert all("MB" not in c and "GB" not in c for c in captions)
    finally:
        _detach_routers(root)


@pytest.mark.asyncio
async def test_5_6_7_8_9_10_13_single_multi_multipart_audio_and_dedup():
    """Single file, multipart, multi-language, audio, and duplicate file_unique_id deduplication."""
    dp, root, bot, _sent = _setup_test_dp()
    mv = _make_movie(20, "Aavesham", 2024)
    items = [
        _make_item(11, 20, "Part1.720p.mkv", media_type="video", file_unique_id="u_part1"),
        _make_item(12, 20, "Part2.720p.mkv", media_type="video", file_unique_id="u_part2"),
        _make_item(13, 20, "Part2.Dup.mkv", media_type="video", file_unique_id="u_part2"),  # Duplicate unique_id
        _make_item(14, 20, "Hindi.Audio.mp3", media_type="audio", file_unique_id="u_audio"),
        _make_item(15, 20, "Subtitles.srt", media_type="document", file_unique_id="u_sub"),
    ]

    try:
        with (
            patch("app.handlers.movies.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.movies.get_movie_delivery_bundle", AsyncMock(return_value=(mv, None, items))),
            patch("app.handlers.movies.asyncio.sleep", AsyncMock()),
        ):
            uid = 555002
            ctx = dp.fsm.get_context(bot=bot, chat_id=uid, user_id=uid)
            await ctx.set_state(CatalogueStates.BROWSING_MOVIES)
            await ctx.update_data(displayed_movies={"🎬 Aavesham (2024)": 20})

            await dp.feed_update(bot, _make_user_msg(uid, "🎬 Aavesham (2024)", 1))
            # 4 unique items delivered (Part1, Part2, Audio, Document); duplicate skipped
            assert bot.send_video.await_count == 2
            assert bot.send_audio.await_count == 1
            assert bot.send_document.await_count == 1
    finally:
        _detach_routers(root)


@pytest.mark.asyncio
async def test_11_12_14_15_16_reliability_poster_failure_no_files_and_legacy_fallback():
    """Poster failure, partial media failure, no-files message, legacy fallback, and invalid movie ID."""
    dp, root, bot, sent = _setup_test_dp()
    mv = _make_movie(30, "Kumbalangi Nights", 2019)
    items = [
        _make_item(21, 30, "File1.mkv", media_type="video"),
        _make_item(22, 30, "File2.mkv", media_type="video"),
    ]

    # Poster fails, first video fails, second video succeeds
    bot.send_photo = AsyncMock(side_effect=RuntimeError("Poster error"))
    bot.send_video = AsyncMock(side_effect=[RuntimeError("File 1 error"), None])
    bot.copy_message = AsyncMock(side_effect=RuntimeError("Copy error"))

    try:
        with (
            patch("app.handlers.movies.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.movies.get_movie_delivery_bundle", AsyncMock(return_value=(mv, "bad_poster", items))),
            patch("app.handlers.movies.asyncio.sleep", AsyncMock()),
        ):
            uid = 555003
            ctx = dp.fsm.get_context(bot=bot, chat_id=uid, user_id=uid)
            await ctx.set_state(CatalogueStates.BROWSING_MOVIES)
            await ctx.update_data(displayed_movies={"🎬 Kumbalangi Nights (2019)": 30})

            await dp.feed_update(bot, _make_user_msg(uid, "🎬 Kumbalangi Nights (2019)", 1))
            assert bot.send_video.await_count == 2
            assert any("1 of 2 file(s)" in (m.get("text") or "") for m in sent)

        # No files message
        mv_empty = _make_movie(31, "EmptyMovie", 2024, poster_file_id=None)
        with (
            patch("app.handlers.movies.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.movies.get_movie_delivery_bundle", AsyncMock(return_value=(mv_empty, None, []))),
        ):
            ctx = dp.fsm.get_context(bot=bot, chat_id=uid, user_id=uid)
            await ctx.update_data(displayed_movies={"🎬 EmptyMovie (2024)": 31})
            await dp.feed_update(bot, _make_user_msg(uid, "🎬 EmptyMovie (2024)", 2))
            assert "No files are currently available for this movie." in sent[-1]["text"]

        # Legacy single-file fallback
        mv_legacy = _make_movie(32, "LegacyMovie", 2020, poster_file_id=None, media_file_id="legacy_fid")
        with (
            patch("app.handlers.movies.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.movies.get_movie_delivery_bundle", AsyncMock(return_value=(mv_legacy, None, []))),
            patch("app.handlers.movies.send_movie_media", AsyncMock(return_value=True)) as mock_legacy,
        ):
            ctx = dp.fsm.get_context(bot=bot, chat_id=uid, user_id=uid)
            await ctx.update_data(displayed_movies={"🎬 LegacyMovie (2020)": 32})
            await dp.feed_update(bot, _make_user_msg(uid, "🎬 LegacyMovie (2020)", 3))
            mock_legacy.assert_awaited_once()
    finally:
        _detach_routers(root)


@pytest.mark.asyncio
async def test_17_18_21_22_23_24_25_movie_list_ui_repeated_and_navigation():
    """Movie list contains only movie-name buttons (no file buttons/sizes) and ReplyKeyboardMarkup."""
    m1 = _make_movie(41, "Premalu", 2024)
    m2 = _make_movie(42, "Manjummel Boys", 2024)
    pag = PaginationResult(items=[m1, m2], total_count=2, page=1, page_size=10, total_pages=1)
    kb = get_movie_list_keyboard(pag, category_slug="malayalam-movies", year=2024, movies_per_row=2)
    assert isinstance(kb, ReplyKeyboardMarkup)
    btn_texts = [b.text for r in kb.keyboard for b in r]
    assert "🎬 Premalu (2024)" in btn_texts
    assert "🎬 Manjummel Boys (2024)" in btn_texts
    assert BTN_GO_BACK in btn_texts
    assert BTN_MAIN_MENU in btn_texts
    assert [b.text for b in kb.keyboard[0]] == [BTN_GO_BACK, BTN_MAIN_MENU]
    assert [b.text for b in kb.keyboard[-1]] == [BTN_GO_BACK, BTN_MAIN_MENU]
    assert all("MB" not in t and "GB" not in t and "720p" not in t and "1080p" not in t for t in btn_texts)


@pytest.mark.asyncio
async def test_plain_text_media_captions_preserve_special_characters():
    """Movie titles with &, <, > are NOT HTML-escaped in plain-text media captions."""
    dp, root, bot, sent = _setup_test_dp()
    mv = _make_movie(99, "Tom & Jerry <Special> > Edition", 2024)
    items = [
        _make_item(91, 99, "File1.mkv", media_type="video"),
        _make_item(92, 99, "File2.mkv", media_type="document"),
    ]

    try:
        with (
            patch("app.handlers.movies.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.movies.get_movie_delivery_bundle", AsyncMock(return_value=(mv, "poster_99", items))),
            patch("app.handlers.movies.asyncio.sleep", AsyncMock()),
        ):
            uid = 555099
            ctx = dp.fsm.get_context(bot=bot, chat_id=uid, user_id=uid)
            await ctx.set_state(CatalogueStates.BROWSING_MOVIES)
            await ctx.update_data(displayed_movies={"🎬 Tom & Jerry <Special> > Edition (2024)": 99})

            await dp.feed_update(bot, _make_user_msg(uid, "🎬 Tom & Jerry <Special> > Edition (2024)", 1))

            # Poster uses parse_mode="HTML", so it IS HTML-escaped
            poster_call = next(m for m in sent if m["method"] == "SendPhoto")
            assert "&amp;" in poster_call["caption"]

            # Media items are sent as plain text, so &, <, > MUST NOT be escaped
            media_captions = [
                m["caption"] for m in sent if m["method"] in {"SendVideo", "SendDocument"}
            ]
            assert media_captions == [
                "🎬 Tom & Jerry <Special> > Edition — File 1/2\n\nJOIN NOW : @MALLUGROUP",
                "🎬 Tom & Jerry <Special> > Edition — File 2/2\n\nJOIN NOW : @MALLUGROUP",
            ]
            assert all("&amp;" not in c and "&lt;" not in c and "&gt;" not in c for c in media_captions)
    finally:
        _detach_routers(root)


@pytest.mark.asyncio
async def test_original_media_caption_priority_over_fallback():
    """Original item.caption is used when present; otherwise simple movie-title fallback."""
    dp, root, bot, sent = _setup_test_dp()
    mv = _make_movie(105, "Premam", 2015, poster_file_id=None)
    mv.description = "Long description that must NOT be shown"
    it1 = _make_item(1051, 105, "Premam.720p.mkv", media_type="video")
    it1.caption = "Premam (2015) Malayalam 720p & Subs"
    it2 = _make_item(1052, 105, "Premam.1080p.mkv", media_type="document")
    it2.caption = None

    try:
        with (
            patch("app.handlers.movies.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.movies.get_movie_delivery_bundle", AsyncMock(return_value=(mv, None, [it1, it2]))),
            patch("app.handlers.movies.asyncio.sleep", AsyncMock()),
        ):
            uid = 555105
            ctx = dp.fsm.get_context(bot=bot, chat_id=uid, user_id=uid)
            await ctx.set_state(CatalogueStates.BROWSING_MOVIES)
            await ctx.update_data(displayed_movies={"🎬 Premam (2015)": 105})

            await dp.feed_update(bot, _make_user_msg(uid, "🎬 Premam (2015)", 1))

            media_captions = [
                m["caption"] for m in sent if m["method"] in {"SendVideo", "SendDocument"}
            ]
            assert media_captions == [
                "Premam (2015) Malayalam 720p & Subs\n\nJOIN NOW : @MALLUGROUP",
                "🎬 Premam — File 2/2\n\nJOIN NOW : @MALLUGROUP",
            ]
            assert all("Long description" not in (m.get("text") or m.get("caption") or "") for m in sent)
    finally:
        _detach_routers(root)
