"""MongoDB-backed runtime settings with a short read cache."""

from __future__ import annotations

import time

from app.database.connection import get_database

LOG_CHANNEL_KEY = "admin_log_channel_id"
DELIVERY_CAPTION_KEY = "delivery_caption"
END_CAPTION_KEY = "delivery_end_caption"
_CACHE_TTL = 10.0
_cache: tuple[float, dict[str, str]] | None = None


def invalidate_runtime_settings_cache() -> None:
    global _cache
    _cache = None


async def load_runtime_overrides(session=None) -> dict[str, str]:
    global _cache
    now = time.monotonic()
    if _cache is not None and now < _cache[0]:
        return dict(_cache[1])
    cursor = get_database().settings.find(
        {"key": {"$in": [LOG_CHANNEL_KEY, DELIVERY_CAPTION_KEY, END_CAPTION_KEY]}},
        {"_id": 0, "key": 1, "value": 1},
    )
    values = {doc["key"]: doc.get("value") or "" async for doc in cursor}
    _cache = (now + _CACHE_TTL, values)
    return dict(values)


async def save_runtime_setting(session=None, *, key: str, value: str,
                               description: str, updated_by: int) -> None:
    from datetime import UTC, datetime

    now = datetime.now(UTC)
    await get_database().settings.update_one(
        {"key": key},
        {"$set": {"value": value, "description": description,
                  "updated_by": updated_by, "updated_at": now},
         "$setOnInsert": {"key": key, "created_at": now}},
        upsert=True,
    )
    invalidate_runtime_settings_cache()
