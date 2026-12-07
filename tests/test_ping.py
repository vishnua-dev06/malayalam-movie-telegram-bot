from __future__ import annotations

from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.handlers import setup_controller_routers, setup_public_routers
from app.handlers import basic
from app.middlewares.subscription import _EXEMPT


def _contains_router(root, name: str) -> bool:
    return root.name == name or any(_contains_router(child, name) for child in root.sub_routers)


def test_ping_router_is_registered_for_public_and_controller_bots():
    assert _contains_router(setup_public_routers(), "ping")
    assert _contains_router(setup_controller_routers(), "ping")
    assert any(handler.callback is basic.cmd_ping for handler in basic.ping_router.message.handlers)


def test_ping_is_exempt_from_force_subscribe():
    assert "/ping" in _EXEMPT


def _make_message(user_id: int = 42, *, clone: bool = False):
    sent = SimpleNamespace(edit_text=AsyncMock())
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=user_id),
        bot=SimpleNamespace(_public_clone=clone),
        answer=AsyncMock(return_value=sent),
    )
    return message, sent


@pytest.mark.asyncio
async def test_ping_cooldown_suppresses_repeat_api_calls(monkeypatch):
    monkeypatch.setattr(basic, "_PING_COOLDOWNS", OrderedDict())
    message, sent = _make_message()

    await basic.cmd_ping(message)
    await basic.cmd_ping(message)

    message.answer.assert_awaited_once_with("Pinging…")
    sent.edit_text.assert_awaited_once()


@pytest.mark.asyncio
async def test_ping_does_not_access_database_or_membership(monkeypatch):
    from app.database import connection

    monkeypatch.setattr(basic, "_PING_COOLDOWNS", OrderedDict())
    db_access = AsyncMock(side_effect=AssertionError("database access from /ping"))
    monkeypatch.setattr(connection, "get_session", db_access)
    message, sent = _make_message(clone=True)

    await basic.cmd_ping(message)

    db_access.assert_not_awaited()
    report = sent.edit_text.await_args.args[0]
    assert "public clone" in report
    assert "not your own connection ping" in report
    assert not hasattr(message.bot, "get_chat_member")

