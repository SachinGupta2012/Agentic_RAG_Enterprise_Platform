"""Explicit Neon checks/migrations/cleanup with sanitized failure output."""

import argparse
import asyncio
import sys

from alembic.config import Config
from sqlalchemy import create_engine, text

from alembic import command
from app.core.config import get_settings
from app.db.session import create_database, database_url
from app.services.conversations import ConversationService


def failure_reason(exc: Exception) -> str:
    """Classify failures without printing driver messages or connection details."""
    message = str(exc).lower()
    for patterns, reason in (
        (
            ("resolve host", "getaddrinfo", "name or service not known"),
            "hostname resolution failed",
        ),
        (("password authentication failed", "authentication failed"), "authentication failed"),
        (("timeout", "timed out"), "connection timed out"),
        (("ssl", "certificate", "channel binding"), "TLS negotiation failed"),
        (("connection refused",), "connection refused"),
    ):
        if any(pattern in message for pattern in patterns):
            return reason
    return type(exc).__name__


async def cleanup() -> None:
    settings = get_settings()
    engine, sessions = create_database(settings)
    try:
        await ConversationService(sessions, settings).maintenance()
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["check", "migrate", "cleanup", "sql"])
    args = parser.parse_args()
    settings = get_settings()
    try:
        if args.action == "check":
            databases = []
            failed = False
            for name, secret in (
                ("DATABASE_DIRECT_URL", settings.database_direct_url),
                ("DATABASE_URL", settings.database_url),
            ):
                engine = create_engine(
                    database_url(secret.get_secret_value()),
                    hide_parameters=True,
                    connect_args={"connect_timeout": settings.database_timeout_seconds},
                )
                try:
                    with engine.connect() as connection:
                        databases.append(connection.scalar(text("SELECT current_database()")))
                    print(f"{name}: connected.")
                except Exception as exc:
                    print(f"{name}: {failure_reason(exc)}.")
                    failed = True
                finally:
                    engine.dispose()
            if failed:
                return 1
            if databases[0] != databases[1]:
                raise ValueError("Connection database mismatch")
        elif args.action in {"migrate", "sql"}:
            command.upgrade(Config("alembic.ini"), "head", sql=args.action == "sql")
        else:
            if sys.platform == "win32":
                asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
            asyncio.run(cleanup())
    except Exception as exc:
        # No raw exception bodies: these can contain connection identifiers or credentials.
        print(
            f"Persistence {args.action} failed ({failure_reason(exc)}); check configured URLs/network/schema."
        )
        return 1
    if args.action != "sql":
        print(f"Persistence {args.action} completed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
