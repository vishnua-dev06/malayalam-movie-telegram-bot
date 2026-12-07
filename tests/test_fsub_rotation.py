"""Regression coverage for request-count FSub fallback rotation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.database.models.settings import Setting
from app.services.subscription_service import maybe_rotate_fsub_channel


class ScalarRows:
    def __init__(self, rows):
        self.rows = rows

    def scalars(self):
        return self

    def all(self):
        return self.rows


class RotationSession:
    def __init__(self, settings):
        self.settings = {row.key: row for row in settings}

    async def execute(self, statement):
        return ScalarRows(list(self.settings.values()))

    async def scalar(self, statement):
        return 2

    def add(self, row):
        self.settings[row.key] = row


@pytest.mark.asyncio
async def test_threshold_promotes_fallback_only_for_matching_active_channel():
    slot = 1
    since = datetime.now(timezone.utc) - timedelta(days=1)
    session = RotationSession(
        [
            Setting(key="fsub_channel_1_id", value="-1001"),
            Setting(key="fsub_channel_1_title", value="Primary"),
            Setting(key="fsub_channel_1_url", value="https://t.me/primary"),
            Setting(key="fsub_channel_1_secondary_id", value="-1002"),
            Setting(key="fsub_channel_1_secondary_title", value="Backup"),
            Setting(key="fsub_channel_1_secondary_url", value="https://t.me/backup"),
            Setting(key="fsub_channel_1_request_threshold", value="2"),
            Setting(key="fsub_channel_1_configured_at", value=since.isoformat()),
        ]
    )

    assert not await maybe_rotate_fsub_channel(session, slot, -1009)
    assert session.settings["fsub_channel_1_id"].value == "-1001"
    assert await maybe_rotate_fsub_channel(session, slot, -1001)
    assert session.settings["fsub_channel_1_id"].value == "-1002"
    assert session.settings["fsub_channel_1_title"].value == "Backup"
    assert session.settings["fsub_channel_1_secondary_id"].value == ""
