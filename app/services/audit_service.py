"""Audit service — records and queries administrative actions and security events."""

from __future__ import annotations

import re
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.database.models.audit_log import AuditLog

logger = get_logger(__name__)

# Pattern to detect sensitive tokens or secrets
_TOKEN_PATTERN = re.compile(r"\b\d{8,11}:[A-Za-z0-9_-]{30,}\b")


def sanitize_details(details: str | None) -> str | None:
    """Scrub sensitive bot tokens or secrets from audit log text."""
    if not details:
        return details
    # Redact any bot tokens
    sanitized = _TOKEN_PATTERN.sub("[REDACTED_BOT_TOKEN]", details)
    return sanitized


async def log_audit_event(
    session: AsyncSession,
    actor_telegram_id: int,
    action: str,
    target_telegram_id: int | None = None,
    success: bool = True,
    details: str | None = None,
) -> AuditLog:
    """Record an administrative or security audit event in the database and logger."""
    safe_details = sanitize_details(details)
    log_entry = AuditLog(
        actor_telegram_id=actor_telegram_id,
        action=action,
        target_telegram_id=target_telegram_id,
        success=success,
        details=safe_details,
    )
    session.add(log_entry)

    if not success or action.startswith("unauthorized"):
        logger.warning(
            "AUDIT [FAILURE]: actor=%s action=%s target=%s details=%s",
            actor_telegram_id,
            action,
            target_telegram_id,
            safe_details,
        )
    else:
        logger.info(
            "AUDIT [SUCCESS]: actor=%s action=%s target=%s details=%s",
            actor_telegram_id,
            action,
            target_telegram_id,
            safe_details,
        )

    return log_entry


async def get_recent_audit_logs(
    session: AsyncSession, limit: int = 20, offset: int = 0
) -> list[AuditLog]:
    """Retrieve audit logs ordered newest first."""
    stmt = (
        select(AuditLog)
        .order_by(AuditLog.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def get_audit_log_count(session: AsyncSession) -> int:
    """Return total number of audit log entries."""
    stmt = select(func.count(AuditLog.id))
    result = await session.execute(stmt)
    return result.scalar() or 0
