"""Explicit direct-connection migrations; no credentials in Alembic configuration."""

from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from alembic import context
from app.core.config import get_settings
from app.db.session import database_url

settings = get_settings()
schema = settings.database_schema
url = database_url(settings.database_direct_url.get_secret_value())

if context.is_offline_mode():
    context.configure(url=url, literal_binds=True, version_table_schema=schema)
    with context.begin_transaction():
        context.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
        context.run_migrations()
else:
    engine = create_engine(
        url,
        poolclass=NullPool,
        hide_parameters=True,
        connect_args={"connect_timeout": settings.database_timeout_seconds},
    )
    try:
        with engine.begin() as connection:
            # Refuse to adopt an existing nonempty schema without Alembic history.
            exists = connection.scalar(
                text("SELECT to_regclass(:name)"), {"name": f"{schema}.alembic_version"}
            )
            tables = connection.scalar(
                text("SELECT count(*) FROM information_schema.tables WHERE table_schema=:schema"),
                {"schema": schema},
            )
            if tables and not exists:
                raise RuntimeError("Refusing to migrate a nonempty unversioned application schema")
            connection.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"'))
            context.configure(connection=connection, version_table_schema=schema)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()
