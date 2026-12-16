"""Postgres metadata store (Task 3b), tested on SQLite: migrations and the store itself."""

import uuid
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, func, inspect, select
from sqlalchemy.pool import StaticPool

from ragforge.config import Settings
from ragforge.storage import DocumentRecord, DocumentStore, StoreError, StoreNotReady, make_engine
from ragforge.storage.db import chunks, documents, metadata

REPO = Path(__file__).parent.parent.parent


def sqlite_engine() -> Engine:
    return create_engine("sqlite://", poolclass=StaticPool)


@pytest.fixture
def engine() -> Iterator[Engine]:
    e = sqlite_engine()
    metadata.create_all(e)
    yield e
    e.dispose()


def alembic_config(engine: Engine) -> Config:
    """The project's Alembic config, pointed at ``engine`` instead of Settings."""
    return Config(toml_file=REPO / "pyproject.toml", attributes={"engine": engine})


def record(uri: str = "file:///docs/a.md", version: str = "v1", n: int = 3) -> DocumentRecord:
    return DocumentRecord(
        doc_id=uuid.uuid5(uuid.NAMESPACE_URL, uri),
        source_uri=uri,
        version=version,
        chunk_config="recursive:40:5",
        collection="ragforge__fake",
        embed_model="fake/bag-of-words",
        embed_model_version="fake-v1",
        chunk_ids=tuple(uuid.uuid5(uuid.NAMESPACE_URL, f"{uri}:{version}:{i}") for i in range(n)),
    )


# --- migrations ---


def test_upgrade_creates_the_tables_and_downgrade_removes_them(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")
    config = alembic_config(engine)
    command.upgrade(config, "head")
    assert {"documents", "chunks"} <= set(inspect(engine).get_table_names())
    command.downgrade(config, "base")
    assert not {"documents", "chunks"} & set(inspect(engine).get_table_names())
    engine.dispose()


def test_the_migrations_match_the_models(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")
    command.upgrade(alembic_config(engine), "head")
    with engine.connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), metadata) == []
    engine.dispose()


# --- the store ---


def test_a_saved_record_reads_back_unchanged(engine: Engine) -> None:
    store = DocumentStore(engine)
    store.save(record())
    assert store.records() == {"file:///docs/a.md": record()}


def test_saving_a_new_version_replaces_the_old_chunks(engine: Engine) -> None:
    store = DocumentStore(engine)
    store.save(record(version="v1", n=3))
    store.save(record(version="v2", n=2))
    assert store.records() == {"file:///docs/a.md": record(version="v2", n=2)}
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(documents)) == 1
        assert conn.scalar(select(func.count()).select_from(chunks)) == 2


def test_chunks_are_stored_with_their_index_and_point_id(engine: Engine) -> None:
    rec = record(n=3)
    DocumentStore(engine).save(rec)
    with engine.connect() as conn:
        rows = conn.execute(select(chunks.c.id, chunks.c.chunk_index).order_by("chunk_index"))
        assert [(r.id, r.chunk_index) for r in rows] == [
            (c, i) for i, c in enumerate(rec.chunk_ids)
        ]
        assert conn.scalar(select(documents.c.chunk_count)) == 3


def test_delete_removes_a_document_and_its_chunks(engine: Engine) -> None:
    store = DocumentStore(engine)
    store.save(record("file:///docs/a.md"))
    store.save(record("file:///docs/b.md"))
    store.delete("file:///docs/a.md")
    store.delete("file:///docs/never-stored.md")  # a no-op
    assert set(store.records()) == {"file:///docs/b.md"}
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(chunks)) == 3


def test_a_database_without_the_tables_is_not_ready() -> None:
    engine = sqlite_engine()
    with pytest.raises(StoreNotReady, match="make migrate"):
        DocumentStore(engine).records()
    engine.dispose()


# --- the engine ---


def test_the_engine_uses_psycopg_and_the_separate_user_and_password() -> None:
    settings = Settings(
        database_url="postgresql://db.internal:5433/rag",
        database_user="alice",
        database_password=SecretStr("s3cret"),
    )
    url = make_engine(settings).url
    assert url.drivername == "postgresql+psycopg"
    assert (url.host, url.port, url.database) == ("db.internal", 5433, "rag")
    assert (url.username, url.password) == ("alice", "s3cret")
    assert "s3cret" not in str(url) and "s3cret" not in repr(url)


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://u:p@localhost:5432/rag",
        "postgresql://user@localhost:5432/rag",
        "postgresql://localhost:5432/rag?password=p",  # libpq reads these from the query too
        "postgresql://localhost:5432/rag?user=u",
        "postgresql://localhost:5432/rag?sslpassword=p",  # the client key's passphrase
        "postgresql://localhost:5432/rag?dbname=postgresql://u:p@db/rag",
    ],
)
def test_a_database_url_with_credentials_is_refused(url: str) -> None:
    with pytest.raises(StoreError, match="RAGFORGE_DATABASE_USER"):
        make_engine(Settings(database_url=url))


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("host=db user=u password=p", "not a URL"),  # a libpq key=value string
        ("mysql://localhost/rag", "postgresql://"),
        ("postgresql://u:password=p", "not a URL"),  # no host: the password parses as a port
    ],
)
def test_a_database_url_that_is_not_postgres_is_refused_without_echoing_it(
    url: str, message: str
) -> None:
    with pytest.raises(StoreError, match=message) as e:
        make_engine(Settings(database_url=url))
    assert "password=p" not in str(e.value)


def indexed_at(engine: Engine) -> object:
    with engine.connect() as conn:
        return conn.scalar(select(documents.c.indexed_at))


def backdate(engine: Engine) -> datetime:
    made = datetime(2026, 1, 2, 3, 4, 5)
    with engine.begin() as conn:
        conn.execute(documents.update().values(indexed_at=made))
    return made


def test_rewriting_the_record_alone_keeps_indexed_at(engine: Engine) -> None:
    store = DocumentStore(engine)
    store.save(record())
    made = backdate(engine)
    store.save(record(), new_vectors=False)
    assert indexed_at(engine) == made


def test_new_vectors_or_a_new_version_reset_indexed_at(engine: Engine) -> None:
    store = DocumentStore(engine)
    store.save(record())
    made = backdate(engine)
    store.save(record())  # re-embedded
    assert indexed_at(engine) != made
    made = backdate(engine)
    store.save(record(version="v2"), new_vectors=False)  # the old time was for v1
    assert indexed_at(engine) != made


# --- `make migrate` without a test engine: the database comes from Settings ---


@pytest.fixture
def settings_env(clean_env: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)  # no configs/ or .env: defaults plus what a test sets


def test_migrate_reports_an_unreachable_postgres_in_one_line(
    settings_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RAGFORGE_DATABASE_URL", "postgresql://127.0.0.1:9/rag")
    monkeypatch.setenv("RAGFORGE_DATABASE_PASSWORD", "s3cret")
    with pytest.raises(SystemExit) as e:
        command.upgrade(Config(toml_file=REPO / "pyproject.toml"), "head")
    message = str(e.value.code)
    assert message.startswith("make migrate failed: Cannot connect to Postgres at 127.0.0.1:9.")
    assert "s3cret" not in message and "\n" not in message


def test_migrate_refuses_a_database_url_with_credentials(
    settings_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RAGFORGE_DATABASE_URL", "postgresql://u:pw@localhost:5432/rag")
    with pytest.raises(SystemExit) as e:
        command.upgrade(Config(toml_file=REPO / "pyproject.toml"), "head")
    assert "RAGFORGE_DATABASE_USER" in str(e.value.code) and "pw@" not in str(e.value.code)


def test_migrate_reports_a_bad_setting_without_its_value(
    settings_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RAGFORGE_CHUNK_TOKENS", "s3cret-not-a-number")
    with pytest.raises(SystemExit) as e:
        command.upgrade(Config(toml_file=REPO / "pyproject.toml"), "head")
    message = str(e.value.code)
    assert message.startswith("make migrate failed: invalid setting chunk_tokens")
    assert "s3cret" not in message
