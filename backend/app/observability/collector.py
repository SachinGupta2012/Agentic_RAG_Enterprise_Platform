"""Manage the local development Collector alongside the API."""

import logging
import os
import shutil
import signal
import subprocess
import sys
import time
from http.client import HTTPConnection, HTTPException

from dotenv import dotenv_values

from app.core.config import PROJECT_ENV_FILE, Settings

log = logging.getLogger(__name__)
ROOT = PROJECT_ENV_FILE.parent
_VENDOR_KEYS = (
    "LANGFUSE_HOST",
    "LANGFUSE_PROJECT_ID",
    "LANGFUSE_SECRET_KEY",
    "GRAFANA_OTLP_ENDPOINT",
    "GRAFANA_INSTANCE_ID",
    "GRAFANA_API_TOKEN",
)


def receiver_ready(port: int) -> bool:
    """An empty OTLP export verifies the protocol without sending any spans."""
    connection = HTTPConnection("127.0.0.1", port, timeout=0.35)
    try:
        connection.request("POST", "/v1/traces", b"", {"Content-Type": "application/x-protobuf"})
        reply = connection.getresponse()
        return reply.status == 200 and reply.getheader("Content-Type", "").startswith(
            "application/x-protobuf"
        )
    except (HTTPException, OSError):
        return False
    finally:
        connection.close()


def stop_collector(child: subprocess.Popen) -> None:
    if child.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            child.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            child.terminate()
        child.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        child.kill()
        child.wait()


def start_collector(settings: Settings) -> subprocess.Popen | None:
    if not (
        settings.observability_enabled
        and settings.observability_export == "collector"
        and settings.observability_collector_autostart
    ):
        return None
    port = settings.observability_collector_port
    if receiver_ready(port):
        log.info("Reusing the local OTLP receiver on port %d", port)
        return None
    name = "otelcol-contrib.exe" if sys.platform == "win32" else "otelcol-contrib"
    local = ROOT / "monitoring" / "bin" / name
    executable = settings.observability_collector_executable or (
        str(local) if local.is_file() else shutil.which(name)
    )
    if not executable:
        log.warning(
            "Collector unavailable. Install otelcol-contrib or set OBSERVABILITY_COLLECTOR_EXECUTABLE."
        )
        return None
    # Pass only transport/system settings and the six exporter credentials to the child.
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {
            "PATH",
            "SYSTEMROOT",
            "WINDIR",
            "TEMP",
            "TMP",
            "HOME",
            "USERPROFILE",
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "NO_PROXY",
            "SSL_CERT_FILE",
            "SSL_CERT_DIR",
        }
    }
    file_values = dotenv_values(PROJECT_ENV_FILE, encoding="utf-8-sig")
    for key in _VENDOR_KEYS:
        env[key] = os.environ.get(key, file_values.get(key) or "")
    if not all(env[key] for key in _VENDOR_KEYS):
        log.warning(
            "Collector unavailable. Check the Langfuse and Grafana settings in the root .env."
        )
        return None
    try:
        child = subprocess.Popen(
            [
                executable,
                "--config",
                str(ROOT / "monitoring" / "collector.yaml"),
                f"--set=receivers.otlp.protocols.http.endpoint=127.0.0.1:{port}",
            ],
            cwd=ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0,
        )
    except OSError:
        log.warning("Collector could not start. Check OBSERVABILITY_COLLECTOR_EXECUTABLE.")
        return None
    deadline = time.monotonic() + 5
    while child.poll() is None and time.monotonic() < deadline:
        if receiver_ready(port):
            log.info("Started the local Collector on port %d", port)
            return child
        time.sleep(0.1)
    stop_collector(child)
    log.warning(
        "Collector did not become ready on port %d. Check the receiver port and configuration.",
        port,
    )
    return None
