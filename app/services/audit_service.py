"""MongoDB audit log writes and reads."""

from __future__ import annotations

import re
from datetime import UTC, datetime

from app.core.logging import get_logger
from app.database.connection import get_database
from app.database.documents import as_model, next_id
from app.database.models.audit_log import AuditLog

logger = get_logger(__name__)
_TOKEN_PATTERN = re.compile(r"\b\d{8,11}:[A-Za-z0-9_-]{30,}\b")


def sanitize_details(details: str | None) -> str | None:
    return _TOKEN_PATTERN.sub("[REDACTED_BOT_TOKEN]", details) if details else details


async def log_audit_event(session=None, actor_telegram_id: int = 0, action: str = "",
                          target_telegram_id: int | None = None, success: bool = True,
                          details: str | None = None) -> AuditLog:
    safe = sanitize_details(details)
    row = {"id": await next_id("audit_logs"), "actor_telegram_id": actor_telegram_id,
           "action": action, "target_telegram_id": target_telegram_id,
           "success": success, "details": safe, "created_at": datetime.now(UTC)}
    await get_database().audit_logs.insert_one(row)
    level = logger.warning if not success or action.startswith("unauthorized") else logger.info
    level("AUDIT [%s]: actor=%s action=%s target=%s details=%s",
          "FAILURE" if not success else "SUCCESS", actor_telegram_id, action,
          target_telegram_id, safe)
    return as_model(AuditLog, row)


async def get_recent_audit_logs(session=None, limit: int = 20, offset: int = 0) -> list[AuditLog]:
    cursor = get_database().audit_logs.find().sort("created_at", -1).skip(max(0, offset)).limit(max(0, limit))
    return [as_model(AuditLog, doc) async for doc in cursor]


async def get_audit_log_count(session=None) -> int:
    return await get_database().audit_logs.count_documents({})
