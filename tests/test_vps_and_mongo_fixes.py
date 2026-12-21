"""Regression tests for MongoSession edge cases, logging safety, and VPS config."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import false, true, update

from app.core.config import ConfigError, get_settings
from app.core.logging import SensitiveDataFilter
from app.database import mongo_session
from app.database.models.bot_instance import BotInstance
from app.database.models.broadcast import BroadcastJob
from app.services import request_timing
from tests.conftest import get_settings_clear_cache


def test_filter_escapes_startswith_regex_and_handles_boolean_literals() -> None:
    expr = BotInstance.bot_username.startswith("test.bot+(1)")
    assert mongo_session._filter(expr) == {"bot_username": {"$regex": r"^test\.bot\+\(1\)"}}
    assert mongo_session._filter(true()) == {}
    assert mongo_session._filter(false()) == {"_id": {"$exists": False}}


def test_update_translates_boolean_literals_and_unsets_broadcast_active_slot() -> None:
    async def run() -> None:
        calls: list[tuple[dict, dict]] = []

        class _FakeCollection:
            async def update_many(self, query, update_doc):
                calls.append((query, update_doc))
                return type("R", (), {"modified_count": 1})()

        class _FakeDB:
            def __getitem__(self, _name):
                return _FakeCollection()

        session = mongo_session.MongoSession()
        with patch.object(mongo_session, "get_database", return_value=_FakeDB()):
            await session.execute(
                update(BotInstance)
                .where(BotInstance.is_active.is_(True))
                .values(is_active=false())
            )
            await session.execute(
                update(BroadcastJob)
                .where(BroadcastJob.active_slot == 1)
                .values(status="CANCELLED", active_slot=None)
            )
        assert calls[0] == ({"is_active": True}, {"$set": {"is_active": False}})
        assert calls[1] == (
            {"active_slot": 1},
            {"$set": {"status": "CANCELLED"}, "$unset": {"active_slot": ""}},
        )

    asyncio.run(run())


def test_tracked_write_unsets_removed_active_slot() -> None:
    async def run() -> None:
        update_one = AsyncMock()

        class _FakeCollection:
            async def update_one(self, query, update_doc):
                await update_one(query, update_doc)

        class _FakeDB:
            def __getitem__(self, _name):
                return _FakeCollection()

        session = mongo_session.MongoSession()
        job = BroadcastJob(
            job_id="job-1",
            message_text="hi",
            created_by=1,
            status="RUNNING",
            active_slot=1,
            created_at=datetime.now(UTC),
        )
        session._track(job)
        job.status = "CANCELLED"
        job.active_slot = None
        with patch.object(mongo_session, "get_database", return_value=_FakeDB()):
            await session._write()
        update_one.assert_awaited_once()
        query, update_doc = update_one.await_args.args
        assert query == {"job_id": "job-1"}
        assert update_doc["$set"]["status"] == "CANCELLED"
        assert update_doc["$unset"] == {"active_slot": ""}

    asyncio.run(run())


def test_sensitive_data_filter_handles_non_string_record_msg() -> None:
    flt = SensitiveDataFilter()
    record = logging.LogRecord(
        name="test",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg=RuntimeError("invalid token: 123456"),
        args=(),
        exc_info=None,
    )
    assert flt.filter(record) is True
    assert "[details redacted]" in record.msg
    assert "123456" not in record.msg


def test_vps_settings_defaults_and_validation(monkeypatch: pytest.MonkeyPatch, valid_env) -> None:
    settings = get_settings()
    assert settings.PORT == 8000
    assert settings.HEALTH_HOST == "0.0.0.0"
    assert settings.HEALTH_CHECK_ENABLED is True
    assert settings.BOT_TIMING_ENABLED is False

    monkeypatch.setenv("HEALTH_HOST", "   ")
    get_settings_clear_cache()
    with pytest.raises(ConfigError):
        get_settings()

    monkeypatch.setenv("HEALTH_HOST", "127.0.0.1")
    monkeypatch.setenv("PORT", "8085")
    monkeypatch.setenv("BOT_TIMING_ENABLED", "true")
    get_settings_clear_cache()
    settings = get_settings()
    assert settings.HEALTH_HOST == "127.0.0.1"
    assert settings.PORT == 8085
    assert settings.BOT_TIMING_ENABLED is True


def test_set_timing_enabled_toggles_runtime_flag() -> None:
    original = request_timing.timing_enabled()
    try:
        request_timing.set_timing_enabled(True)
        assert request_timing.timing_enabled() is True
        request_timing.set_timing_enabled(False)
        assert request_timing.timing_enabled() is False
    finally:
        request_timing.set_timing_enabled(original)


def test_caption_template_replaces_file_name_and_preserves_newlines() -> None:
    from types import SimpleNamespace

    from aiogram.filters import CommandObject

    from app.handlers import admin_runtime
    from app.services import media_service

    template = "{file_name}\n\nJOIN OUR CHANNEL"

    # Full template replacement with multiline text and literal braces kept safe.
    assert (
        media_service.build_media_delivery_caption(
            "Old caption",
            custom_caption=template,
            file_name="Premalu.2024.1080p.mkv",
        )
        == "Premalu.2024.1080p.mkv\n\nJOIN OUR CHANNEL"
    )
    assert (
        media_service.build_media_delivery_caption(
            "Premalu (2024)",
            custom_caption="{file_name}\n\nJOIN {OUR} CHANNEL",
            file_name=None,
        )
        == "Premalu (2024)\n\nJOIN {OUR} CHANNEL"
    )
    assert (
        media_service.build_media_delivery_caption(
            "",
            custom_caption=template,
            file_name=None,
        )
        == "JOIN OUR CHANNEL"
    )
    truncated = media_service.build_media_delivery_caption(
        "ignored",
        custom_caption=template,
        file_name="X" * 200 + ".mkv",
        max_length=60,
    )
    assert truncated is not None
    assert len(truncated) <= 60
    assert truncated.endswith("\n\nJOIN OUR CHANNEL")

    # Verify /setcaption saves multiline template and sends preview, and send_media_item uses file_name.
    async def run() -> None:
        saved: dict[str, str] = {}
        answers: list[str] = []

        class _SessionCtx:
            async def __aenter__(self):
                return object()

            async def __aexit__(self, *_args):
                return False

        async def _fake_save(_session, *, key, value, description, updated_by):
            saved[key] = value

        async def _fake_answer(text, **_kwargs):
            answers.append(text)

        msg = SimpleNamespace(
            from_user=SimpleNamespace(id=101),
            bot=SimpleNamespace(),
            answer=_fake_answer,
        )
        cmd = CommandObject(prefix="/", command="setcaption", args=template)
        original_override = media_service._delivery_caption_override
        try:
            with (
                patch.object(admin_runtime, "get_session", return_value=_SessionCtx()),
                patch.object(
                    admin_runtime,
                    "guard_admin",
                    AsyncMock(return_value=SimpleNamespace(telegram_id=101)),
                ),
                patch.object(admin_runtime, "save_runtime_setting", _fake_save),
                patch.object(admin_runtime, "enqueue_admin_log"),
            ):
                await admin_runtime.cmd_setcaption(msg, cmd)

            assert saved["delivery_caption"] == template
            assert media_service._delivery_caption_override == template
            assert "Preview:" in answers[0]
            assert "Example.Movie.2026.1080p.mkv" in answers[0]
            assert "JOIN OUR CHANNEL" in answers[0]

            bot = SimpleNamespace(send_document=AsyncMock())
            item = SimpleNamespace(
                movie_id=1,
                id=2,
                file_name="Aavesham.2024.720p.mkv",
                media_type="document",
                telegram_file_id="FILE123",
                caption="Original upload caption",
                storage_channel_id=None,
                storage_message_id=None,
            )
            assert await media_service.send_media_item(bot, 999, item) is True
            bot.send_document.assert_awaited_once_with(
                chat_id=999,
                document="FILE123",
                caption="Aavesham.2024.720p.mkv\n\nJOIN OUR CHANNEL",
            )
        finally:
            media_service.set_delivery_caption_override(original_override)

    asyncio.run(run())
