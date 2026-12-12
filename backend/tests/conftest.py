"""Shared pytest fixtures."""

import pytest

from app.core.config import get_settings


@pytest.fixture(autouse=True)
def persistence_is_opt_in(monkeypatch: pytest.MonkeyPatch):
    """A locally enabled API must not make ordinary tests contact PostgreSQL."""
    monkeypatch.setenv("PERSISTENCE_ENABLED", "false")
    monkeypatch.setenv("API_ALLOWED_HOSTS", '["localhost","127.0.0.1","::1","test","testserver"]')
    monkeypatch.setenv("OBSERVABILITY_ENABLED", "false")
    monkeypatch.setenv("OBSERVABILITY_COLLECTOR_AUTOSTART", "false")
    monkeypatch.setenv("OBSERVABILITY_EXPORT", "console")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
