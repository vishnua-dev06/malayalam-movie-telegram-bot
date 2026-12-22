"""Shared test fixtures: env baseline and Settings factory."""

from __future__ import annotations

import pytest
from mongomock_motor import AsyncMongoMockClient

VALID_ENV: dict[str, str] = {
    "BOT_TOKEN": "123456789:AAE_example_bot_token_value_0123456789",
    "OWNER_TELEGRAM_ID": "123456789",
    "OWNER_ID": "123456789",
    "DATABASE_URI": "mongodb://localhost:27017",
    "DATABASE_NAME": "testdb",
    "STORAGE_CHANNEL_ID": "-1001234567890",
    "ENVIRONMENT": "development",
    "LOG_LEVEL": "INFO",
    "MEDIA_DELIVERY_CAPTION": "JOIN NOW : @MALLUGROUP",
}


@pytest.fixture(autouse=True)
def valid_env(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Set a full valid environment and clear the settings cache."""
    for key, value in VALID_ENV.items():
        monkeypatch.setenv(key, value)
    get_settings_clear_cache()
    yield VALID_ENV
    get_settings_clear_cache()


@pytest.fixture(autouse=True)
def mongomock_db(monkeypatch: pytest.MonkeyPatch):
    """Provide an isolated in-memory MongoDB database for every test.

    Tests that explicitly patch ``db_connection._database`` or ``get_database``
    continue to override this cleanly.
    """
    import inspect
    import mongomock.collection

    from app.database import connection as db_connection
    from app.services import admin_service, catalogue_service, subscription_service

    orig_add_update = mongomock.collection.BulkOperationBuilder.add_update
    if "sort" not in inspect.signature(orig_add_update).parameters:
        def _compat_add_update(self, selector, doc, multi=False, upsert=False, collation=None, array_filters=None, hint=None, sort=None):
            return orig_add_update(self, selector, doc, multi=multi, upsert=upsert, collation=collation, array_filters=array_filters, hint=hint)

        monkeypatch.setattr(mongomock.collection.BulkOperationBuilder, "add_update", _compat_add_update)

    client = AsyncMongoMockClient()
    db = client["testdb"]
    monkeypatch.setattr(db_connection, "_client", client)
    monkeypatch.setattr(db_connection, "_database", db)
    admin_service.invalidate_menu_admin_cache()
    catalogue_service.clear_catalogue_cache()
    subscription_service.invalidate_fsub_config_cache()
    yield db
    admin_service.invalidate_menu_admin_cache()
    catalogue_service.clear_catalogue_cache()
    subscription_service.invalidate_fsub_config_cache()


def get_settings_clear_cache() -> None:
    from app.core.config import get_settings

    if hasattr(get_settings, "cache_clear"):
        get_settings.cache_clear()
