"""Postgres record of what is indexed (Task 3b): one row per document, one per chunk.

Qdrant holds the vectors and the chunk text. Postgres records which documents are in
which collection, at which version, and the ID of every chunk's point, so the two can
be compared. The schema is created by the Alembic migrations in ``migrations/``; the
tables below must stay in step with them (a unit test compares the two).
"""

import uuid
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError, DBAPIError, OperationalError

from ragforge.config import URL_USERINFO, Settings

# libpq parameters that carry a secret: they belong in env vars, not in database_url.
# passfile and service stay allowed: they name files that hold the password.
SECRET_PARAMS = {"user", "password", "sslpassword"}
# Seconds to wait for a connection before reporting Postgres as unreachable.
CONNECT_TIMEOUT = 5
# libpq's messages for a login refused (as opposed to a server not reached). SQLSTATE
# isn't set on connect errors (there is no result yet), so match the text. They are
# only matched, never shown: the message can name hosts and users.
PG_AUTH_MARKERS = (
    "authentication failed",
    "no password supplied",
    "pg_hba.conf",
    'role "',
)

metadata = sa.MetaData()

documents = sa.Table(
    "documents",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),  # uuid5 of source_uri: Qdrant's doc_id
    sa.Column("source_uri", sa.Text, nullable=False, unique=True),
    sa.Column("version", sa.Text, nullable=False),  # content sha256
    sa.Column("chunk_config", sa.Text, nullable=False),
    sa.Column("chunk_count", sa.Integer, nullable=False),
    sa.Column("collection", sa.Text, nullable=False),
    sa.Column("embed_model", sa.Text, nullable=False),
    sa.Column("embed_model_version", sa.Text, nullable=False),
    sa.Column(
        "indexed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
)

chunks = sa.Table(
    "chunks",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),  # the Qdrant point ID
    sa.Column(
        "doc_id",
        sa.Uuid,
        sa.ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
    ),
    sa.Column("chunk_index", sa.Integer, nullable=False),
    sa.UniqueConstraint("doc_id", "chunk_index"),
)


class StoreError(ValueError):
    """The database settings can't be used."""


class StoreNotReady(RuntimeError):
    """The database is reachable but has no ragforge tables yet."""


@dataclass(frozen=True)
class DocumentRecord:
    """What is indexed for one document: compared field by field to decide whether
    Postgres is up to date."""

    doc_id: uuid.UUID
    source_uri: str
    version: str
    chunk_config: str
    collection: str
    embed_model: str
    embed_model_version: str
    chunk_ids: tuple[uuid.UUID, ...]  # in chunk_index order


class DocumentStore:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def records(self) -> dict[str, DocumentRecord]:
        """Every stored document, by source URI."""
        with self.engine.connect() as conn:
            if not sa.inspect(conn).has_table("documents"):
                raise StoreNotReady("Postgres has no ragforge tables. Run `make migrate`.")
            ids: dict[uuid.UUID, list[uuid.UUID]] = {}
            for row in conn.execute(
                sa.select(chunks.c.doc_id, chunks.c.id).order_by(
                    chunks.c.doc_id, chunks.c.chunk_index
                )
            ):
                ids.setdefault(row.doc_id, []).append(row.id)
            return {
                row.source_uri: DocumentRecord(
                    doc_id=row.id,
                    source_uri=row.source_uri,
                    version=row.version,
                    chunk_config=row.chunk_config,
                    collection=row.collection,
                    embed_model=row.embed_model,
                    embed_model_version=row.embed_model_version,
                    chunk_ids=tuple(ids.get(row.id, ())),
                )
                for row in conn.execute(sa.select(documents))
            }

    def save(self, record: DocumentRecord, *, new_vectors: bool = True) -> None:
        """Replace the document's rows with ``record``, in one transaction.

        ``indexed_at`` is when this version's vectors were made. With ``new_vectors``
        false (only the record is rewritten), a stored row for the same version in the
        same collection keeps its time; otherwise it is now, as the true time is unknown.
        """
        with self.engine.begin() as conn:
            kept = None
            if not new_vectors:
                kept = conn.scalar(
                    sa.select(documents.c.indexed_at).where(
                        documents.c.source_uri == record.source_uri,
                        documents.c.version == record.version,
                        documents.c.collection == record.collection,
                    )
                )
            self._delete(conn, record.source_uri)
            conn.execute(
                documents.insert().values(
                    **({"indexed_at": kept} if kept is not None else {}),
                    id=record.doc_id,
                    source_uri=record.source_uri,
                    version=record.version,
                    chunk_config=record.chunk_config,
                    chunk_count=len(record.chunk_ids),
                    collection=record.collection,
                    embed_model=record.embed_model,
                    embed_model_version=record.embed_model_version,
                )
            )
            if record.chunk_ids:
                conn.execute(
                    chunks.insert(),
                    [
                        {"id": cid, "doc_id": record.doc_id, "chunk_index": i}
                        for i, cid in enumerate(record.chunk_ids)
                    ],
                )

    def delete(self, source_uri: str) -> None:
        with self.engine.begin() as conn:
            self._delete(conn, source_uri)

    @staticmethod
    def _delete(conn: sa.Connection, source_uri: str) -> None:
        # Chunks first: SQLite enforces ON DELETE CASCADE only with a pragma set.
        doc_ids = sa.select(documents.c.id).where(documents.c.source_uri == source_uri)
        conn.execute(chunks.delete().where(chunks.c.doc_id.in_(doc_ids)))
        conn.execute(documents.delete().where(documents.c.source_uri == source_uri))


def make_engine(settings: Settings) -> Engine:
    """An engine for ``database_url``, with the user and password from their own settings.

    The password goes into a URL object, never a string: SQLAlchemy masks it when the
    URL is printed or logged.
    """
    url = database_url(settings.database_url)
    if url.drivername == "postgresql":
        url = url.set(drivername="postgresql+psycopg")  # psycopg 3, already a dependency
    password = settings.database_password
    url = url.set(
        username=settings.database_user,
        password=password.get_secret_value() if password else None,
    )
    return create_engine(url, connect_args={"connect_timeout": CONNECT_TIMEOUT})


def database_url(value: str) -> URL:
    """``value`` parsed, once it is known to be a Postgres URL with no credentials in it.

    Errors never repeat ``value``: it may hold a password.
    """
    try:
        url = make_url(value)
    except (ArgumentError, ValueError):  # ValueError: a port that isn't a number,
        # as when the host is left out of user:password@host. Never shown: it may hold one.
        raise StoreError("database_url is not a URL (postgresql://host:port/database)") from None
    if url.get_backend_name() != "postgresql":
        raise StoreError("database_url must be a postgresql:// URL")
    query = {k.lower(): v if isinstance(v, str) else " ".join(v) for k, v in url.query.items()}
    if (
        url.username
        or url.password
        or SECRET_PARAMS & query.keys()
        or any(URL_USERINFO.search(v) for v in query.values())
    ):
        raise StoreError(
            "database_url must not hold a user or password; use RAGFORGE_DATABASE_USER "
            "and RAGFORGE_DATABASE_PASSWORD"
        )
    return url


def describe(url: URL) -> str:
    """host:port only, safe to print; a host given as ``?host=`` counts too."""
    host = url.host or url.query.get("host") or "localhost"
    port = url.port or url.query.get("port")
    return f"{host}" + (f":{port}" if port else "")


def explain(error: DBAPIError, setting: str) -> str:
    """One line on why a database call failed, for the CLI and ``make migrate``;
    ``setting`` is ``database_url``.

    psycopg's message is matched, never shown: it can name hosts and users.
    """
    reason = str(error.orig)
    # No SQLSTATE: the connection failed. With one (a deadlock, say), the server answered.
    connect_failed = getattr(error.orig, "sqlstate", None) is None
    if isinstance(error, OperationalError) and any(m in reason for m in PG_AUTH_MARKERS):
        return (
            "Postgres rejected the user or password "
            "(RAGFORGE_DATABASE_USER, RAGFORGE_DATABASE_PASSWORD)."
        )
    url = database_url(setting)
    if connect_failed and "does not exist" in reason:
        return f"Postgres has no database {url.database} (database_url)."
    if isinstance(error, OperationalError) and connect_failed:
        return f"Cannot connect to Postgres at {describe(url)}. Is it running (`make up`)?"
    return f"Postgres answered with an error ({type(error.orig).__name__})."
