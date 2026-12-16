"""Synchronous ingest (Task 3a): Markdown files → recursive token chunks → embeddings →
the Qdrant server, with a record of each document and chunk in Postgres (Task 3b).
``make ingest SOURCE=...`` runs it.

Re-running is safe: point IDs are derived from (source URI, content version, chunk
index), and a document is re-embedded only when its content or the chunk settings
changed. A changed document's old points are dropped first, so no stale chunks remain.
Files deleted from the source keep their points for now (Task 8 propagates deletes).

Each document is written to Qdrant first, then to Postgres in one transaction. A run
cut off between the two leaves Qdrant current and Postgres behind; the next run sees
that and rewrites the Postgres rows alone, without embedding again.
"""

import hashlib
import uuid
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated

import typer
from qdrant_client import QdrantClient, models
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse
from rich.console import Console
from rich.markup import escape
from sqlalchemy.exc import DBAPIError
from urllib3.util import parse_url

import ragforge
from ragforge.chunking import split_tokens
from ragforge.config import Settings
from ragforge.embeddings import Embedder
from ragforge.retrieval.qdrant_common import (
    CollectionMismatch,
    collection_name,
    ensure_collection,
    find_files,
    match,
    stored_versions,
)
from ragforge.storage import (
    DocumentRecord,
    DocumentStore,
    StoreError,
    StoreNotReady,
    make_engine,
)
from ragforge.storage.db import explain

SUFFIXES = {".md", ".markdown"}
# A stored document is up to date only if these match and all its chunks are stored.
VERSION_FIELDS = ("version", "chunk_config", "chunk_count")
UPSERT_BATCH = 256
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "[::1]"}


class IngestError(ValueError):
    """Ingest can't start: the settings don't fit the model."""


class NoDocuments(IngestError):
    """The source holds no Markdown that can be ingested."""


@dataclass
class IngestReport:
    collection: str
    indexed: list[str] = field(default_factory=list)  # source URIs (re-)embedded
    recorded: list[str] = field(default_factory=list)  # only their Postgres rows rewritten
    unchanged: int = 0
    skipped: list[str] = field(default_factory=list)  # not UTF-8
    points: int = 0  # in the whole collection, after the run


def ingest(
    source: Path,
    client: QdrantClient,
    store: DocumentStore,
    embedder: Embedder,
    chunk_tokens: int,
    overlap_tokens: int,
) -> IngestReport:
    """Bring the collection for ``embedder``'s model, and its record in ``store``, in
    line with the Markdown under ``source``."""
    # First, as it is cheap and writes nothing: a missing table or an unreachable
    # Postgres must not cost a model download first.
    records = store.records()
    try:
        limit = embedder.max_tokens  # the first use loads the model
    except ValueError as e:
        raise IngestError(str(e)) from None
    if chunk_tokens > limit:
        raise IngestError(
            f"chunk_tokens={chunk_tokens} is more than {embedder.model_name} reads: "
            f"at most {limit} tokens"
        )
    if not 0 <= overlap_tokens < chunk_tokens:
        raise IngestError(
            f"chunk_overlap_tokens={overlap_tokens} must be 0 or more and smaller than "
            f"chunk_tokens={chunk_tokens}"
        )
    files = find_files(source, SUFFIXES)
    if not files:
        raise NoDocuments(f"No .md or .markdown files under {source}")
    collection = collection_name(embedder.model_name)
    ensure_collection(client, collection, embedder.dim)
    stored = stored_versions(
        client,
        collection,
        None,
        "source_uri",
        (*VERSION_FIELDS, "embed_model_version"),
        count_as="stored_points",
    )
    chunk_config = f"recursive:{chunk_tokens}:{overlap_tokens}"
    report = IngestReport(collection)
    for file in files:
        uri, data = file.resolve().as_uri(), file.read_bytes()
        version = {"version": hashlib.sha256(data).hexdigest(), "chunk_config": chunk_config}
        current = stored.get(uri)
        if current is not None and _is_current(current, version):
            # The model version that made the stored vectors, which may predate this one.
            made_by = str(current["embed_model_version"])
            chunk_count = int(str(current["chunk_count"]))
            expected = _record(uri, version, chunk_count, collection, embedder.model_name, made_by)
            if records.get(uri) == expected:
                report.unchanged += 1
            else:  # a run stopped between Qdrant and Postgres, or Postgres was reset
                store.save(expected, new_vectors=False)
                report.recorded.append(uri)
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            if uri in stored:  # drop an older UTF-8 version, so nothing stale is cited
                client.delete(collection, match(source_uri=uri))
            if uri in records:
                store.delete(uri)
            report.skipped.append(uri)
            continue
        chunks = split_tokens(text, embedder.count_tokens, chunk_tokens, overlap_tokens)
        if not chunks and uri not in stored and uri not in records:
            report.unchanged += 1  # blank, and nothing stored to drop
            continue
        _replace_document(client, store, collection, embedder, uri, version, chunks)
        report.indexed.append(uri)
    if not (report.indexed or report.unchanged or report.recorded):
        raise NoDocuments(
            f"No UTF-8 .md or .markdown files under {source} "
            f"({len(report.skipped)} skipped as not UTF-8)"
        )
    report.points = client.count(collection).count
    return report


def _is_current(stored: dict[str, object], version: dict[str, str]) -> bool:
    """True if the stored document has this version and all of its chunks.

    A run that stopped between upsert batches leaves fewer points than ``chunk_count``,
    so the next run re-embeds the document instead of trusting the partial copy.
    """
    if any(stored.get(k) != v for k, v in version.items()):
        return False
    return stored.get("stored_points") == stored.get("chunk_count")


def _doc_id(uri: str) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_URL, uri)


def _point_id(uri: str, version: str, chunk_index: int) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"{uri}:{version}:{chunk_index}")


def _record(
    uri: str,
    version: dict[str, str],
    chunk_count: int,
    collection: str,
    embed_model: str,
    embed_model_version: str,
) -> DocumentRecord:
    """The Postgres record of a document whose points are stored as ``_replace_document``
    writes them."""
    return DocumentRecord(
        doc_id=_doc_id(uri),
        source_uri=uri,
        version=version["version"],
        chunk_config=version["chunk_config"],
        collection=collection,
        embed_model=embed_model,
        embed_model_version=embed_model_version,
        chunk_ids=tuple(_point_id(uri, version["version"], i) for i in range(chunk_count)),
    )


def _replace_document(
    client: QdrantClient,
    store: DocumentStore,
    collection: str,
    embedder: Embedder,
    uri: str,
    version: dict[str, str],
    chunks: list[str],
) -> None:
    """Embed ``chunks`` and make them the document's points, then its Postgres record.

    No chunks (a blank file) removes the document from both.
    """
    client.delete(collection, match(source_uri=uri))
    if not chunks:
        store.delete(uri)
        return
    vectors = embedder.embed_documents(chunks)
    payload = {
        "doc_id": str(_doc_id(uri)),
        "source_uri": uri,
        "embed_model": embedder.model_name,
        "embed_model_version": embedder.model_version,
        "chunk_count": len(chunks),
        **version,
    }
    points = [
        models.PointStruct(
            id=str(_point_id(uri, version["version"], i)),
            vector=vector,
            payload=payload | {"chunk_index": i, "text": text},
        )
        for i, (text, vector) in enumerate(zip(chunks, vectors, strict=True))
    ]
    for start in range(0, len(points), UPSERT_BATCH):
        client.upsert(collection, points[start : start + UPSERT_BATCH], wait=True)
    record = _record(
        uri, version, len(chunks), collection, embedder.model_name, embedder.model_version
    )
    store.save(record)  # after Qdrant: a failure here is repaired by the next run


# --- the command (`make ingest`, apps/ingestion/cli.py) ---

app = typer.Typer(
    help="Ingest Markdown into the Qdrant server and record it in Postgres.",
    add_completion=False,
    pretty_exceptions_show_locals=False,  # a traceback must never print the API key
)
console = Console()
err = Console(stderr=True)


def _server(url: str) -> str:
    """scheme://host:port only: safe to print, as a URL from env may carry credentials."""
    p = parse_url(url)
    return f"{p.scheme}://{p.host}" + (f":{p.port}" if p.port else "")


def make_client(settings: Settings) -> QdrantClient:
    key = settings.qdrant_api_key
    # Parse as qdrant-client does (urllib3), so this check sees the host it will call.
    url = parse_url(settings.qdrant_url)
    if url.auth:
        raise IngestError(
            "qdrant_url must not hold a user or password; use RAGFORGE_QDRANT_API_KEY"
        )
    with warnings.catch_warnings():
        if url.host in LOOPBACK_HOSTS:
            # The key never leaves this machine, so plain http is fine here. For any
            # other host, qdrant-client's warning about it stays on.
            warnings.filterwarnings("ignore", "Api key is used with an insecure connection")
        # No version check on connect: it costs a request and, with Qdrant down, prints
        # a warning ahead of our own one-line error. docker-compose.yml pins the server
        # to the client's release line.
        return QdrantClient(
            url=settings.qdrant_url,
            api_key=key.get_secret_value() if key else None,
            check_compatibility=False,
        )


def make_store(settings: Settings) -> DocumentStore:
    return DocumentStore(make_engine(settings))


def _fail(message: str, code: int) -> typer.Exit:
    err.print(f"[red]Ingest failed:[/] {escape(message)}", highlight=False, soft_wrap=True)
    return typer.Exit(code)


@app.command()
def main(
    source: Annotated[
        Path, typer.Argument(exists=True, help="Folder (or file) of Markdown documents.")
    ],
) -> None:
    """Chunk, embed and upsert the Markdown under SOURCE. Safe to re-run."""
    settings = ragforge.load_settings()
    try:
        store = make_store(settings)
        client = make_client(settings)
    except (IngestError, StoreError) as e:
        raise _fail(str(e), 2) from None
    try:
        report = ingest(
            source,
            client,
            store,
            ragforge.make_embedder(settings),
            settings.chunk_tokens,
            settings.chunk_overlap_tokens,
        )
    except NoDocuments as e:
        raise _fail(str(e), 1) from None
    except IngestError as e:
        raise _fail(f"{e} (check configs/ or RAGFORGE_* settings)", 2) from None
    except CollectionMismatch as e:
        raise _fail(str(e), 1) from None
    except ResponseHandlingException:
        server = _server(settings.qdrant_url)
        raise _fail(f"Cannot reach Qdrant at {server}. Start it with `make up`.", 1) from None
    except UnexpectedResponse as e:
        if e.status_code in (401, 403):
            raise _fail("Qdrant rejected the API key (RAGFORGE_QDRANT_API_KEY).", 1) from None
        raise _fail(f"Qdrant answered HTTP {e.status_code}.", 1) from None
    except StoreNotReady as e:
        raise _fail(str(e), 1) from None
    except DBAPIError as e:
        raise _fail(explain(e, settings.database_url), 1) from None
    except OSError as e:  # an unreadable file, or the model can't be downloaded or read
        where = f": {e.filename}" if e.filename else ""
        raise _fail(f"{e.strerror or type(e).__name__}{where}", 1) from None
    finally:
        client.close()
        store.engine.dispose()
    for uri in report.skipped:
        console.print(f"[yellow]skipped (not UTF-8):[/] {escape(uri)}")
    recorded = f", {len(report.recorded)} re-recorded in Postgres" if report.recorded else ""
    console.print(
        f"Ingested {len(report.indexed)} document(s), {report.unchanged} unchanged{recorded}, "
        f"{len(report.skipped)} skipped. {report.points} points in {report.collection}",
        soft_wrap=True,
    )
