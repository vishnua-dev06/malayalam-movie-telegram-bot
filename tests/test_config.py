"""Configuration validation tests: required vars, defaults, production rules."""

from __future__ import annotations

import pytest

from app.core.config import ConfigError, get_settings
from tests.conftest import VALID_ENV, get_settings_clear_cache


def test_valid_env_produces_settings(valid_env) -> None:
    settings = get_settings()
    assert settings.BOT_TOKEN == valid_env["BOT_TOKEN"]
    assert settings.OWNER_TELEGRAM_ID == 123456789
    assert settings.OWNER_ID == 123456789
    assert settings.owner_telegram_id == 123456789
    assert settings.is_production is False


def test_missing_bot_token_raises(monkeypatch: pytest.MonkeyPatch, valid_env) -> None:
    monkeypatch.delenv("BOT_TOKEN")
    get_settings_clear_cache()
    with pytest.raises(ConfigError) as exc_info:
        get_settings()
    assert "BOT_TOKEN" in str(exc_info.value)


def test_missing_owner_id_allows_startup(monkeypatch: pytest.MonkeyPatch, valid_env) -> None:
    """Phase 4A: Missing owner env var does not crash startup; reports pending."""
    monkeypatch.delenv("OWNER_ID", raising=False)
    monkeypatch.delenv("OWNER_TELEGRAM_ID", raising=False)
    get_settings_clear_cache()
    settings = get_settings()
    assert settings.owner_telegram_id is None


def test_owner_telegram_id_configuration(monkeypatch: pytest.MonkeyPatch, valid_env) -> None:
    """Phase 4A: OWNER_TELEGRAM_ID is the primary owner configuration."""
    monkeypatch.delenv("OWNER_ID", raising=False)
    monkeypatch.setenv("OWNER_TELEGRAM_ID", "7412083181")
    get_settings_clear_cache()
    settings = get_settings()
    assert settings.OWNER_TELEGRAM_ID == 7412083181
    assert settings.owner_telegram_id == 7412083181


def test_invalid_bot_token_format_rejected(monkeypatch: pytest.MonkeyPatch, valid_env) -> None:
    monkeypatch.setenv("BOT_TOKEN", "not-a-real-token")
    get_settings_clear_cache()
    with pytest.raises(ConfigError) as exc_info:
        get_settings()
    assert "BOT_TOKEN" in str(exc_info.value)


def test_invalid_log_level_rejected(monkeypatch: pytest.MonkeyPatch, valid_env) -> None:
    monkeypatch.setenv("LOG_LEVEL", "VERBOSE")
    get_settings_clear_cache()
    with pytest.raises(ConfigError):
        get_settings()


def test_invalid_environment_rejected(monkeypatch: pytest.MonkeyPatch, valid_env) -> None:
    monkeypatch.setenv("ENVIRONMENT", "staging")
    get_settings_clear_cache()
    with pytest.raises(ConfigError):
        get_settings()


def test_invalid_owner_id_rejected(monkeypatch: pytest.MonkeyPatch, valid_env) -> None:
    monkeypatch.setenv("OWNER_ID", "-1001234567890")
    get_settings_clear_cache()
    with pytest.raises(ConfigError):
        get_settings()


def test_catalogue_defaults(valid_env) -> None:
    settings = get_settings()
    assert settings.MOVIES_PER_ROW == 2
    assert settings.CATALOGUE_PAGE_SIZE == 20
    assert settings.DEFAULT_SEARCH_BOT_URL.startswith("https://t.me/")


def test_production_requires_encryption_key(monkeypatch: pytest.MonkeyPatch, valid_env) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", "")
    get_settings_clear_cache()
    with pytest.raises(ConfigError) as exc_info:
        get_settings()
    assert "TOKEN_ENCRYPTION_KEY" in str(exc_info.value)


def test_production_requires_storage_channel(monkeypatch: pytest.MonkeyPatch, valid_env) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", "x" * 44)
    monkeypatch.setenv("STORAGE_CHANNEL_ID", "0")
    get_settings_clear_cache()
    with pytest.raises(ConfigError) as exc_info:
        get_settings()
    assert "STORAGE_CHANNEL_ID" in str(exc_info.value)


def test_production_rejects_default_db_credentials(monkeypatch: pytest.MonkeyPatch, valid_env) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", "x" * 44)
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql+asyncpg://postgres:postgres@localhost:5432/db"
    )
    get_settings_clear_cache()
    with pytest.raises(ConfigError) as exc_info:
        get_settings()
    assert "DATABASE_URL" in str(exc_info.value)


def test_production_with_all_requirements_passes(monkeypatch: pytest.MonkeyPatch, valid_env) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", "a" * 44)
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql+asyncpg://botuser:s3cret@db:5432/movies"
    )
    get_settings_clear_cache()
    settings = get_settings()
    assert settings.is_production


# --- Telegram id validation (regression: -1001234567890 was rejected) ---


@pytest.mark.parametrize(
    "value,expected_ok",
    [
        (-1003763910569, True),     # channel id provided by user
        (-1001234567890, True),     # standard channel id
        (0, True),                  # unset storage channel (dev)
        (7412083181, False),        # user id (positive) is NOT a channel
        (-10**14, False),           # too large to be any Telegram id
    ],
)
def test_telegram_id_validation(
    monkeypatch: pytest.MonkeyPatch, valid_env, value: int, expected_ok: bool
) -> None:
    monkeypatch.setenv("STORAGE_CHANNEL_ID", str(value))
    get_settings_clear_cache()
    if expected_ok:
        assert get_settings().STORAGE_CHANNEL_ID == value
    else:
        with pytest.raises(ConfigError):
            get_settings()


def test_user_provided_owner_id(monkeypatch: pytest.MonkeyPatch, valid_env) -> None:
    monkeypatch.setenv("OWNER_ID", "7412083181")
    get_settings_clear_cache()
    assert get_settings().OWNER_ID == 7412083181
