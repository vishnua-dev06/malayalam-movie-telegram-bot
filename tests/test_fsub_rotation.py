"""Regression coverage for request-count FSub fallback rotation using MongoDB."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.database.connection import get_session
from app.services.subscription_service import maybe_rotate_fsub_channel


@pytest.mark.asyncio
async def test_threshold_promotes_fallback_only_for_matching_active_channel(mongomock_db):
    slot = 1
    since = datetime.now(timezone.utc) - timedelta(days=1)
    settings_docs = [
        ("fsub_channel_1_id", "-1001"),
        ("fsub_channel_1_title", "Primary"),
        ("fsub_channel_1_url", "https://t.me/primary"),
        ("fsub_channel_1_secondary_id", "-1002"),
        ("fsub_channel_1_secondary_title", "Backup"),
        ("fsub_channel_1_secondary_url", "https://t.me/backup"),
        ("fsub_channel_1_request_threshold", "2"),
        ("fsub_channel_1_configured_at", since.isoformat()),
    ]
    await mongomock_db.settings.insert_many(
        [{"key": k, "value": v} for k, v in settings_docs]
    )
    # Seed 2 confirmed join requests for -1001 since configured_at
    now = datetime.now(timezone.utc)
    await mongomock_db.user_fsub_status.insert_many(
        [
            {"telegram_id": 101, "channel_id": -1001, "status": "CONFIRMED", "updated_at": now},
            {"telegram_id": 102, "channel_id": -1001, "status": "CONFIRMED", "updated_at": now},
        ]
    )

    async with get_session() as session:
        assert not await maybe_rotate_fsub_channel(session, slot, -1009)
        doc = await mongomock_db.settings.find_one({"key": "fsub_channel_1_id"})
        assert doc["value"] == "-1001"

        assert await maybe_rotate_fsub_channel(session, slot, -1001)
        doc_id = await mongomock_db.settings.find_one({"key": "fsub_channel_1_id"})
        doc_title = await mongomock_db.settings.find_one({"key": "fsub_channel_1_title"})
        doc_sec = await mongomock_db.settings.find_one({"key": "fsub_channel_1_secondary_id"})
        assert doc_id["value"] == "-1002"
        assert doc_title["value"] == "Backup"
        assert doc_sec["value"] == ""
