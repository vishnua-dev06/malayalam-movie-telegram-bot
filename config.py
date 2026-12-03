"""Convenience re-export so the project root exposes the settings accessor."""

from app.core.config import ConfigError, Settings, get_settings

__all__ = ["ConfigError", "Settings", "get_settings"]
