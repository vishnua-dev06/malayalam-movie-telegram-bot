"""Validation helpers — Telegram ids, URLs, catalogue fields."""

from __future__ import annotations

import re

# Telegram bot tokens: <numeric bot id>:<35-char-ish secret>
BOT_TOKEN_RE = re.compile(r"^\d{6,12}:[A-Za-z0-9_-]{30,}$")

_TELEGRAM_URL_RE = re.compile(r"^https://t\.me/[A-Za-z0-9_]{3,64}/?$")


def is_valid_telegram_id(value: int) -> bool:
    """User ids are positive ints; channels are -100… (10 digits), groups shorter."""
    if value > 0:
        return value <= 10**11  # user ids are well below this
    if -10**13 < value <= -10**9:
        return True  # supergroup/channel: -100xxxxxxxxxx
    return -10**9 < value < 0  # small group chats


def is_valid_bot_token(token: str) -> bool:
    return bool(BOT_TOKEN_RE.match(token.strip()))


def is_valid_telegram_url(url: str | None) -> bool:
    if not url:
        return False
    return bool(_TELEGRAM_URL_RE.match(url.strip()))


def is_valid_https_url(url: str | None) -> bool:
    if not url:
        return False
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        return False
    # No spaces, control characters, or shell-dangerous characters.
    return bool(re.match(r"^https?://[\w.-]+(:\d+)?(/[\w\-./?%&=~+#:!$'()*+,;=@]*)?$", url))


def slugify(value: str) -> str:
    """Lowercase, hyphenated slug for category names."""
    value = value.strip().lower()
    value = re.sub(r"[^a-z0-9]+", "-", value)
    return value.strip("-") or "unnamed"


def is_valid_release_year(year: int | None) -> bool:
    if year is None:
        return True
    return 1900 <= year <= 2100
