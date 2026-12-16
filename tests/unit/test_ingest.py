"""Synchronous Markdown ingest into Qdrant (Task 3a): in-memory Qdrant, fake embedder."""

import uuid
import warnings
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from conftest import FakeEmbedder
from pydantic import SecretStr
from qdrant_client import QdrantClient, models
from qdrant_client.http.exceptions import UnexpectedResponse
from typer.testing import CliRunner

import ragforge
import ragforge.ingest
from ragforge.config import Settings
from ragforge.ingest import IngestError, IngestReport, ingest, make_client
from ragforge.retrieval.qdrant_common import CollectionMismatch, collection_name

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
) -> IngestReport:
    return ingest(source, client, embedder or FakeEmbedder(), tokens, overlap)


def test_ingest_stores_every_markdown_file_with_the_full_payload(
    source: Path, client: QdrantClient
) -> None:
    report = run(source, client)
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
    source: Path, client: QdrantClient
) -> None:
    run(source, client)
    for p in points(client):
        assert p.payload is not None
        key = f"{p.payload['source_uri']}:{p.payload['version']}:{p.payload['chunk_index']}"
        assert p.id == str(uuid.uuid5(uuid.NAMESPACE_URL, key))


def test_chunk_indexes_run_from_zero_for_each_document(source: Path, client: QdrantClient) -> None:
    run(source, client)
    by_doc: dict[str, list[int]] = {}
    for p in points(client):
        assert p.payload is not None
        by_doc.setdefault(p.payload["doc_id"], []).append(p.payload["chunk_index"])
    assert all(sorted(ix) == list(range(len(ix))) for ix in by_doc.values())


def test_the_collection_vector_size_comes_from_the_model(
    source: Path, client: QdrantClient
) -> None:
    run(source, client)
    vectors = client.get_collection(COLLECTION).config.params.vectors
    assert isinstance(vectors, models.VectorParams)
    assert vectors.size == FakeEmbedder.dim
    assert all(
        isinstance(p.vector, list) and len(p.vector) == FakeEmbedder.dim for p in points(client)
    )


def test_a_second_run_adds_nothing_and_embeds_nothing(source: Path, client: QdrantClient) -> None:
    first = run(source, client)
    ids = {p.id for p in points(client)}
    embedder = CountingEmbedder()
    second = run(source, client, embedder)
    assert {p.id for p in points(client)} == ids
    assert second.points == first.points
    assert second.indexed == [] and second.unchanged == 2
    assert embedder.embedded == []


def test_an_edited_file_is_re_embedded_alone_and_leaves_no_stale_chunks(
    source: Path, client: QdrantClient
) -> None:
    run(source, client)
    (source / "intro.md").write_text("# Intro\n\nNow a single short paragraph.\n")
    embedder = CountingEmbedder()
    report = run(source, client, embedder)
    assert [Path(p).name for p in report.indexed] == ["intro.md"]
    assert all("Setup" not in t for t in embedder.embedded)
    texts = [
        p.payload["text"]
        for p in points(client)
        if p.payload and p.payload["source_uri"].endswith("intro.md")
    ]
    assert texts == ["# Intro\n\nNow a single short paragraph."]


def test_changing_the_chunk_settings_re_embeds(source: Path, client: QdrantClient) -> None:
    run(source, client, tokens=40)
    report = run(source, client, tokens=20)
    assert len(report.indexed) == 2
    assert {p.payload["chunk_config"] for p in points(client) if p.payload} == {"recursive:20:5"}


def test_a_file_that_is_not_utf8_is_skipped(source: Path, client: QdrantClient) -> None:
    (source / "latin1.md").write_bytes("caf\xe9".encode("latin-1"))
    report = run(source, client)
    assert [Path(p).name for p in report.skipped] == ["latin1.md"]
    assert len(report.indexed) == 2


def uris(client: QdrantClient) -> set[str]:
    return {Path(p.payload["source_uri"]).name for p in points(client) if p.payload}


def test_a_stored_file_that_stops_being_utf8_loses_its_points(
    source: Path, client: QdrantClient
) -> None:
    run(source, client)
    (source / "intro.md").write_bytes("caf\xe9".encode("latin-1"))
    report = run(source, client)
    assert [Path(p).name for p in report.skipped] == ["intro.md"]
    assert uris(client) == {"setup.markdown"}


def test_a_stored_file_that_becomes_blank_loses_its_points(
    source: Path, client: QdrantClient
) -> None:
    run(source, client)
    (source / "intro.md").write_text("\n  \n")
    report = run(source, client)
    assert [Path(p).name for p in report.indexed] == ["intro.md"]
    assert uris(client) == {"setup.markdown"}
    assert run(source, client).unchanged == 2  # and it stays settled


def test_a_partly_stored_document_is_re_embedded(source: Path, client: QdrantClient) -> None:
    """A run cut off between upsert batches must not leave a document that looks current."""
    run(source, client)
    intro = [p for p in points(client) if p.payload and p.payload["chunk_index"] == 1]
    client.delete(COLLECTION, models.PointIdsList(points=[intro[0].id]))
    report = run(source, client)
    assert [Path(p).name for p in report.indexed] == ["intro.md"]
    assert report.unchanged == 1
    assert run(source, client).unchanged == 2


def test_large_documents_are_upserted_in_batches(
    source: Path, client: QdrantClient, monkeypatch: pytest.MonkeyPatch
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
    report = run(source, client, tokens=10, overlap=0)
    assert max(calls) == 2 and sum(calls) == report.points > 4


def test_a_collection_of_another_vector_size_is_an_error(
    source: Path, client: QdrantClient
) -> None:
    client.create_collection(
        COLLECTION, vectors_config=models.VectorParams(size=8, distance=models.Distance.COSINE)
    )
    with pytest.raises(CollectionMismatch, match="8-dimension"):
        run(source, client)


@pytest.mark.parametrize(
    ("tokens", "overlap", "message"),
    [(600, 50, "at most 512"), (40, 40, "smaller than"), (40, -1, "smaller than")],
)
def test_bad_chunk_settings_are_rejected_before_anything_is_stored(
    source: Path, client: QdrantClient, tokens: int, overlap: int, message: str
) -> None:
    with pytest.raises(IngestError, match=message):
        run(source, client, tokens=tokens, overlap=overlap)
    assert not client.collection_exists(COLLECTION)


def test_a_source_without_markdown_is_an_error(tmp_path: Path, client: QdrantClient) -> None:
    (tmp_path / "a.txt").write_text("text only\n")
    with pytest.raises(IngestError, match="No .md or .markdown files"):
        run(tmp_path, client)


def test_the_sample_corpus_ingests(client: QdrantClient) -> None:
    report = run(REPO / "samples" / "docs", client, tokens=400, overlap=50)
    assert len(report.indexed) >= 4 and not report.skipped
    assert report.points >= len(report.indexed)


# --- the `make ingest` command ---


@pytest.fixture
def cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_env: None, client: QdrantClient
) -> QdrantClient:
    """The command with in-memory Qdrant and the fake embedder, in a clean cwd."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ragforge, "make_embedder", lambda settings: FakeEmbedder())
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
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_env: None, source: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ragforge, "make_embedder", lambda settings: FakeEmbedder())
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
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_env: None, source: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ragforge, "make_embedder", lambda settings: FakeEmbedder())
    monkeypatch.setenv("RAGFORGE_QDRANT_URL", "http://127.0.0.1:9/some/path?token=s3cret")
    result = runner.invoke(ragforge.ingest.app, [str(source)])
    assert result.exit_code == 1
    assert "http://127.0.0.1:9." in result.output and "s3cret" not in result.output
