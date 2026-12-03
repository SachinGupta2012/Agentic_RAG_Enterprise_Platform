"""Shared pytest fixtures."""

import pytest

from app.core.config import get_settings


@pytest.fixture(autouse=True)
def persistence_is_opt_in(monkeypatch: pytest.MonkeyPatch):
    """A locally enabled API must not make ordinary tests contact PostgreSQL."""
    monkeypatch.setenv("PERSISTENCE_ENABLED", "false")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
