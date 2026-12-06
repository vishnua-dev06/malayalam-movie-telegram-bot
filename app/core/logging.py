"""Logging setup. Structured, useful — and never logging secrets."""

from __future__ import annotations

import logging
import sys

# Substrings that must never appear in log output, at any level.
_SENSITIVE_MARKERS: tuple[str, ...] = ("token", "password", "secret", "authorization", "api_key")


class SensitiveDataFilter(logging.Filter):
    """Redacts whole log records whose message contains sensitive markers."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage().lower()
        except Exception:
            return True
        if any(marker in message for marker in _SENSITIVE_MARKERS):
            record.msg = f"{record.msg.split(':')[0].strip()} [details redacted]"
            record.args = None
        return True


def setup_logging(level: str = "INFO") -> None:
    """Configure root logging once. Safe to call multiple times."""
    root = logging.getLogger()
    if root.handlers:
        return

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        logging.Formatter(
            fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    handler.addFilter(SensitiveDataFilter())

    root.addHandler(handler)
    root.setLevel(level.upper())

    # Aiogram's HTTP layer logs full requests at DEBUG; keep it quieter.
    logging.getLogger("aiogram.event").setLevel(logging.INFO)
    logging.getLogger("aiogram.client.session").setLevel(logging.WARNING)

    # Reduce verbosity of common noisy libraries.
    for noisy in ("asyncio", "asyncpg", "sqlalchemy.engine.Engine"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)



