"""Safely configure a local development .env without printing credentials."""

from __future__ import annotations

import base64
import getpass
import re
import secrets
from pathlib import Path
from urllib.parse import quote


def main() -> int:
    path = Path(__file__).with_name(".env")
    if not path.exists():
        print("No .env file found in the project folder.")
        return 1

    print("Have a new test bot token ready. Press Ctrl+C to cancel safely.")
    try:
        token = getpass.getpass("New test bot token (input hidden): ").strip()
    except KeyboardInterrupt:
        print("Cancelled. No settings were changed.")
        return 130
    if token.count(":") != 1 or len(token) < 30:
        print("That does not look like a Telegram bot token. Nothing was changed.")
        return 1

    try:
        owner_telegram_id = getpass.getpass("Owner Telegram ID (input hidden): ").strip()
        password = getpass.getpass("New local PostgreSQL password (input hidden): ")
        confirmation = getpass.getpass("Enter it again (input hidden): ")
    except KeyboardInterrupt:
        print("Cancelled. No settings were changed.")
        return 130
    if not owner_telegram_id.isdigit() or int(owner_telegram_id) <= 0:
        print("Owner Telegram ID must be a positive number. Nothing was changed.")
        return 1
    if not password or password != confirmation:
        print("Passwords were empty or did not match. Nothing was changed.")
        return 1

    values = {
        "BOT_TOKEN": token,
        "OWNER_TELEGRAM_ID": owner_telegram_id,
        "STORAGE_CHANNEL_ID": "0",
        "DATABASE_URL": (
            "postgresql+asyncpg://postgres:"
            + quote(password, safe="")
            + "@localhost:5432/malayalam_movies"
        ),
        "ENVIRONMENT": "development",
        "LOG_LEVEL": "INFO",
        "TIMEZONE": "Asia/Kolkata",
        "BOT_ROLE": "controller",
        "TOKEN_ENCRYPTION_KEY": base64.urlsafe_b64encode(
            secrets.token_bytes(32)
        ).decode("ascii"),
    }

    content = path.read_text(encoding="utf-8-sig")
    lines = content.splitlines()
    present: set[str] = set()
    updated: list[str] = []
    for line in lines:
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=", line)
        if match and match.group(1) in values:
            key = match.group(1)
            updated.append(f"{key}={values[key]}")
            present.add(key)
        else:
            updated.append(line)
    for key, value in values.items():
        if key not in present:
            updated.append(f"{key}={value}")

    path.write_text("\n".join(updated) + "\n", encoding="utf-8")
    print("Local development .env updated. Credentials were not displayed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
