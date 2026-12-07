"""Comprehensive test suite for Force Subscription (FSub)."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram import Dispatcher
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import AnswerCallbackQuery
from aiogram.types import (
    CallbackQuery,
    Chat,
    InlineKeyboardMarkup,
    Message,
    ReplyKeyboardMarkup,
    Update,
    User,
)

from app.core.constants import AdminPermission, AdminRole
from app.database.models import Admin, Setting
from app.handlers import setup_routers
from app.keyboards.navigation import (
    BTN_MALAYALAM_LATEST,
    BTN_MOVIE_REQUEST,
)
from app.keyboards.subscription import FSUB_JOIN_PREFIX
from app.services import subscription_service
from app.services.subscription_service import FSubChannel


# ==============================================================================
# Helpers & In-Memory DB Stub
# ==============================================================================


class _ScalarResult:
    def __init__(self, items: list):
        self._items = items

    def scalar_one_or_none(self):
        return self._items[0] if self._items else None

    def scalars(self):
        return self

    def all(self):
        return list(self._items)


class InMemorySettingsSession:
    """Minimal async SQLAlchemy session stub supporting Setting & AuditLog persistence."""

    def __init__(self, store: dict[str, Setting] | None = None) -> None:
        self.store: dict[str, Setting] = store if store is not None else {}
        self.audit_logs: list = []

    def add(self, obj) -> None:
        if isinstance(obj, Setting):
            self.store[obj.key] = obj
        else:
            self.audit_logs.append(obj)

    async def execute(self, stmt):
        sql = str(stmt)
        params = stmt.compile().params
        if "DELETE FROM settings" in sql:
            for val in params.values():
                if isinstance(val, (list, tuple, set)):
                    for k in val:
                        self.store.pop(k, None)
                elif isinstance(val, str):
                    self.store.pop(val, None)
            return _ScalarResult([])

        if "FROM settings" in sql:
            matched: list[Setting] = []
            for val in params.values():
                if isinstance(val, (list, tuple, set)):
                    for k in val:
                        if k in self.store:
                            matched.append(self.store[k])
                elif isinstance(val, str) and val in self.store:
                    matched.append(self.store[val])
            return _ScalarResult(matched)

        return _ScalarResult([])

    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None


def _session_ctx(session: InMemorySettingsSession):
    class _Ctx:
        async def __aenter__(self):
            return session

        async def __aexit__(self, exc_type, exc, tb):
            return False

    return _Ctx()


def _make_msg(user_id: int, text: str, update_id: int = 1) -> Update:
    msg = Message(
        message_id=update_id,
        date=datetime.now(timezone.utc),
        chat=Chat(id=user_id, type="private"),
        from_user=User(id=user_id, is_bot=False, first_name="Tester", username="tester"),
        text=text,
    )
    return Update(update_id=update_id, message=msg)


def _make_cb(user_id: int, data: str, message_user_id: int | None = None, update_id: int = 100) -> Update:
    chat_id = message_user_id or user_id
    msg = Message(
        message_id=update_id - 1,
        date=datetime.now(timezone.utc),
        chat=Chat(id=chat_id, type="private"),
        from_user=User(id=999999, is_bot=True, first_name="Bot", username="testbot"),
        text="Join channels",
    )
    cb = CallbackQuery(
        id=f"cb-{update_id}",
        from_user=User(id=user_id, is_bot=False, first_name="Tester", username="tester"),
        chat_instance="ci-1",
        message=msg,
        data=data,
    )
    return Update(update_id=update_id, callback_query=cb)


def _setup_dp():
    dp = Dispatcher(storage=MemoryStorage())
    root = setup_routers()
    dp.include_router(root)
    sent: list[dict] = []
    callbacks: list[dict] = []

    async def fake_bot_call(method, *args, **kwargs):
        if isinstance(method, AnswerCallbackQuery):
            callbacks.append({"text": method.text, "show_alert": method.show_alert})
            return True
        sent.append(
            {
                "method": type(method).__name__,
                "text": getattr(method, "text", None) or getattr(method, "caption", None),
                "reply_markup": getattr(method, "reply_markup", None),
            }
        )
        return SimpleNamespace(message_id=len(sent))

    bot = AsyncMock(side_effect=fake_bot_call)
    bot.send_message = AsyncMock(side_effect=lambda **kw: sent.append({"method": "SendMessage", **kw}))
    bot.get_me = AsyncMock(return_value=SimpleNamespace(id=999999, username="testbot"))
    bot.get_chat_member = AsyncMock()
    bot.get_chat = AsyncMock()
    bot.create_chat_invite_link = AsyncMock()
    bot.session = MagicMock()
    bot.session.close = AsyncMock()
    return dp, root, bot, sent, callbacks


def _detach(root) -> None:
    for sub in list(root.sub_routers):
        sub._parent_router = None
    root._parent_router = None


# ==============================================================================
# 1-5 & 8: Service-Level Membership & Fail-Closed Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_no_fsub_channels_configured_operates_normally():
    """1. No Force Subscribe channels configured -> bot operates normally."""
    session = InMemorySettingsSession()
    bot = AsyncMock()
    channels, result = await subscription_service.verify_user_access(session, bot, 1001)
    assert channels == []
    assert result.is_subscribed is True
    assert result.missing_channels == []
    bot.get_chat_member.assert_not_called()


@pytest.mark.asyncio
async def test_one_channel_configured_user_not_subscribed():
    """2. One required channel configured, user not subscribed -> user blocked."""
    ch1 = FSubChannel(slot=1, channel_id=-100111, title="Updates", invite_url="https://t.me/updates")
    bot = AsyncMock()
    bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="left"))

    res = await subscription_service.check_user_subscription(bot, 1001, [ch1])
    assert res.is_subscribed is False
    assert res.missing_channels == [ch1]
    assert res.api_error is False


@pytest.mark.asyncio
async def test_one_channel_configured_user_subscribed():
    """3. User subscribed to channel 1 (member/administrator/creator) -> succeeds."""
    ch1 = FSubChannel(slot=1, channel_id=-100111, title="Updates", invite_url="https://t.me/updates")
    for status in ("member", "administrator", "creator"):
        bot = AsyncMock()
        bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status=status))
        res = await subscription_service.check_user_subscription(bot, 1001, [ch1])
        assert res.is_subscribed is True
        assert res.missing_channels == []


@pytest.mark.asyncio
async def test_two_channels_user_joined_only_one():
    """4. Two channels configured, user joined only channel 1 -> access denied."""
    ch1 = FSubChannel(slot=1, channel_id=-100111, title="Ch1", invite_url="https://t.me/ch1")
    ch2 = FSubChannel(slot=2, channel_id=-100222, title="Ch2", invite_url="https://t.me/ch2")

    async def fake_member(chat_id: int, user_id: int):
        return SimpleNamespace(status="member" if chat_id == -100111 else "left")

    bot = AsyncMock()
    bot.get_chat_member = AsyncMock(side_effect=fake_member)

    res = await subscription_service.check_user_subscription(bot, 1001, [ch1, ch2])
    assert res.is_subscribed is False
    assert res.missing_channels == [ch2]


@pytest.mark.asyncio
async def test_two_channels_user_joined_both():
    """5. User joined both channels -> access granted."""
    ch1 = FSubChannel(slot=1, channel_id=-100111, title="Ch1", invite_url="https://t.me/ch1")
    ch2 = FSubChannel(slot=2, channel_id=-100222, title="Ch2", invite_url="https://t.me/ch2")

    bot = AsyncMock()
    bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="member"))

    res = await subscription_service.check_user_subscription(bot, 1001, [ch1, ch2])
    assert res.is_subscribed is True
    assert res.missing_channels == []


@pytest.mark.asyncio
async def test_telegram_api_failure_fails_closed():
    """8. Telegram membership API failure -> fail closed (do NOT grant access)."""
    ch1 = FSubChannel(slot=1, channel_id=-100111, title="Ch1", invite_url="https://t.me/ch1")
    bot = AsyncMock()
    bot.get_chat_member = AsyncMock(
        side_effect=TelegramBadRequest(method=MagicMock(), message="Chat not found")
    )

    res = await subscription_service.check_user_subscription(bot, 1001, [ch1])
    assert res.is_subscribed is False
    assert res.api_error is True
    assert res.error_message is not None


# ==============================================================================
# 9-10: Channel Configuration & Removal Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_invalid_channel_configuration_rejected():
    """9. Invalid channel configuration -> rejected and NOT saved."""
    session = InMemorySettingsSession()
    bot = AsyncMock()
    bot.get_me = AsyncMock(return_value=SimpleNamespace(id=999999))

    # Bad ID (positive / non-numeric)
    ok, _, _ = await subscription_service.configure_fsub_channel(session, bot, 1, "not_an_id", 777)
    assert ok is False
    assert await subscription_service.get_configured_channels(session) == []

    ok, _, _ = await subscription_service.configure_fsub_channel(session, bot, 1, "123456", 777)
    assert ok is False

    # Unreachable chat
    bot.get_chat = AsyncMock(side_effect=TelegramBadRequest(method=MagicMock(), message="chat not found"))
    ok, _, _ = await subscription_service.configure_fsub_channel(session, bot, 1, "-1001234567890", 777)
    assert ok is False
    assert await subscription_service.get_configured_channels(session) == []

    # Bot is not admin in channel
    bot.get_chat = AsyncMock(return_value=SimpleNamespace(id=-1001234567890, type="channel", title="Priv", username=None, invite_link=None))
    bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="member"))
    ok, msg, _ = await subscription_service.configure_fsub_channel(session, bot, 1, "-1001234567890", 777)
    assert ok is False
    assert "administrator" in msg.lower()
    assert await subscription_service.get_configured_channels(session) == []

    # Invite link creation failure for private channel
    bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="administrator"))
    bot.create_chat_invite_link = AsyncMock(
        side_effect=TelegramBadRequest(method=MagicMock(), message="not enough rights")
    )
    ok, _, _ = await subscription_service.configure_fsub_channel(session, bot, 1, "-1001234567890", 777)
    assert ok is False
    assert await subscription_service.get_configured_channels(session) == []


@pytest.mark.asyncio
async def test_configure_and_remove_channel_updates_immediately():
    """10. Removing a channel immediately updates requirements."""
    session = InMemorySettingsSession()
    bot = AsyncMock()
    bot.get_me = AsyncMock(return_value=SimpleNamespace(id=999999))
    bot.get_chat = AsyncMock(
        return_value=SimpleNamespace(
            id=-1001234567890, type="channel", title="Malayalam Updates", username="mallu_updates", invite_link=None
        )
    )
    bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="administrator"))
    bot.create_chat_invite_link = AsyncMock(
        return_value=SimpleNamespace(invite_link="https://t.me/+request-approval")
    )

    ok, _, ch = await subscription_service.configure_fsub_channel(
        session, bot, 1, "-1001234567890", actor_telegram_id=777
    )
    assert ok is True
    assert ch is not None
    assert ch.invite_url == "https://t.me/+request-approval"
    bot.create_chat_invite_link.assert_awaited_once_with(
        chat_id=-1001234567890, creates_join_request=True
    )
    assert len(await subscription_service.get_configured_channels(session)) == 1

    ok_rem, _ = await subscription_service.remove_fsub_channel(session, 1, actor_telegram_id=777)
    assert ok_rem is True
    assert await subscription_service.get_configured_channels(session) == []


# ==============================================================================
# 6, 7, 11, 12, 13, 14: End-to-End Router, Middleware, Callback & Admin Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_start_ui_for_unsubscribed_and_subscribed_users():
    """/start always shows the menu; FSub appears only after a protected action."""
    dp, root, bot, sent, _ = _setup_dp()
    ch1 = FSubChannel(slot=1, channel_id=-100111, title="Mallu Ch1", invite_url="https://t.me/mallu1")

    try:
        # A new user sees the welcome menu before any subscription prompt.
        bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="left"))
        session = InMemorySettingsSession()
        with (
            patch("app.handlers.menu.get_session", side_effect=lambda: _session_ctx(session)),
            patch("app.handlers.menu.user_service.upsert_user", AsyncMock()),
            patch("app.handlers.menu.admin_service.is_admin", AsyncMock(return_value=False)),
            patch("app.handlers.subscription.get_session", side_effect=lambda: _session_ctx(session)),
            patch("app.middlewares.subscription.get_session", side_effect=lambda: _session_ctx(session)),
            patch("app.services.subscription_service.get_configured_channels", AsyncMock(return_value=[ch1])),
        ):
            await dp.feed_update(bot, _make_msg(1001, "/start", 1))
            assert len(sent) == 1
            assert isinstance(sent[0]["reply_markup"], ReplyKeyboardMarkup)
            assert "Welcome!" in sent[0]["text"]
            bot.get_chat_member.assert_not_awaited()

            # FSub is shown only after the user tries to browse.
            sent.clear()
            await dp.feed_update(bot, _make_msg(1001, BTN_MALAYALAM_LATEST, 2))
            assert len(sent) == 1
            assert isinstance(sent[0]["reply_markup"], InlineKeyboardMarkup)
            btn_texts = [b.text for row in sent[0]["reply_markup"].inline_keyboard for b in row]
            assert "📢 Request to Join Channel 1" in btn_texts

        # Subscribed users also get the same welcome menu on /start.
        sent.clear()
        bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="member"))
        with (
            patch("app.handlers.menu.get_session", side_effect=lambda: _session_ctx(session)),
            patch("app.handlers.menu.user_service.upsert_user", AsyncMock()),
            patch("app.handlers.menu.admin_service.is_admin", AsyncMock(return_value=False)),
            patch("app.handlers.subscription.get_session", side_effect=lambda: _session_ctx(session)),
            patch("app.services.subscription_service.get_configured_channels", AsyncMock(return_value=[ch1])),
        ):
            await dp.feed_update(bot, _make_msg(1002, "/start", 2))
            assert len(sent) == 1
            assert isinstance(sent[0]["reply_markup"], ReplyKeyboardMarkup)
    finally:
        _detach(root)


@pytest.mark.asyncio
async def test_user_leaves_channel_after_start_and_is_blocked():
    """6. User leaves a required channel after previously passing /start -> protected action is denied."""
    dp, root, bot, sent, _ = _setup_dp()
    ch1 = FSubChannel(slot=1, channel_id=-100111, title="Mallu Ch1", invite_url="https://t.me/mallu1")
    session = InMemorySettingsSession()
    uid = 2002

    try:
        # /start displays the menu regardless; protected actions recheck current membership.
        bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="member"))
        with (
            patch("app.handlers.menu.get_session", side_effect=lambda: _session_ctx(session)),
            patch("app.handlers.menu.user_service.upsert_user", AsyncMock()),
            patch("app.handlers.menu.admin_service.is_admin", AsyncMock(return_value=False)),
            patch("app.handlers.subscription.get_session", side_effect=lambda: _session_ctx(session)),
            patch("app.middlewares.subscription.get_session", side_effect=lambda: _session_ctx(session)),
            patch("app.services.subscription_service.get_configured_channels", AsyncMock(return_value=[ch1])),
        ):
            await dp.feed_update(bot, _make_msg(uid, "/start", 1))
            assert isinstance(sent[-1]["reply_markup"], ReplyKeyboardMarkup)

            # Step 2: User leaves the channel, then taps "🎬 Malayalam Latest Movies"
            sent.clear()
            bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="left"))
            await dp.feed_update(bot, _make_msg(uid, BTN_MALAYALAM_LATEST, 2))
            assert len(sent) == 1
            assert isinstance(sent[0]["reply_markup"], InlineKeyboardMarkup)
            assert "Malayalam Movie Catalogue" in sent[0]["text"]
    finally:
        _detach(root)


@pytest.mark.asyncio
async def test_verify_callback_retry_and_success_and_wrong_user():
    """7. Verify callback retries correctly, rejects wrong user, and grants Main Menu on join."""
    dp, root, bot, sent, callbacks = _setup_dp()
    ch1 = FSubChannel(slot=1, channel_id=-100111, title="Mallu Ch1", invite_url="https://t.me/mallu1")
    session = InMemorySettingsSession()
    uid = 3003

    try:
        with (
            patch("app.handlers.subscription.get_session", side_effect=lambda: _session_ctx(session)),
            patch("app.handlers.subscription.admin_service.is_admin", AsyncMock(return_value=False)),
            patch("app.services.subscription_service.get_configured_channels", AsyncMock(return_value=[ch1])),
        ):
            # Wrong user clicks button
            await dp.feed_update(bot, _make_cb(user_id=9999, data=f"{FSUB_JOIN_PREFIX}{uid}", update_id=10))
            assert "not for you" in callbacks[-1]["text"].lower()

            # Still not subscribed -> retry prompt
            bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="left"))
            await dp.feed_update(bot, _make_cb(user_id=uid, data=f"{FSUB_JOIN_PREFIX}{uid}", update_id=11))
            assert "auto" in callbacks[-1]["text"].lower()

            # User joins -> verification succeeds and Main Menu is sent
            sent.clear()
            bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="member"))
            await dp.feed_update(bot, _make_cb(user_id=uid, data=f"{FSUB_JOIN_PREFIX}{uid}", update_id=12))
            assert "verified" in callbacks[-1]["text"].lower()
            assert any(isinstance(m.get("reply_markup"), ReplyKeyboardMarkup) for m in sent)
    finally:
        _detach(root)


@pytest.mark.asyncio
async def test_unauthorized_user_cannot_configure_fsub():
    """11. Unauthorized users cannot configure Force Subscribe channels."""
    dp, root, bot, sent, _ = _setup_dp()
    session = InMemorySettingsSession()

    try:
        with (
            patch("app.handlers.subscription.get_session", side_effect=lambda: _session_ctx(session)),
            patch("app.core.guards.admin_service.get_admin", AsyncMock(return_value=None)),
            patch("app.core.guards.audit_service.log_audit_event", AsyncMock()),
        ):
            await dp.feed_update(bot, _make_msg(5555, "/fsub1 -1001234567890", 20))
            assert any("don't have permission" in (m.get("text") or "").lower() for m in sent)
    finally:
        _detach(root)


@pytest.mark.asyncio
async def test_fsm_flows_functional_when_subscribed_and_blocked_when_unsubscribed():
    """12. FSM flows (Movie Request) remain functional when subscribed and blocked when unsubscribed."""
    dp, root, bot, sent, _ = _setup_dp()
    ch1 = FSubChannel(slot=1, channel_id=-100111, title="Mallu Ch1", invite_url="https://t.me/mallu1")
    session = InMemorySettingsSession()
    uid = 4004

    try:
        with (
            patch("app.handlers.menu.get_session", side_effect=lambda: _session_ctx(session)),
            patch("app.handlers.menu.user_service.upsert_user", AsyncMock()),
            patch("app.handlers.menu.admin_service.is_admin", AsyncMock(return_value=False)),
            patch("app.handlers.subscription.get_session", side_effect=lambda: _session_ctx(session)),
            patch("app.middlewares.subscription.get_session", side_effect=lambda: _session_ctx(session)),
            patch("app.services.subscription_service.get_configured_channels", AsyncMock(return_value=[ch1])),
        ):
            # Subscribed: start and enter Movie Request FSM
            bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="member"))
            await dp.feed_update(bot, _make_msg(uid, "/start", 30))
            sent.clear()
            await dp.feed_update(bot, _make_msg(uid, BTN_MOVIE_REQUEST, 31))
            assert any("enter the movie name" in (m.get("text") or "").lower() for m in sent)

            # User leaves channel mid-FSM -> next FSM step is blocked!
            sent.clear()
            bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="left"))
            await dp.feed_update(bot, _make_msg(uid, "Manichitrathazhu", 32))
            assert len(sent) == 1
            assert isinstance(sent[0]["reply_markup"], InlineKeyboardMarkup)
    finally:
        _detach(root)


@pytest.mark.asyncio
async def test_admin_panel_remains_accessible_with_fsub_active():
    """13. Admin panel remains accessible to authorized admins even with FSub active."""
    dp, root, bot, sent, _ = _setup_dp()
    admin_obj = Admin(id=1, telegram_id=7777, role=AdminRole.OWNER.value, is_active=True)
    session = InMemorySettingsSession()

    try:
        with (
            patch("app.handlers.admin.get_session", side_effect=lambda: _session_ctx(session)),
            patch("app.core.guards.admin_service.get_admin", AsyncMock(return_value=admin_obj)),
            patch("app.handlers.admin.audit_service.log_audit_event", AsyncMock()),
        ):
            await dp.feed_update(bot, _make_msg(7777, "/admin", 40))
            assert any("admin control panel" in (m.get("text") or "").lower() for m in sent)
    finally:
        _detach(root)
