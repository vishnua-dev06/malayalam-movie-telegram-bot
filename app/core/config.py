"""Application configuration loaded from environment variables.

All secrets come from the environment (or a local .env file). Nothing
sensitive is ever hardcoded here.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent.parent


class ConfigError(Exception):
    """Raised when configuration is missing or invalid."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Telegram ---
    BOT_TOKEN: str
    OWNER_TELEGRAM_ID: int | None = Field(default=None, validation_alias="OWNER_TELEGRAM_ID")
    OWNER_ID: int | None = Field(default=None, validation_alias="OWNER_ID")
    STORAGE_CHANNEL_ID: int = 0
    # Dedicated Telegram channel monitored for automatic movie file ingestion (Stage 1).
    # May be set to the same channel ID as STORAGE_CHANNEL_ID or a separate channel.
    MOVIE_UPLOAD_CHANNEL_ID: int = 0
    # Stage 4: Automatic attachment of future uploads to approved movies.
    AUTO_ATTACH_ENABLED: bool = True
    AUTO_ATTACH_NOTIFY_ADMIN: bool = True

    # --- Database ---
    DATABASE_URI: str = "mongodb://localhost:27017"
    DATABASE_NAME: str = "malayalam_movies"

    # --- Runtime ---
    LOG_LEVEL: str = "INFO"
    ENVIRONMENT: str = "development"  # development | production
    BOT_ROLE: str = "single"  # single | controller (public clones use --clone-id)
    # Keep clone supervision inside the single Web service / VPS container when enabled.
    CLONE_SUPERVISOR_ENABLED: bool = True
    TIMEZONE: str = "Asia/Kolkata"
    BOT_TIMING_ENABLED: bool = False
    PORT: int = Field(default=8000, ge=0, le=65535)
    HEALTH_HOST: str = "0.0.0.0"
    HEALTH_CHECK_ENABLED: bool = True

    # --- Backups ---
    BACKUP_DIRECTORY: str = "data/backups"
    BACKUP_RETENTION_DAYS: int = 14

    # --- Clone token encryption (Phase 1: infrastructure only) ---
    TOKEN_ENCRYPTION_KEY: str = ""

    # --- Catalogue defaults (seeded into settings table) ---
    DEFAULT_SEARCH_BOT_URL: str = "https://t.me/MovieSearchBot"
    MOVIES_PER_ROW: int = 2
    CATALOGUE_PAGE_SIZE: int = 20
    MEDIA_DELIVERY_CAPTION: str = "JOIN NOW : @MALLUGROUP"

    # --- Aiogram ---
    PARSE_MODE: str = "HTML"
    POLLING_TIMEOUT_SECONDS: int = 30

    @field_validator("LOG_LEVEL")
    @classmethod
    def validate_log_level(cls, value: str) -> str:
        value = value.upper()
        allowed = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        if value not in allowed:
            raise ValueError(f"LOG_LEVEL must be one of {sorted(allowed)}")
        return value

    @field_validator("DATABASE_URI")
    @classmethod
    def validate_database_uri(cls, value: str) -> str:
        value = value.strip()
        if not value.startswith(("mongodb://", "mongodb+srv://")):
            raise ValueError("DATABASE_URI must use mongodb:// or mongodb+srv://")
        return value

    @field_validator("DATABASE_NAME")
    @classmethod
    def validate_database_name(cls, value: str) -> str:
        value = value.strip()
        if not value or any(char in value for char in "/\\.\" $"):
            raise ValueError("DATABASE_NAME must be a valid MongoDB database name")
        return value

    @field_validator("ENVIRONMENT")
    @classmethod
    def validate_environment(cls, value: str) -> str:
        value = value.lower()
        if value not in {"development", "production"}:
            raise ValueError("ENVIRONMENT must be 'development' or 'production'")
        return value

    @field_validator("HEALTH_HOST")
    @classmethod
    def validate_health_host(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("HEALTH_HOST must not be empty")
        return value

    @field_validator("BOT_ROLE")
    @classmethod
    def validate_bot_role(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in {"single", "controller"}:
            raise ValueError("BOT_ROLE must be 'single' or 'controller'")
        return value

    @field_validator("OWNER_TELEGRAM_ID", "OWNER_ID", mode="before")
    @classmethod
    def validate_owner_id(cls, value: object) -> int | None:
        if value is None or value == "":
            return None
        try:
            val = int(value)  # type: ignore[arg-type]
        except (ValueError, TypeError):
            raise ValueError("Owner Telegram ID must be an integer")
        # The owner is a Telegram *user*: ids are positive and well within
        # 10^11. Channels/groups are negative and never valid here.
        if 0 < val <= 10**11:
            return val
        raise ValueError("Owner Telegram ID must be a positive Telegram user id")

    @field_validator("STORAGE_CHANNEL_ID", "MOVIE_UPLOAD_CHANNEL_ID")
    @classmethod
    def validate_storage_channel_id(cls, value: int) -> int:
        # 0 = unset (rejected in production by the model validator).
        # Channels: -100 followed by up to 10 digits. Groups: shorter negatives.
        if value == 0:
            return value
        if -10**13 < value <= -10**9:
            return value
        if -10**9 < value < 0:
            return value
        raise ValueError("Invalid Telegram channel/group id")

    @field_validator("BOT_TOKEN")
    @classmethod
    def validate_bot_token(cls, value: str) -> str:
        value = value.strip()
        parts = value.split(":")
        if len(parts) != 2 or not parts[0].isdigit() or len(parts[1]) < 30:
            raise ValueError(
                "BOT_TOKEN must look like '<bot_id>:<secret>' — get one from @BotFather"
            )
        return value

    @model_validator(mode="after")
    def validate_production_requirements(self) -> "Settings":
        # Synchronize OWNER_TELEGRAM_ID and legacy OWNER_ID
        if self.OWNER_TELEGRAM_ID is not None and self.OWNER_ID is None:
            self.OWNER_ID = self.OWNER_TELEGRAM_ID
        elif self.OWNER_ID is not None and self.OWNER_TELEGRAM_ID is None:
            self.OWNER_TELEGRAM_ID = self.OWNER_ID

        if self.ENVIRONMENT == "production":
            if not self.TOKEN_ENCRYPTION_KEY:
                raise ConfigError(
                    "TOKEN_ENCRYPTION_KEY is required in production "
                    "(generate with: python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\")"
                )
            if not self.STORAGE_CHANNEL_ID:
                raise ConfigError("STORAGE_CHANNEL_ID is required in production")
            if self.DATABASE_URI in {"mongodb://localhost:27017", "mongodb://localhost:27017/"}:
                raise ConfigError(
                    "Default database URI detected — set DATABASE_URI in production"
                )
        return self

    @property
    def owner_telegram_id(self) -> int | None:
        return self.OWNER_TELEGRAM_ID if self.OWNER_TELEGRAM_ID is not None else self.OWNER_ID

    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT == "production"

    @property
    def backup_path(self) -> Path:
        path = Path(self.BACKUP_DIRECTORY)
        if not path.is_absolute():
            path = BASE_DIR / path
        return path


@lru_cache
def get_settings() -> Settings:
    """Cached settings accessor. Raises ConfigError with a readable message."""
    try:
        return Settings()  # type: ignore[call-arg]
    except Exception as exc:  # noqa: BLE001 - surface every validation issue readably
        details = getattr(exc, "errors", lambda: None)()
        if details:
            lines = []
            for err in details:
                loc = ".".join(str(p) for p in err.get("loc", [])) or "config"
                lines.append(f"  - {loc}: {err.get('msg', 'invalid value')}")
            raise ConfigError("Invalid configuration:\n" + "\n".join(lines)) from exc
        raise ConfigError(f"Invalid configuration: {exc}") from exc
