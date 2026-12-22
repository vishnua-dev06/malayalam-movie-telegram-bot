"""Tests for the enhanced /start welcome message and inline quick-action buttons."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram.types import CallbackQuery, Chat, InlineKeyboardMarkup, Message, ReplyKeyboardMarkup, Update, User

from app.handlers.menu import DOWNLOAD_TUTORIAL_TEXT, build_start_welcome_text
from app.keyboards.main_menu import (
    CB_START_DUBBED,
    CB_START_HOW_TO_DOWNLOAD,
    CB_START_LATEST,
    CB_START_REQUEST,
    get_start_inline_keyboard,
)
from app.keyboards.navigation import BTN_MALAYALAM_DUBBED, BTN_MALAYALAM_LATEST, BTN_MOVIE_REQUEST
from tests.test_redesign_and_requests import _DummySessionCtx, _make_msg, _setup_dp
from tests.test_stage3_admin_approval import _detach_routers


def _make_callback(user_id: int, data: str, update_id: int = 10) -> Update:
    bot_user = User(id=999999, is_bot=True, first_name="MovieBot", username="movie_bot")
    msg = Message(
        message_id=update_id,
        date=datetime.now(timezone.utc),
        chat=Chat(id=user_id, type="private"),
        from_user=bot_user,
        text="Welcome",
    )
    cb = CallbackQuery(
        id=f"cb_{update_id}",
        from_user=User(id=user_id, is_bot=False, first_name="Tester", username="tester"),
        chat_instance="chat_inst",
        message=msg,
        data=data,
    )
    return Update(update_id=update_id, callback_query=cb)


def test_build_start_welcome_text_escapes_html():
    text = build_start_welcome_text("<Vishnu & Co>")
    assert "&lt;Vishnu &amp; Co&gt;" in text
    assert "Malayalam Movie Catalogue Bot" in text


def test_start_inline_keyboard_buttons():
    kb = get_start_inline_keyboard()
    assert isinstance(kb, InlineKeyboardMarkup)
    callbacks = [btn.callback_data for row in kb.inline_keyboard for btn in row]
    assert callbacks == [
        CB_START_LATEST,
        CB_START_DUBBED,
        CB_START_REQUEST,
        CB_START_HOW_TO_DOWNLOAD,
    ]


@pytest.mark.asyncio
async def test_start_sends_inline_welcome_and_reply_keyboard():
    dp, root, bot, sent = _setup_dp()
    try:
        with (
            patch("app.handlers.menu.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.menu.user_service.upsert_user", AsyncMock()),
            patch("app.handlers.menu.admin_service.is_admin_for_menu", AsyncMock(return_value=False)),
        ):
            await dp.feed_update(bot, _make_msg(1001, "/start", 1))

            assert len(sent) == 2
            assert sent[0]["method"] == "SendPhoto"
            assert isinstance(sent[0]["reply_markup"], InlineKeyboardMarkup)
            assert "Hello, Tester!" in sent[0]["text"]
            assert isinstance(sent[1]["reply_markup"], ReplyKeyboardMarkup)
            btn_texts = [b.text for r in sent[1]["reply_markup"].keyboard for b in r]
            assert BTN_MALAYALAM_LATEST in btn_texts
            assert BTN_MALAYALAM_DUBBED in btn_texts
            assert BTN_MOVIE_REQUEST in btn_texts
    finally:
        _detach_routers(root)


def test_start_banner_asset_exists_and_caption_fits_limit():
    from app.handlers.menu import START_BANNER_PATH

    assert START_BANNER_PATH.is_file()
    assert START_BANNER_PATH.stat().st_size > 0
    assert len(build_start_welcome_text("A" * 64)) <= 1024


@pytest.mark.asyncio
async def test_start_inline_how_to_download():
    dp, root, bot, sent = _setup_dp()
    try:
        with (
            patch("app.handlers.menu.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.menu.admin_service.is_admin_for_menu", AsyncMock(return_value=False)),
        ):
            await dp.feed_update(bot, _make_callback(1001, CB_START_HOW_TO_DOWNLOAD, 2))
            texts = [entry["text"] for entry in sent if entry["text"]]
            assert DOWNLOAD_TUTORIAL_TEXT in texts
    finally:
        _detach_routers(root)


@pytest.mark.asyncio
async def test_start_inline_latest_routes_when_subscribed():
    dp, root, bot, sent = _setup_dp()
    try:
        open_years = AsyncMock()
        with (
            patch("app.handlers.menu.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.menu.db_connection._database", MagicMock()),
            patch(
                "app.handlers.menu.subscription_service.verify_user_access",
                AsyncMock(return_value=([], SimpleNamespace(is_subscribed=True, missing_channels=[]))),
            ),
            patch("app.handlers.menu._open_category_years", open_years),
        ):
            await dp.feed_update(bot, _make_callback(1001, CB_START_LATEST, 3))
            open_years.assert_awaited_once()
            assert open_years.await_args.kwargs["slug"] == "malayalam-movies"
    finally:
        _detach_routers(root)


@pytest.mark.asyncio
async def test_start_inline_latest_enforces_fsub():
    dp, root, bot, sent = _setup_dp()
    try:
        open_years = AsyncMock()
        fsub_prompt = AsyncMock()
        with (
            patch("app.handlers.menu.get_session", side_effect=lambda: _DummySessionCtx()),
            patch("app.handlers.menu.db_connection._database", MagicMock()),
            patch(
                "app.handlers.menu.subscription_service.verify_user_access",
                AsyncMock(return_value=([MagicMock()], SimpleNamespace(is_subscribed=False, missing_channels=[MagicMock()]))),
            ),
            patch("app.handlers.menu.send_fsub_prompt", fsub_prompt),
            patch("app.handlers.menu._open_category_years", open_years),
        ):
            await dp.feed_update(bot, _make_callback(1001, CB_START_LATEST, 4))
            open_years.assert_not_awaited()
            fsub_prompt.assert_awaited_once()
            assert fsub_prompt.await_args.args[0].from_user.id == 1001
            assert fsub_prompt.await_args.kwargs["original_text"] == BTN_MALAYALAM_LATEST
    finally:
        _detach_routers(root)
