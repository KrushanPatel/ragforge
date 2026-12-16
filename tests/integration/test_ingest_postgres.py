"""Against a real Postgres (testcontainers): migrations, ingest with matching chunk
counts in Qdrant and Postgres, and the CLI's error messages for libpq's real errors.
Needs Docker; opt-in: ``uv run pytest -m integration``."""

import os
import secrets
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from conftest import FakeEmbedder
from pydantic import SecretStr
from qdrant_client import QdrantClient
from sqlalchemy import Engine, func, inspect, select
from sqlalchemy.exc import OperationalError
from testcontainers.community.postgres import PostgresContainer

from ragforge.config import Settings
from ragforge.ingest import ingest
from ragforge.storage import DocumentStore, make_engine
from ragforge.storage.db import chunks, explain, metadata

pytestmark = pytest.mark.integration

REPO = Path(__file__).parent.parent.parent
IMAGE = "postgres:18"  # as in docker-compose.yml


@pytest.fixture(scope="module")
def settings() -> Iterator[Settings]:
    # The mapped port is open on every interface while the test runs, so no fixed password.
    password = secrets.token_urlsafe()
    with PostgresContainer(IMAGE, username="ragforge", password=password, dbname="ragforge") as pg:
        host, port = pg.get_container_host_ip(), pg.get_exposed_port(5432)
        yield Settings(
            database_url=f"postgresql://{host}:{port}/ragforge",
            database_user="ragforge",
            database_password=SecretStr(password),
        )


@pytest.fixture(scope="module")
def engine(settings: Settings) -> Iterator[Engine]:
    e = make_engine(settings)
    yield e
    e.dispose()


def test_migrations_and_ingest_on_postgres(engine: Engine) -> None:
    config = Config(toml_file=REPO / "pyproject.toml", attributes={"engine": engine})
    command.upgrade(config, "head")
    assert {"documents", "chunks"} <= set(inspect(engine).get_table_names())
    with engine.connect() as conn:  # the models match the migrations on Postgres too
        assert compare_metadata(MigrationContext.configure(conn), metadata) == []

    client = QdrantClient(":memory:")
    store = DocumentStore(engine)
    for _ in range(2):  # the re-run must leave the same counts
        report = ingest(REPO / "samples" / "docs", client, store, FakeEmbedder(), 400, 50)
        with engine.connect() as conn:
            assert conn.scalar(select(func.count()).select_from(chunks)) == report.points
    assert report.unchanged == len(store.records()) >= 4

    client.close()
    command.downgrade(config, "base")
    assert not {"documents", "chunks"} & set(inspect(engine).get_table_names())


def test_make_migrate_takes_the_database_from_settings(
    settings: Settings, engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What `make migrate` runs: no engine passed in, so env.py builds one from Settings."""
    for name in list(os.environ):
        if name == "RAG_ENV" or name.startswith("RAGFORGE_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)  # no configs/ or .env
    assert settings.database_password is not None
    monkeypatch.setenv("RAGFORGE_DATABASE_URL", settings.database_url)
    monkeypatch.setenv("RAGFORGE_DATABASE_PASSWORD", settings.database_password.get_secret_value())
    config = Config(toml_file=REPO / "pyproject.toml")
    command.upgrade(config, "head")
    assert {"documents", "chunks"} <= set(inspect(engine).get_table_names())
    command.downgrade(config, "base")
    assert not {"documents", "chunks"} & set(inspect(engine).get_table_names())


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"database_password": SecretStr("wrong")}, "Postgres rejected the user or password"),
        ({"database_user": "nobody"}, "Postgres rejected the user or password"),
        ({"database_url": "<url>/nope"}, "Postgres has no database nope"),
    ],
)
def test_libpq_errors_get_the_right_one_line_message(
    settings: Settings, change: dict[str, object], expected: str
) -> None:
    if change.get("database_url") == "<url>/nope":
        change = {"database_url": settings.database_url.rsplit("/", 1)[0] + "/nope"}
    bad = settings.model_copy(update=change)
    engine = make_engine(bad)
    with pytest.raises(OperationalError) as e:
        engine.connect()
    engine.dispose()
    message = explain(e.value, bad.database_url)
    assert message.startswith(expected)
    assert settings.database_password is not None
    assert settings.database_password.get_secret_value() not in message
