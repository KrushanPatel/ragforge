"""Synchronous Markdown ingest into Qdrant (Task 3a): in-memory Qdrant, fake embedder."""

import uuid
import warnings
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import httpx
import psycopg.errors
import pytest
from conftest import FakeEmbedder
from pydantic import SecretStr
from qdrant_client import QdrantClient, models
from qdrant_client.http.exceptions import UnexpectedResponse
from sqlalchemy import create_engine, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import StaticPool
from typer.testing import CliRunner

import ragforge
import ragforge.ingest
from ragforge.config import Settings
from ragforge.ingest import IngestError, IngestReport, ingest, make_client
from ragforge.retrieval.qdrant_common import CollectionMismatch, collection_name
from ragforge.storage import DocumentStore, StoreNotReady
from ragforge.storage.db import documents, metadata

REPO = Path(__file__).parent.parent.parent
COLLECTION = collection_name(FakeEmbedder.model_name)
PAYLOAD_KEYS = {
    "doc_id",
    "version",
    "chunk_index",
    "text",
    "source_uri",
    "embed_model",
    "embed_model_version",
    "chunk_config",
    "chunk_count",
}
runner = CliRunner()


class CountingEmbedder(FakeEmbedder):
    """Records the texts it embeds, to prove unchanged files are not re-embedded."""

    def __init__(self) -> None:
        self.embedded: list[str] = []

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.embedded.extend(texts)
        return super().embed_documents(texts)


@pytest.fixture
def client() -> Iterator[QdrantClient]:
    c = QdrantClient(":memory:")
    yield c
    c.close()


def sqlite_store(tables: bool = True) -> DocumentStore:
    engine = create_engine("sqlite://", poolclass=StaticPool)
    if tables:
        metadata.create_all(engine)
    return DocumentStore(engine)


@pytest.fixture
def store() -> Iterator[DocumentStore]:
    s = sqlite_store()
    yield s
    s.engine.dispose()


@pytest.fixture
def source(tmp_path: Path) -> Path:
    src = tmp_path / "docs"
    (src / "guides").mkdir(parents=True)
    (src / "intro.md").write_text("# Intro\n\n" + " ".join(f"w{i}" for i in range(120)) + "\n")
    (src / "guides" / "setup.markdown").write_text("# Setup\n\nRun make up, then make ingest.\n")
    (src / "notes.txt").write_text("not Markdown, so not ingested\n")
    (src / ".hidden").mkdir()
    (src / ".hidden" / "secret.md").write_text("hidden folders are skipped\n")
    return src


def points(client: QdrantClient) -> list[models.Record]:
    return client.scroll(COLLECTION, limit=10_000, with_payload=True, with_vectors=True)[0]


def run(
    source: Path,
    client: QdrantClient,
    embedder: FakeEmbedder | None = None,
    tokens: int = 40,
    overlap: int = 5,
    *,
    store: DocumentStore,
) -> IngestReport:
    return ingest(source, client, store, embedder or FakeEmbedder(), tokens, overlap)


def test_ingest_stores_every_markdown_file_with_the_full_payload(
    source: Path, client: QdrantClient, store: DocumentStore
) -> None:
    report = run(source, client, store=store)
    assert sorted(Path(p).name for p in report.indexed) == ["intro.md", "setup.markdown"]
    stored = points(client)
    assert report.points == len(stored) > 2  # intro.md (122 words) needs several chunks
    for p in stored:
        assert p.payload is not None
        assert set(p.payload) == PAYLOAD_KEYS
        assert p.payload["embed_model"] == "fake/bag-of-words"
        assert p.payload["embed_model_version"] == "fake-v1"
        assert p.payload["chunk_config"] == "recursive:40:5"
        uri = p.payload["source_uri"]
        assert uri.startswith("file://") and "/.hidden/" not in uri
        assert p.payload["doc_id"] == str(uuid.uuid5(uuid.NAMESPACE_URL, uri))
        assert len(p.payload["text"].split()) <= 40


def test_point_ids_derive_from_source_version_and_chunk_index(
    source: Path, client: QdrantClient, store: DocumentStore
) -> None:
    run(source, client, store=store)
    for p in points(client):
        assert p.payload is not None
        key = f"{p.payload['source_uri']}:{p.payload['version']}:{p.payload['chunk_index']}"
        assert p.id == str(uuid.uuid5(uuid.NAMESPACE_URL, key))


def test_chunk_indexes_run_from_zero_for_each_document(
    source: Path, client: QdrantClient, store: DocumentStore
) -> None:
    run(source, client, store=store)
    by_doc: dict[str, list[int]] = {}
    for p in points(client):
        assert p.payload is not None
        by_doc.setdefault(p.payload["doc_id"], []).append(p.payload["chunk_index"])
    assert all(sorted(ix) == list(range(len(ix))) for ix in by_doc.values())


def test_the_collection_vector_size_comes_from_the_model(
    source: Path, client: QdrantClient, store: DocumentStore
) -> None:
    run(source, client, store=store)
    vectors = client.get_collection(COLLECTION).config.params.vectors
    assert isinstance(vectors, models.VectorParams)
    assert vectors.size == FakeEmbedder.dim
    assert all(
        isinstance(p.vector, list) and len(p.vector) == FakeEmbedder.dim for p in points(client)
    )


def test_a_second_run_adds_nothing_and_embeds_nothing(
    source: Path, client: QdrantClient, store: DocumentStore
) -> None:
    first = run(source, client, store=store)
    ids = {p.id for p in points(client)}
    embedder = CountingEmbedder()
    second = run(source, client, embedder, store=store)
    assert {p.id for p in points(client)} == ids
    assert second.points == first.points
    assert second.indexed == [] and second.unchanged == 2
    assert embedder.embedded == []


def test_an_edited_file_is_re_embedded_alone_and_leaves_no_stale_chunks(
    source: Path, client: QdrantClient, store: DocumentStore
) -> None:
    run(source, client, store=store)
    (source / "intro.md").write_text("# Intro\n\nNow a single short paragraph.\n")
    embedder = CountingEmbedder()
    report = run(source, client, embedder, store=store)
    assert [Path(p).name for p in report.indexed] == ["intro.md"]
    assert all("Setup" not in t for t in embedder.embedded)
    texts = [
        p.payload["text"]
        for p in points(client)
        if p.payload and p.payload["source_uri"].endswith("intro.md")
    ]
    assert texts == ["# Intro\n\nNow a single short paragraph."]


def test_changing_the_chunk_settings_re_embeds(
    source: Path, client: QdrantClient, store: DocumentStore
) -> None:
    run(source, client, tokens=40, store=store)
    report = run(source, client, tokens=20, store=store)
    assert len(report.indexed) == 2
    assert {p.payload["chunk_config"] for p in points(client) if p.payload} == {"recursive:20:5"}


def test_a_file_that_is_not_utf8_is_skipped(
    source: Path, client: QdrantClient, store: DocumentStore
) -> None:
    (source / "latin1.md").write_bytes("caf\xe9".encode("latin-1"))
    report = run(source, client, store=store)
    assert [Path(p).name for p in report.skipped] == ["latin1.md"]
    assert len(report.indexed) == 2


def uris(client: QdrantClient) -> set[str]:
    return {Path(p.payload["source_uri"]).name for p in points(client) if p.payload}


def test_a_stored_file_that_stops_being_utf8_loses_its_points(
    source: Path, client: QdrantClient, store: DocumentStore
) -> None:
    run(source, client, store=store)
    (source / "intro.md").write_bytes("caf\xe9".encode("latin-1"))
    report = run(source, client, store=store)
    assert [Path(p).name for p in report.skipped] == ["intro.md"]
    assert uris(client) == {"setup.markdown"}


def test_a_stored_file_that_becomes_blank_loses_its_points(
    source: Path, client: QdrantClient, store: DocumentStore
) -> None:
    run(source, client, store=store)
    (source / "intro.md").write_text("\n  \n")
    report = run(source, client, store=store)
    assert [Path(p).name for p in report.indexed] == ["intro.md"]
    assert uris(client) == {"setup.markdown"}
    assert run(source, client, store=store).unchanged == 2  # and it stays settled


def test_a_partly_stored_document_is_re_embedded(
    source: Path, client: QdrantClient, store: DocumentStore
) -> None:
    """A run cut off between upsert batches must not leave a document that looks current."""
    run(source, client, store=store)
    intro = [p for p in points(client) if p.payload and p.payload["chunk_index"] == 1]
    client.delete(COLLECTION, models.PointIdsList(points=[intro[0].id]))
    report = run(source, client, store=store)
    assert [Path(p).name for p in report.indexed] == ["intro.md"]
    assert report.unchanged == 1
    assert run(source, client, store=store).unchanged == 2


def test_large_documents_are_upserted_in_batches(
    source: Path, client: QdrantClient, store: DocumentStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ragforge.ingest, "UPSERT_BATCH", 2)
    calls: list[int] = []
    upsert = client.upsert

    def counting_upsert(
        collection: str, points: list[models.PointStruct], wait: bool
    ) -> models.UpdateResult:
        calls.append(len(points))
        return upsert(collection, points, wait=wait)

    monkeypatch.setattr(client, "upsert", counting_upsert)
    report = run(source, client, tokens=10, overlap=0, store=store)
    assert max(calls) == 2 and sum(calls) == report.points > 4


def test_a_collection_of_another_vector_size_is_an_error(
    source: Path, client: QdrantClient, store: DocumentStore
) -> None:
    client.create_collection(
        COLLECTION, vectors_config=models.VectorParams(size=8, distance=models.Distance.COSINE)
    )
    with pytest.raises(CollectionMismatch, match="8-dimension"):
        run(source, client, store=store)


@pytest.mark.parametrize(
    ("tokens", "overlap", "message"),
    [(600, 50, "at most 512"), (40, 40, "smaller than"), (40, -1, "smaller than")],
)
def test_bad_chunk_settings_are_rejected_before_anything_is_stored(
    source: Path,
    client: QdrantClient,
    store: DocumentStore,
    tokens: int,
    overlap: int,
    message: str,
) -> None:
    with pytest.raises(IngestError, match=message):
        run(source, client, tokens=tokens, overlap=overlap, store=store)
    assert not client.collection_exists(COLLECTION)


def test_a_source_without_markdown_is_an_error(
    tmp_path: Path, client: QdrantClient, store: DocumentStore
) -> None:
    (tmp_path / "a.txt").write_text("text only\n")
    with pytest.raises(IngestError, match="No .md or .markdown files"):
        run(tmp_path, client, store=store)


def test_the_sample_corpus_ingests(client: QdrantClient, store: DocumentStore) -> None:
    report = run(REPO / "samples" / "docs", client, tokens=400, overlap=50, store=store)
    assert len(report.indexed) >= 4 and not report.skipped
    assert report.points >= len(report.indexed)


# --- the Postgres record (Task 3b) ---


def point_ids_by_uri(client: QdrantClient) -> dict[str, tuple[uuid.UUID, ...]]:
    by_uri: dict[str, list[tuple[int, uuid.UUID]]] = {}
    for p in points(client):
        assert p.payload is not None
        entry = (p.payload["chunk_index"], uuid.UUID(str(p.id)))
        by_uri.setdefault(p.payload["source_uri"], []).append(entry)
    return {uri: tuple(pid for _, pid in sorted(ids)) for uri, ids in by_uri.items()}


def test_postgres_records_every_document_and_the_point_id_of_each_chunk(
    source: Path, client: QdrantClient, store: DocumentStore
) -> None:
    run(source, client, store=store)
    records = store.records()
    assert {uri: r.chunk_ids for uri, r in records.items()} == point_ids_by_uri(client)
    for uri, r in records.items():
        assert r.doc_id == uuid.uuid5(uuid.NAMESPACE_URL, uri)
        assert r.collection == COLLECTION and r.chunk_config == "recursive:40:5"
        assert (r.embed_model, r.embed_model_version) == ("fake/bag-of-words", "fake-v1")


def test_chunk_counts_match_qdrant_after_a_re_run_and_an_edit(
    source: Path, client: QdrantClient, store: DocumentStore
) -> None:
    run(source, client, store=store)
    run(source, client, store=store)
    (source / "intro.md").write_text("# Intro\n\nNow a single short paragraph.\n")
    report = run(source, client, store=store)
    assert sum(len(r.chunk_ids) for r in store.records().values()) == report.points
    assert {u: r.chunk_ids for u, r in store.records().items()} == point_ids_by_uri(client)


def test_a_run_cut_off_before_postgres_is_completed_by_the_next_without_re_embedding(
    source: Path, client: QdrantClient, store: DocumentStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(record: object) -> None:
        raise ConnectionError("Postgres went away")

    with monkeypatch.context() as m:
        m.setattr(store, "save", fail)
        with pytest.raises(ConnectionError):
            run(source, client, store=store)
    # The run stopped at the first document: in Qdrant, but not in Postgres.
    (cut_off,) = point_ids_by_uri(client)
    assert store.records() == {}
    embedder = CountingEmbedder()
    report = run(source, client, embedder, store=store)
    assert report.recorded == [cut_off] and len(report.indexed) == 1
    assert cut_off not in report.indexed and report.unchanged == 0
    first_doc = {
        p.payload["text"]
        for p in points(client)
        if p.payload and p.payload["source_uri"] == cut_off
    }
    assert embedder.embedded and not set(embedder.embedded) & first_doc  # not re-embedded
    assert {u: r.chunk_ids for u, r in store.records().items()} == point_ids_by_uri(client)
    assert run(source, client, store=store).unchanged == 2  # and it stays settled


def test_a_repaired_record_keeps_the_model_version_qdrant_holds(
    source: Path, client: QdrantClient, store: DocumentStore
) -> None:
    """The model's Hub commit can move without a re-embed: record what made the vectors."""
    run(source, client, store=store)
    for uri in list(store.records()):
        store.delete(uri)

    class NewerEmbedder(FakeEmbedder):
        model_version = "fake-v2"

    run(source, client, NewerEmbedder(), store=store)
    assert {r.embed_model_version for r in store.records().values()} == {"fake-v1"}


def test_a_stored_file_that_stops_being_utf8_loses_its_row(
    source: Path, client: QdrantClient, store: DocumentStore
) -> None:
    run(source, client, store=store)
    (source / "intro.md").write_bytes("caf\xe9".encode("latin-1"))
    run(source, client, store=store)
    assert {Path(u).name for u in store.records()} == {"setup.markdown"}


def test_a_stored_file_that_becomes_blank_loses_its_row(
    source: Path, client: QdrantClient, store: DocumentStore
) -> None:
    run(source, client, store=store)
    (source / "intro.md").write_text("\n  \n")
    run(source, client, store=store)
    assert {Path(u).name for u in store.records()} == {"setup.markdown"}


def test_missing_tables_stop_the_run_before_qdrant_is_touched(
    source: Path, client: QdrantClient
) -> None:
    with pytest.raises(StoreNotReady, match="make migrate"):
        run(source, client, store=sqlite_store(tables=False))
    assert not client.collection_exists(COLLECTION)


# --- the `make ingest` command ---


@pytest.fixture
def cli_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_env: None, store: DocumentStore
) -> None:
    """A clean cwd, the fake embedder and a SQLite store that outlives each run."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ragforge, "make_embedder", lambda settings: FakeEmbedder())
    monkeypatch.setattr(ragforge.ingest, "make_store", lambda settings: store)
    monkeypatch.setattr(store.engine, "dispose", lambda: None)


@pytest.fixture
def cli(cli_env: None, monkeypatch: pytest.MonkeyPatch, client: QdrantClient) -> QdrantClient:
    """The command with in-memory Qdrant as well."""
    monkeypatch.setattr(ragforge.ingest, "make_client", lambda settings: client)
    monkeypatch.setattr(client, "close", lambda **kwargs: None)  # keep it for the next run
    return client


def test_the_command_reports_what_it_did(cli: QdrantClient, source: Path) -> None:
    first = runner.invoke(ragforge.ingest.app, [str(source)])
    assert first.exit_code == 0, first.output
    assert "Ingested 2 document(s), 0 unchanged" in first.output
    second = runner.invoke(ragforge.ingest.app, [str(source)])
    assert "Ingested 0 document(s), 2 unchanged" in second.output
    total = cli.count(COLLECTION).count
    assert f"{total} points in {COLLECTION}" in second.output


def test_the_command_reports_an_unreachable_qdrant_in_one_line(
    cli_env: None, monkeypatch: pytest.MonkeyPatch, source: Path
) -> None:
    monkeypatch.setenv("RAGFORGE_QDRANT_URL", "http://127.0.0.1:9")  # discard port: refused
    result = runner.invoke(ragforge.ingest.app, [str(source)])
    assert result.exit_code == 1
    assert "Cannot reach Qdrant at http://127.0.0.1:9" in result.output
    assert "make up" in result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize("status", [401, 403])
def test_the_command_reports_a_rejected_api_key_in_one_line(
    cli: QdrantClient, source: Path, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    def refuse(*args: object, **kwargs: object) -> bool:
        raise UnexpectedResponse(status, "Unauthorized", b"", httpx.Headers())

    monkeypatch.setattr(cli, "collection_exists", refuse)
    result = runner.invoke(ragforge.ingest.app, [str(source)])
    assert result.exit_code == 1
    assert "rejected the API key" in result.output
    assert "Traceback" not in result.output


def test_the_command_reports_an_unreadable_file_in_one_line(
    cli: QdrantClient, source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    read_bytes = Path.read_bytes

    def deny(self: Path) -> bytes:
        if self.name == "intro.md":
            raise PermissionError(13, "Permission denied", str(self))
        return read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", deny)
    result = runner.invoke(ragforge.ingest.app, [str(source)])
    assert result.exit_code == 1
    assert "Permission denied" in result.output and "intro.md" in result.output
    assert "Traceback" not in result.output


def test_the_command_reports_a_model_that_cannot_load_in_one_line(
    cli: QdrantClient, source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_model(settings: Settings) -> FakeEmbedder:
        raise OSError("model not found in the local cache")

    monkeypatch.setattr(ragforge, "make_embedder", no_model)
    result = runner.invoke(ragforge.ingest.app, [str(source)])
    assert result.exit_code == 1
    assert "OSError" in result.output or "model not found" in result.output
    assert "Traceback" not in result.output


def test_the_command_reports_bad_chunk_settings(
    cli: QdrantClient, source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RAGFORGE_CHUNK_TOKENS", "9999")
    result = runner.invoke(ragforge.ingest.app, [str(source)])
    assert result.exit_code == 2
    assert "chunk_tokens" in result.output


@pytest.mark.parametrize(
    ("url", "warns"),
    [
        ("http://localhost:6333", False),
        ("http://127.0.0.1:6333", False),
        ("http://[::1]:6333", False),
        ("http://qdrant.internal:6333", True),
        # urllib3, which qdrant-client uses, reads this host as evil.example
        ("http://evil.example\\@localhost:6333", True),
    ],
)
def test_plain_http_with_a_key_warns_only_for_a_remote_host(url: str, warns: bool) -> None:
    settings = Settings(qdrant_url=url, qdrant_api_key=SecretStr("k3y"))
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        make_client(settings).close()
    insecure = [w for w in caught if "insecure connection" in str(w.message)]
    assert bool(insecure) == warns


@pytest.mark.parametrize("url", ["http://u:p@localhost:6333", "http://user@qdrant.internal:6333"])
def test_a_qdrant_url_with_credentials_is_refused(url: str) -> None:
    with pytest.raises(IngestError, match="RAGFORGE_QDRANT_API_KEY"):
        make_client(Settings(qdrant_url=url))


def test_the_unreachable_message_never_echoes_credentials(
    cli_env: None, monkeypatch: pytest.MonkeyPatch, source: Path
) -> None:
    monkeypatch.setenv("RAGFORGE_QDRANT_URL", "http://127.0.0.1:9/some/path?token=s3cret")
    result = runner.invoke(ragforge.ingest.app, [str(source)])
    assert result.exit_code == 1
    assert "http://127.0.0.1:9." in result.output and "s3cret" not in result.output


def test_the_command_records_documents_in_postgres(
    cli: QdrantClient, source: Path, store: DocumentStore
) -> None:
    result = runner.invoke(ragforge.ingest.app, [str(source)])
    assert result.exit_code == 0, result.output
    assert sum(len(r.chunk_ids) for r in store.records().values()) == cli.count(COLLECTION).count


def test_the_command_reports_repaired_postgres_records(
    cli: QdrantClient, source: Path, store: DocumentStore
) -> None:
    runner.invoke(ragforge.ingest.app, [str(source)])
    store.delete(next(iter(store.records())))
    result = runner.invoke(ragforge.ingest.app, [str(source)])
    assert result.exit_code == 0, result.output
    assert "1 unchanged" in result.output and "1 re-recorded in Postgres" in result.output


def test_the_command_reports_missing_tables_in_one_line(
    cli: QdrantClient, source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ragforge.ingest, "make_store", lambda settings: sqlite_store(False))
    result = runner.invoke(ragforge.ingest.app, [str(source)])
    assert result.exit_code == 1
    assert "make migrate" in result.output
    assert "Traceback" not in result.output


def test_the_command_reports_an_unreachable_postgres_in_one_line(
    clean_env: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ragforge, "make_embedder", lambda settings: FakeEmbedder())
    monkeypatch.setenv("RAGFORGE_DATABASE_URL", "postgresql://127.0.0.1:9/rag")  # refused
    monkeypatch.setenv("RAGFORGE_DATABASE_PASSWORD", "s3cret")
    result = runner.invoke(ragforge.ingest.app, [str(source)])
    assert result.exit_code == 1
    assert "Cannot connect to Postgres at 127.0.0.1:9." in result.output
    assert "make up" in result.output
    assert "s3cret" not in result.output and "Traceback" not in result.output


def test_the_command_reports_a_rejected_database_password_in_one_line(
    cli: QdrantClient, source: Path, store: DocumentStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse() -> None:
        raise OperationalError(
            "connect", {}, Exception('password authentication failed for user "ragforge"')
        )

    monkeypatch.setattr(store, "records", refuse)
    result = runner.invoke(ragforge.ingest.app, [str(source)])
    assert result.exit_code == 1
    assert "Postgres rejected the user or password" in result.output
    assert 'ragforge"' not in result.output and "Traceback" not in result.output


def test_a_database_url_with_credentials_stops_the_command(
    clean_env: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RAGFORGE_DATABASE_URL", "postgresql://u:pw@localhost:5432/rag")
    result = runner.invoke(ragforge.ingest.app, [str(source)])
    assert result.exit_code == 2
    assert "RAGFORGE_DATABASE_USER" in result.output and "pw@" not in result.output


def test_the_connect_message_names_a_host_given_in_the_query(
    clean_env: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ragforge, "make_embedder", lambda settings: FakeEmbedder())
    monkeypatch.setenv("RAGFORGE_DATABASE_URL", "postgresql:///rag?host=127.0.0.1&port=9")
    result = runner.invoke(ragforge.ingest.app, [str(source)])
    assert result.exit_code == 1
    assert "Cannot connect to Postgres at 127.0.0.1:9." in result.output


def raise_from_records(
    store: DocumentStore, monkeypatch: pytest.MonkeyPatch, orig: Exception
) -> None:
    def fail() -> None:
        raise OperationalError("SELECT", {}, orig)

    monkeypatch.setattr(store, "records", fail)


def test_the_command_names_a_missing_database(
    cli: QdrantClient, source: Path, store: DocumentStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    raise_from_records(store, monkeypatch, Exception('database "rag" does not exist'))
    result = runner.invoke(ragforge.ingest.app, [str(source)])
    assert result.exit_code == 1
    assert "Postgres has no database ragforge" in result.output  # from settings, not the error
    assert "make up" not in result.output


def test_a_server_error_mid_run_is_not_reported_as_unreachable(
    cli: QdrantClient, source: Path, store: DocumentStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    raise_from_records(store, monkeypatch, psycopg.errors.DeadlockDetected("deadlock on x"))
    result = runner.invoke(ragforge.ingest.app, [str(source)])
    assert result.exit_code == 1
    assert "Postgres answered with an error (DeadlockDetected)" in result.output
    assert "deadlock on x" not in result.output and "make up" not in result.output


def test_missing_tables_stop_the_run_before_the_model_loads(
    source: Path, client: QdrantClient
) -> None:
    class LazyEmbedder(FakeEmbedder):
        loaded = False

        def __getattribute__(self, name: str) -> object:
            if name == "max_tokens":  # the real embedder downloads and loads the model here
                object.__setattr__(self, "loaded", True)
            return object.__getattribute__(self, name)

    embedder = LazyEmbedder()
    with pytest.raises(StoreNotReady):
        run(source, client, embedder, store=sqlite_store(tables=False))
    assert not embedder.loaded


def test_a_repaired_record_keeps_the_time_its_vectors_were_made(
    source: Path, client: QdrantClient, store: DocumentStore
) -> None:
    run(source, client, store=store)
    made = datetime(2026, 1, 2, 3, 4, 5)
    with store.engine.begin() as conn:  # an old run; then the row's model version drifts
        conn.execute(documents.update().values(indexed_at=made, embed_model_version="stale"))
    report = run(source, client, store=store)
    assert len(report.recorded) == 2
    with store.engine.connect() as conn:
        assert set(conn.scalars(select(documents.c.indexed_at))) == {made}


def test_switching_models_and_back_does_not_keep_the_other_models_time(
    source: Path, client: QdrantClient, store: DocumentStore
) -> None:
    """One row per document: once model B overwrote the row, A's time is unknown."""

    class ModelB(FakeEmbedder):
        model_name = "fake/model-b"

    run(source, client, store=store)
    run(source, client, ModelB(), store=store)
    b_time = datetime(2026, 1, 2, 3, 4, 5)
    with store.engine.begin() as conn:
        conn.execute(documents.update().values(indexed_at=b_time))
    report = run(source, client, store=store)  # back to A: its vectors are still stored
    assert len(report.recorded) == 2 and report.indexed == []
    assert {r.collection for r in store.records().values()} == {COLLECTION}
    with store.engine.connect() as conn:
        assert b_time not in set(conn.scalars(select(documents.c.indexed_at)))


def test_a_wiped_qdrant_is_re_embedded_and_postgres_follows(
    source: Path, client: QdrantClient, store: DocumentStore
) -> None:
    run(source, client, store=store)
    client.delete_collection(COLLECTION)
    report = run(source, client, store=store)
    assert len(report.indexed) == 2 and report.recorded == []
    assert {u: r.chunk_ids for u, r in store.records().items()} == point_ids_by_uri(client)
