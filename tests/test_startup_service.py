"""Tests for restart notifications sent to active bot administrators."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services import startup_service


class _SessionContext:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, exc_type, exc, tb):
        return False


@pytest.mark.asyncio
async def test_startup_notification_is_sent_to_each_active_admin(monkeypatch):
    bot = SimpleNamespace(send_message=AsyncMock())
    admins = [SimpleNamespace(telegram_id=101), SimpleNamespace(telegram_id=202)]
    monkeypatch.setattr(startup_service, "get_session", lambda: _SessionContext())
    monkeypatch.setattr(startup_service.admin_service, "list_admins", AsyncMock(return_value=admins))

    await startup_service.notify_admins_bot_restarted(bot)

    assert bot.send_message.await_count == 2
    bot.send_message.assert_any_await(
        chat_id=101,
        text="✅ <b>Bot restarted</b>\nThe bot is back online.",
    )
    bot.send_message.assert_any_await(
        chat_id=202,
        text="✅ <b>Bot restarted</b>\nThe bot is back online.",
    )
    startup_service.admin_service.list_admins.assert_awaited_once()


@pytest.mark.asyncio
async def test_one_admin_delivery_failure_does_not_block_other_notifications(monkeypatch):
    async def send_message(*, chat_id, text):
        if chat_id == 101:
            raise RuntimeError("blocked by recipient")

    bot = SimpleNamespace(send_message=AsyncMock(side_effect=send_message))
    admins = [SimpleNamespace(telegram_id=101), SimpleNamespace(telegram_id=202)]
    monkeypatch.setattr(startup_service, "get_session", lambda: _SessionContext())
    monkeypatch.setattr(startup_service.admin_service, "list_admins", AsyncMock(return_value=admins))

    await startup_service.notify_admins_bot_restarted(bot)

    assert bot.send_message.await_count == 2
    bot.send_message.assert_any_await(chat_id=202, text="✅ <b>Bot restarted</b>\nThe bot is back online.")
