"""MongoDB-backed application health reporting."""

from __future__ import annotations

from dataclasses import dataclass

from app.core.logging import get_logger
from app.database.connection import get_client

logger = get_logger(__name__)


@dataclass(slots=True)
class HealthReport:
    database_ok: bool
    environment: str

    @property
    def healthy(self) -> bool:
        return self.database_ok


async def get_health_report(environment: str = "unknown") -> HealthReport:
    """Report MongoDB availability using a lightweight ping command."""
    try:
        result = await get_client().admin.command("ping")
        database_ok = result.get("ok") == 1
    except Exception as exc:
        logger.error("Health check database failure: %s", type(exc).__name__)
        database_ok = False
    return HealthReport(database_ok=database_ok, environment=environment)
