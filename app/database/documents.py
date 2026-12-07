"""Small helpers for converting MongoDB documents to existing domain models."""

from __future__ import annotations

from pymongo import ReturnDocument

from app.database.connection import get_database


async def next_id(collection_name: str) -> int:
    """Allocate a monotonically increasing integer id using an atomic counter."""
    result = await get_database().counters.find_one_and_update(
        {"_id": collection_name}, {"$inc": {"value": 1}},
        upsert=True, return_document=ReturnDocument.AFTER,
    )
    return int(result["value"])


def as_model(model_type, document: dict | None):
    if document is None:
        return None
    values = dict(document)
    values.setdefault("id", values.get("_id"))
    values.pop("_id", None)
    return model_type(**values)
