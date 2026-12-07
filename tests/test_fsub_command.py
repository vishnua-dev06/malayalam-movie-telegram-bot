"""Regression tests for /fsub1 and /fsub2 command argument parsing.

Covers:
- /fsub1 -1003947267347          → parsed correctly, channel configured
- /fsub2 -1003947267347          → parsed correctly, channel configured
- /fsub1 (no arg)                → returns usage message
- /fsub1@BotUsername -100...     → parsed correctly despite bot mention suffix
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram import Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Chat, Message, Update, User

from app.core.constants import AdminRole
from app.database.models import Admin, Setting
from app.handlers import setup_routers


# ==============================================================================
# Helpers — reused from test_force_subscribe.py patterns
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
    """Minimal async session stub for Setting objects."""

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


def _setup_dp():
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
    bot.send_message = AsyncMock(side_effect=lambda **kw: sent.append({"method": "SendMessage", **kw}))
    bot.get_me = AsyncMock(return_value=SimpleNamespace(id=999999, username="testbot"))
    bot.get_chat_member = AsyncMock()
    bot.get_chat = AsyncMock()
    bot.create_chat_invite_link = AsyncMock(
        return_value=SimpleNamespace(invite_link="https://t.me/+request-approval")
    )
    bot.session = MagicMock()
    bot.session.close = AsyncMock()
    # Needed for Command filter mention validation (/cmd@botname ...)
    bot.usernames = AsyncMock(return_value=["testbot"])
    return dp, root, bot, sent


def _detach(root) -> None:
    for sub in list(root.sub_routers):
        sub._parent_router = None
    root._parent_router = None


OWNER_ADMIN = Admin(id=1, telegram_id=8888, role=AdminRole.OWNER.value, is_active=True)
TARGET_CHANNEL_ID = "-1003947267347"


# ==============================================================================
# Test: /fsub1 -1003947267347 — argument parsed correctly
# ==============================================================================


@pytest.mark.asyncio
async def test_fsub1_with_channel_id_argument():
    """/fsub1 -1003947267347 should configure channel 1 successfully."""
    dp, root, bot, sent = _setup_dp()
    session = InMemorySettingsSession()

    # Bot can access the channel; bot is an admin there
    bot.get_chat = AsyncMock(
        return_value=SimpleNamespace(
            id=int(TARGET_CHANNEL_ID),
            type="channel",
            title="Test FSub Channel",
            username="test_fsub_ch",
            invite_link=None,
        )
    )
    bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="administrator"))

    try:
        with (
            patch("app.handlers.subscription.get_session", side_effect=lambda: _session_ctx(session)),
            patch("app.core.guards.admin_service.get_admin", AsyncMock(return_value=OWNER_ADMIN)),
            patch("app.core.guards.audit_service.log_audit_event", AsyncMock()),
        ):
            await dp.feed_update(bot, _make_msg(8888, f"/fsub1 {TARGET_CHANNEL_ID}", 1))

        # Must see a SUCCESS response (✅), NOT the usage message
        assert len(sent) >= 1
        last_text = sent[-1].get("text") or ""
        assert "✅" in last_text, f"Expected success (✅) but got: {last_text!r}"
        assert "Force Subscribe Channel 1 Configured" in last_text
        assert TARGET_CHANNEL_ID in last_text
        bot.create_chat_invite_link.assert_awaited_once_with(
            chat_id=int(TARGET_CHANNEL_ID), creates_join_request=True
        )
    finally:
        _detach(root)


# ==============================================================================
# Test: /fsub2 -1003947267347 — argument parsed correctly for slot 2
# ==============================================================================


@pytest.mark.asyncio
async def test_fsub2_with_channel_id_argument():
    """/fsub2 -1003947267347 should configure channel 2 successfully."""
    dp, root, bot, sent = _setup_dp()
    session = InMemorySettingsSession()

    bot.get_chat = AsyncMock(
        return_value=SimpleNamespace(
            id=int(TARGET_CHANNEL_ID),
            type="channel",
            title="Test FSub Channel 2",
            username="test_fsub_ch2",
            invite_link=None,
        )
    )
    bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="administrator"))

    try:
        with (
            patch("app.handlers.subscription.get_session", side_effect=lambda: _session_ctx(session)),
            patch("app.core.guards.admin_service.get_admin", AsyncMock(return_value=OWNER_ADMIN)),
            patch("app.core.guards.audit_service.log_audit_event", AsyncMock()),
        ):
            await dp.feed_update(bot, _make_msg(8888, f"/fsub2 {TARGET_CHANNEL_ID}", 2))

        assert len(sent) >= 1
        last_text = sent[-1].get("text") or ""
        assert "✅" in last_text, f"Expected success (✅) but got: {last_text!r}"
        assert "Force Subscribe Channel 2 Configured" in last_text
        assert TARGET_CHANNEL_ID in last_text
    finally:
        _detach(root)


# ==============================================================================
# Test: /fsub1 with NO argument — returns usage message
# ==============================================================================


@pytest.mark.asyncio
async def test_fsub1_without_argument_shows_usage():
    """/fsub1 (no argument) should return the usage help message."""
    dp, root, bot, sent = _setup_dp()
    session = InMemorySettingsSession()

    try:
        with (
            patch("app.handlers.subscription.get_session", side_effect=lambda: _session_ctx(session)),
            patch("app.core.guards.admin_service.get_admin", AsyncMock(return_value=OWNER_ADMIN)),
            patch("app.core.guards.audit_service.log_audit_event", AsyncMock()),
        ):
            await dp.feed_update(bot, _make_msg(8888, "/fsub1", 3))

        assert len(sent) >= 1
        last_text = sent[-1].get("text") or ""
        assert "Usage" in last_text, f"Expected usage message but got: {last_text!r}"
        # Must NOT contain ✅ (should not be a success response)
        assert "✅" not in last_text
    finally:
        _detach(root)


# ==============================================================================
# Test: /fsub1@BotUsername -1003947267347 — bot mention suffix handled
# ==============================================================================


@pytest.mark.asyncio
async def test_fsub1_with_bot_username_suffix():
    """/fsub1@testbot -1003947267347 should parse the channel ID correctly."""
    dp, root, bot, sent = _setup_dp()
    session = InMemorySettingsSession()

    bot.get_chat = AsyncMock(
        return_value=SimpleNamespace(
            id=int(TARGET_CHANNEL_ID),
            type="channel",
            title="Mention Test Channel",
            username="mention_test_ch",
            invite_link=None,
        )
    )
    bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="administrator"))

    try:
        with (
            patch("app.handlers.subscription.get_session", side_effect=lambda: _session_ctx(session)),
            patch("app.core.guards.admin_service.get_admin", AsyncMock(return_value=OWNER_ADMIN)),
            patch("app.core.guards.audit_service.log_audit_event", AsyncMock()),
        ):
            # Command with bot username suffix (sent in group chats or via @mention)
            await dp.feed_update(bot, _make_msg(8888, f"/fsub1@testbot {TARGET_CHANNEL_ID}", 4))

        assert len(sent) >= 1
        last_text = sent[-1].get("text") or ""
        assert "✅" in last_text, f"Expected success (✅) but got: {last_text!r}"
        assert "Force Subscribe Channel 1 Configured" in last_text
        assert TARGET_CHANNEL_ID in last_text
    finally:
        _detach(root)
