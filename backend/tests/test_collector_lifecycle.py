"""API startup owns only the Collector it launches."""

import os
import socket
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings, get_settings
from app.main import create_app
from app.observability import collector


def test_console_and_unmanaged_modes_do_not_probe(monkeypatch):
    probe = Mock(side_effect=AssertionError("unexpected OTLP probe"))
    monkeypatch.setattr(collector, "receiver_ready", probe)
    for enabled, export, autostart in (
        (False, "collector", True),
        (True, "console", True),
        (True, "collector", False),
    ):
        settings = Settings(
            _env_file=None,
            observability_enabled=enabled,
            observability_export=export,
            observability_collector_autostart=autostart,
        )
        assert collector.start_collector(settings) is None
    probe.assert_not_called()


def test_missing_executable_keeps_api_available(monkeypatch, tmp_path, caplog):
    monkeypatch.setenv("OBSERVABILITY_ENABLED", "true")
    monkeypatch.setenv("OBSERVABILITY_EXPORT", "collector")
    monkeypatch.setenv("OBSERVABILITY_COLLECTOR_AUTOSTART", "true")
    monkeypatch.setenv("OBSERVABILITY_COLLECTOR_EXECUTABLE", str(tmp_path / "missing"))
    monkeypatch.setattr(collector, "receiver_ready", lambda port: False)
    monkeypatch.setattr("app.main.local_provider", lambda: None)
    for key in collector._VENDOR_KEYS:
        monkeypatch.setenv(key, "fixture")
    get_settings.cache_clear()
    with TestClient(create_app()) as client:
        assert client.get("/health").status_code == 200
    assert "Collector could not start" in caplog.text


@pytest.mark.integration
def test_real_collector_starts_reuses_and_stops_with_api(monkeypatch):
    executable = os.getenv("SUPPORT_TEST_COLLECTOR")
    if not executable:
        pytest.skip("Set SUPPORT_TEST_COLLECTOR to a local Collector Contrib executable")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    for key in collector._VENDOR_KEYS:
        value = "http://127.0.0.1:1" if key.endswith(("HOST", "ENDPOINT")) else "fixture"
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("OBSERVABILITY_COLLECTOR_EXECUTABLE", executable)
    monkeypatch.setenv("OBSERVABILITY_COLLECTOR_PORT", str(port))
    monkeypatch.setenv("OBSERVABILITY_COLLECTOR_AUTOSTART", "true")
    monkeypatch.setenv("OBSERVABILITY_ENABLED", "true")
    monkeypatch.setenv("OBSERVABILITY_EXPORT", "collector")
    # Exercise the real process lifecycle without generating traffic to hosted services.
    monkeypatch.setattr("app.main.local_provider", lambda: None)
    get_settings.cache_clear()
    with TestClient(create_app()) as first:
        assert first.get("/health").status_code == 200 and collector.receiver_ready(port)
        with TestClient(create_app()) as second:
            assert second.get("/health").status_code == 200
        assert collector.receiver_ready(port)
    assert not collector.receiver_ready(port)
