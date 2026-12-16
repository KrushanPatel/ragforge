"""Alembic environment: the database comes from ragforge's Settings, never from a URL in
a config file, so the password stays in the environment.

Tests pass their own engine in ``config.attributes["engine"]``.
"""

from alembic import context
from sqlalchemy import Engine
from sqlalchemy.exc import DBAPIError

from ragforge.config import ConfigError, load_checked
from ragforge.storage import StoreError, make_engine
from ragforge.storage.db import explain, metadata


def run_migrations(engine: Engine) -> None:
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=metadata)
        with context.begin_transaction():
            context.run_migrations()


def run_migrations_online() -> None:
    given: Engine | None = context.config.attributes.get("engine")
    if given is not None:
        run_migrations(given)
        return
    # As the CLI does: one fixed line, never a traceback with psycopg's message.
    try:
        settings = load_checked()
        engine = make_engine(settings)
    except (ConfigError, StoreError) as e:
        raise SystemExit(f"make migrate failed: {e}") from None
    try:
        run_migrations(engine)
    except DBAPIError as e:
        raise SystemExit(f"make migrate failed: {explain(e, settings.database_url)}") from None
    finally:
        engine.dispose()


if context.is_offline_mode():
    raise SystemExit("Offline (--sql) mode is not supported: run against a database.")
run_migrations_online()
