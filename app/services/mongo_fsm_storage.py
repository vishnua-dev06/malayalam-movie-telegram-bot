"""Persistent MongoDB-backed FSM storage for aiogram 3.

Keeps navigation and wizard states intact across container restarts, redeploys,
and momentary overlaps between processes sharing the same MongoDB database.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from aiogram.fsm.state import State
from aiogram.fsm.storage.base import (
    BaseStorage,
    DefaultKeyBuilder,
    KeyBuilder,
    StateType,
    StorageKey,
)

from app.database.connection import get_database

FSM_COLLECTION_NAME = "fsm_states"
FSM_TTL_SECONDS = 30 * 86400  # 30 days


class MongoFSMStorage(BaseStorage):
    """Store aiogram FSM states and data in MongoDB ``fsm_states``."""

    def __init__(self, key_builder: KeyBuilder | None = None) -> None:
        self._key_builder = key_builder or DefaultKeyBuilder(
            with_bot_id=True, with_destiny=True
        )

    def _build_key(self, key: StorageKey) -> str:
        return self._key_builder.build(key)

    async def set_state(self, key: StorageKey, state: StateType = None) -> None:
        storage_key = self._build_key(key)
        raw_state = state.state if isinstance(state, State) else state
        col = get_database()[FSM_COLLECTION_NAME]
        now = datetime.now(UTC)
        if raw_state is None:
            doc = await col.find_one({"key": storage_key}, {"_id": 0, "data": 1})
            if not doc or not doc.get("data"):
                await col.delete_one({"key": storage_key})
                return
            await col.update_one(
                {"key": storage_key},
                {"$set": {"state": None, "updated_at": now}},
            )
            return
        await col.update_one(
            {"key": storage_key},
            {
                "$set": {"state": str(raw_state), "updated_at": now},
                "$setOnInsert": {"key": storage_key, "data": {}},
            },
            upsert=True,
        )

    async def get_state(self, key: StorageKey) -> str | None:
        storage_key = self._build_key(key)
        doc = await get_database()[FSM_COLLECTION_NAME].find_one(
            {"key": storage_key}, {"_id": 0, "state": 1}
        )
        if not doc:
            return None
        value = doc.get("state")
        return str(value) if value is not None else None

    async def set_data(self, key: StorageKey, data: Mapping[str, Any]) -> None:
        storage_key = self._build_key(key)
        payload = dict(data)
        col = get_database()[FSM_COLLECTION_NAME]
        now = datetime.now(UTC)
        if not payload:
            doc = await col.find_one({"key": storage_key}, {"_id": 0, "state": 1})
            if not doc or doc.get("state") is None:
                await col.delete_one({"key": storage_key})
                return
            await col.update_one(
                {"key": storage_key},
                {"$set": {"data": {}, "updated_at": now}},
            )
            return
        await col.update_one(
            {"key": storage_key},
            {
                "$set": {"data": payload, "updated_at": now},
                "$setOnInsert": {"key": storage_key, "state": None},
            },
            upsert=True,
        )

    async def get_data(self, key: StorageKey) -> dict[str, Any]:
        storage_key = self._build_key(key)
        doc = await get_database()[FSM_COLLECTION_NAME].find_one(
            {"key": storage_key}, {"_id": 0, "data": 1}
        )
        if not doc:
            return {}
        data = doc.get("data")
        return dict(data) if isinstance(data, dict) else {}

    async def close(self) -> None:
        # Motor client lifecycle is owned by app.database.connection.
        return None
