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


def test_mongo_fsm_storage_persists_isolates_and_clears() -> None:
    from aiogram.fsm.storage.base import StorageKey

    from app.services import mongo_fsm_storage

    store: dict[str, dict] = {}

    class _FakeCol:
        async def find_one(self, query, _proj=None):
            doc = store.get(query["key"])
            return dict(doc) if doc is not None else None

        async def update_one(self, query, update_doc, upsert=False):
            key = query["key"]
            if key not in store:
                if not upsert:
                    return
                store[key] = dict(update_doc.get("$setOnInsert", {}))
            store[key].update(update_doc.get("$set", {}))

        async def delete_one(self, query):
            store.pop(query["key"], None)

    class _FakeDB:
        def __getitem__(self, _name):
            return _FakeCol()

    async def run() -> None:
        storage = mongo_fsm_storage.MongoFSMStorage()
        k1 = StorageKey(bot_id=111, chat_id=1, user_id=1)
        k2 = StorageKey(bot_id=222, chat_id=1, user_id=1)
        with patch.object(mongo_fsm_storage, "get_database", return_value=_FakeDB()):
            await storage.set_state(k1, "CatalogueStates:BROWSING_YEAR")
            await storage.set_data(k1, {"category_id": 1, "displayed_years": {"📅 2026": 2026}})
            assert await storage.get_state(k1) == "CatalogueStates:BROWSING_YEAR"
            assert (await storage.get_data(k1))["category_id"] == 1
            # Isolated per bot_id.
            assert await storage.get_state(k2) is None
            assert await storage.get_data(k2) == {}
            # Clearing both state and data removes the document.
            await storage.set_state(k1, None)
            await storage.set_data(k1, {})
            assert store == {}

    asyncio.run(run())


def test_mongo_session_track_returns_canonical_instance() -> None:
    from app.database.models.movie import Movie

    async def run() -> None:
        update_one = AsyncMock()

        class _FakeCol:
            async def find_one(self, _query):
                return {"id": 7, "title": "Premalu", "is_active": True, "category_id": 1}

            async def update_one(self, query, update_doc):
                await update_one(query, update_doc)

        class _FakeDB:
            def __getitem__(self, _name):
                return _FakeCol()

        session = mongo_session.MongoSession()
        with patch.object(mongo_session, "get_database", return_value=_FakeDB()):
            m1 = await session.get(Movie, 7)
            m2 = await session.get(Movie, 7)
            assert m1 is m2
            m2.is_active = False
            await session._write()
        update_one.assert_awaited_once()
        assert update_one.await_args.args[1]["$set"]["is_active"] is False

    asyncio.run(run())


def test_fsub_rotation_handles_dict_rows_and_api_error_excludes_confirmed() -> None:
    from datetime import timedelta

    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import GetChatMember

    from app.services import subscription_service

    now = datetime.now(UTC)
    docs = [
        {"key": "fsub_channel_1_id", "value": "-1001"},
        {"key": "fsub_channel_1_title", "value": "Main"},
        {"key": "fsub_channel_1_url", "value": "https://t.me/+main"},
        {"key": "fsub_channel_1_secondary_id", "value": "-1002"},
        {"key": "fsub_channel_1_secondary_title", "value": "Fallback"},
        {"key": "fsub_channel_1_secondary_url", "value": "https://t.me/+fb"},
        {"key": "fsub_channel_1_request_threshold", "value": "1"},
        {"key": "fsub_channel_1_configured_at", "value": (now - timedelta(hours=1)).isoformat()},
    ]
    updates: list[tuple[dict, dict]] = []

    class _FakeCursor:
        def __init__(self, rows):
            self._rows = rows

        async def to_list(self, _n):
            return list(self._rows)

    class _FakeSettings:
        def find(self, _query):
            return _FakeCursor(docs)

        async def update_one(self, query, update_doc, upsert=False):
            updates.append((query, update_doc))

    class _FakeStatus:
        async def count_documents(self, _query):
            return 1

    class _FakeDB:
        settings = _FakeSettings()
        user_fsub_status = _FakeStatus()

    async def run() -> None:
        with (
            patch.object(subscription_service, "get_database", return_value=_FakeDB()),
            patch.object(subscription_service, "next_id", AsyncMock(return_value=99)),
        ):
            assert await subscription_service.maybe_rotate_fsub_channel(None, 1, -1001) is True
        promoted = {q["key"]: u["$set"]["value"] for q, u in updates if "$set" in u}
        assert promoted["fsub_channel_1_id"] == "-1002"
        assert promoted["fsub_channel_1_url"] == "https://t.me/+fb"
        assert promoted["fsub_channel_1_secondary_id"] == ""

    asyncio.run(run())

    c1 = subscription_service.FSubChannel(slot=1, channel_id=-1001, title="C1", invite_url="https://t.me/+1")
    c2 = subscription_service.FSubChannel(slot=2, channel_id=-1002, title="C2", invite_url="https://t.me/+2")
    err = TelegramBadRequest(method=GetChatMember(chat_id=-1002, user_id=5), message="bad")
    res = subscription_service._build_subscription_result(
        [c1, c2], [c2], {-1002: err}, requested_channel_ids={-1001}, user_id=5
    )
    assert res.api_error is True
    assert [c.channel_id for c in res.missing_channels] == [-1002]


def test_stale_year_button_gives_friendly_expired_message() -> None:
    from types import SimpleNamespace

    from app.handlers import menu

    async def run() -> None:
        answers: list[str] = []

        async def _answer(text, **_kwargs):
            answers.append(text)

        msg = SimpleNamespace(
            text="📅 2026",
            from_user=SimpleNamespace(id=10),
            bot=SimpleNamespace(_public_clone=False),
            answer=_answer,
        )
        with patch.object(menu, "_is_user_admin", AsyncMock(return_value=False)):
            await menu.menu_unrecognized_input(msg, SimpleNamespace())
        assert "expired" in answers[0].lower()
        assert "Typing a movie title" not in answers[0]

    asyncio.run(run())


def test_log_channel_worker_falls_back_to_plain_text_on_bad_request() -> None:
    from types import SimpleNamespace

    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import SendMessage

    from app.services import log_channel_service

    async def run() -> None:
        calls: list[dict] = []

        async def _send_message(**kwargs):
            calls.append(kwargs)
            if kwargs.get("parse_mode") == "HTML":
                raise TelegramBadRequest(method=SendMessage(chat_id=-1, text="x"), message="bad html")

        bot = SimpleNamespace(send_message=_send_message)
        log_channel_service.initialize_log_channel(bot, -100123)
        assert log_channel_service.enqueue_admin_log(bot, "<b>broken") is True
        stop = asyncio.Event()
        task = asyncio.create_task(log_channel_service.run_log_channel_worker(bot, stop))
        await asyncio.sleep(0.05)
        stop.set()
        await task
        assert len(calls) == 2
        assert calls[0]["parse_mode"] == "HTML"
        assert calls[1]["parse_mode"] is None

    asyncio.run(run())


def test_add_movie_and_request_reject_navigation_buttons_as_title() -> None:
    from types import SimpleNamespace

    from app.handlers import admin_movie, movie_request

    async def run() -> None:
        answers: list[str] = []

        async def _answer(text, **_kwargs):
            answers.append(text)

        class _SessionCtx:
            async def __aenter__(self):
                return object()

            async def __aexit__(self, *_args):
                return False

        msg = SimpleNamespace(
            text="⬅️ Go Back",
            from_user=SimpleNamespace(id=101),
            answer=_answer,
        )
        state = SimpleNamespace(update_data=AsyncMock(), set_state=AsyncMock())

        with (
            patch.object(admin_movie, "get_session", return_value=_SessionCtx()),
            patch.object(
                admin_movie,
                "guard_admin",
                AsyncMock(return_value=SimpleNamespace(telegram_id=101)),
            ),
        ):
            await admin_movie.process_movie_title(msg, state)

        assert "menu button" in answers[0].lower()
        state.update_data.assert_not_awaited()
        state.set_state.assert_not_awaited()

        answers.clear()
        await movie_request.handle_request_title(msg, state)
        assert "menu button" in answers[0].lower()
        state.update_data.assert_not_awaited()

    asyncio.run(run())
