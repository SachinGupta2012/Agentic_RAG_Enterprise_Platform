"""Bounded PostgreSQL sessions; credentials never enter logs."""

from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from app.core.config import Settings


def database_url(value: str) -> URL:
    url = make_url(value)
    if url.get_backend_name() not in {"postgres", "postgresql"}:
        raise ValueError("PostgreSQL is required")
    url = url.set(drivername="postgresql+psycopg")
    if url.host and url.host.endswith(".neon.tech"):
        url = url.update_query_dict({"sslmode": "require"})
    return url


def create_database(settings: Settings) -> tuple[AsyncEngine, async_sessionmaker]:
    engine = create_async_engine(
        database_url(settings.database_url.get_secret_value()),
        pool_size=settings.database_pool_size,
        max_overflow=0,
        pool_timeout=settings.database_timeout_seconds,
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args={
            "connect_timeout": settings.database_timeout_seconds,
            "prepare_threshold": None,
        },
        execution_options={"schema_translate_map": {"application": settings.database_schema}},
    )
    return engine, async_sessionmaker(engine, expire_on_commit=False)
