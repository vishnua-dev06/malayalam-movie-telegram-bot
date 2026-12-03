"""Health service — application-level health reporting."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text

from app.core.logging import get_logger
from app.database.connection import get_session_factory

logger = get_logger(__name__)


@dataclass(slots=True)
class HealthReport:
    database_ok: bool
    environment: str

    @property
    def healthy(self) -> bool:
        return self.database_ok


async def get_health_report(environment: str = "unknown") -> HealthReport:
    """Check every dependency the bot needs. Cheap enough for /health."""
    database_ok = False
    try:
        factory = get_session_factory()
        async with factory() as session:
            result = await session.execute(text("SELECT 1"))
            database_ok = result.scalar() == 1
    except Exception as exc:
        logger.error("Health check database failure: %s", type(exc).__name__)

    return HealthReport(database_ok=database_ok, environment=environment)
