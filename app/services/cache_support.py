"""Helpers that keep process caches out of test and non-PostgreSQL sessions."""

from __future__ import annotations


def is_postgresql_session(session: object) -> bool:
    try:
        return session.get_bind().dialect.name == "postgresql"  # type: ignore[attr-defined]
    except Exception:
        return False

