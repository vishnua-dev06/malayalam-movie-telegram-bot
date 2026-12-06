"""Regression tests for Bot API aiohttp connector configuration."""

from app.services.telegram_session import RateLimitedAiohttpSession


def test_keepalive_timeout_is_configured_on_connector_not_base_session():
    session = RateLimitedAiohttpSession(requests_per_second=20)

    assert session._connector_init["keepalive_timeout"] == 60
