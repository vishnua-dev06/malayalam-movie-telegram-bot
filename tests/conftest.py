"""Shared test fixtures: env baseline and Settings factory."""

from __future__ import annotations

import pytest

VALID_ENV: dict[str, str] = {
    "BOT_TOKEN": "123456789:AAE_example_bot_token_value_0123456789",
    "OWNER_TELEGRAM_ID": "123456789",
    "OWNER_ID": "123456789",
    "DATABASE_URI": "mongodb://localhost:27017",
    "DATABASE_NAME": "testdb",
    "STORAGE_CHANNEL_ID": "-1001234567890",
    "ENVIRONMENT": "development",
    "LOG_LEVEL": "INFO",
    "MEDIA_DELIVERY_CAPTION": "JOIN NOW : @MALLUGROUP",
}


@pytest.fixture(autouse=True)
def valid_env(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Set a full valid environment and clear the settings cache."""
    for key, value in VALID_ENV.items():
        monkeypatch.setenv(key, value)
    get_settings_clear_cache()
    yield VALID_ENV
    get_settings_clear_cache()


def get_settings_clear_cache() -> None:
    from app.core.config import get_settings

    if hasattr(get_settings, "cache_clear"):
        get_settings.cache_clear()
