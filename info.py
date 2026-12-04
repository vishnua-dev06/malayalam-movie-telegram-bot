"""Fallback environment configuration for deployments without external env vars (e.g. Koyeb).

Values defined here are only applied when not already set in the process environment.
"""

from __future__ import annotations

import os

DEFAULT_ENV: dict[str, str] = {
    # --- Telegram ---
    "BOT_TOKEN": "9211347702:AAFC2WfwQgmKKb8iANStgJgRLUmoMh162I4",
    "OWNER_TELEGRAM_ID": "7412083181",
    "STORAGE_CHANNEL_ID": "-1003763910569",
    # --- Database (Supabase) ---
    "DATABASE_URL": "postgresql+asyncpg://postgres:NdRjMt%26wKb%24V7m%40@db.duzkocnhsfwslabhspcd.supabase.co:5432/postgres",
    # --- Runtime ---
    "ENVIRONMENT": "production",
    "LOG_LEVEL": "INFO",
    "TIMEZONE": "Asia/Kolkata",
    # --- Security ---
    "TOKEN_ENCRYPTION_KEY": "qYJmFxtgo1FA-XEvZi1DyyRgutbM4FoVbPpFFw-mNMg=",
    # --- Backups & Catalogue ---
    "BACKUP_DIRECTORY": "data/backups",
    "BACKUP_RETENTION_DAYS": "14",
    "DEFAULT_SEARCH_BOT_URL": "https://t.me/MovieSearchBot",
    "MOVIES_PER_ROW": "2",
    "CATALOGUE_PAGE_SIZE": "20",
}


def load_info_env() -> None:
    """Populate os.environ with any missing keys from DEFAULT_ENV."""
    for key, value in DEFAULT_ENV.items():
        os.environ.setdefault(key, value)


load_info_env()
