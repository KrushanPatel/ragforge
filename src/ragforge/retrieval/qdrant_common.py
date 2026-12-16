"""Qdrant helpers shared by embedded mode (local mode on disk) and the ingest pipeline
(the Qdrant server). Both talk to a ``QdrantClient``, so the incremental-sync logic
lives here once."""

import re
from collections.abc import Collection, Iterable
from pathlib import Path

from qdrant_client import QdrantClient, models


def find_files(root: Path, suffixes: Collection[str]) -> list[Path]:
    """Files under ``root`` with one of ``suffixes``, skipping hidden folders like .git."""
    if root.is_file():
        return [root] if root.suffix.lower() in suffixes else []
    return sorted(
        p
        for p in root.rglob("*")
        if p.is_file()
        and p.suffix.lower() in suffixes
        and not any(part.startswith(".") for part in p.relative_to(root).parts)
    )


def match(**values: str) -> models.Filter:
    """A filter for points whose payload has all of ``values``."""
    return models.Filter(
        must=[
            models.FieldCondition(key=k, match=models.MatchValue(value=v))
            for k, v in values.items()
        ]
    )


def collection_name(model_name: str) -> str:
    """One collection per embedding model, so vectors of different models never mix."""
    return "ragforge_" + re.sub(r"\W", "_", model_name)


class CollectionMismatch(ValueError):
    """An existing collection's vectors don't fit the embedding model."""


def ensure_collection(client: QdrantClient, name: str, dim: int) -> None:
    """Create the collection for ``dim``-sized cosine vectors, or check that it fits."""
    if not client.collection_exists(name):
        client.create_collection(
            name, vectors_config=models.VectorParams(size=dim, distance=models.Distance.COSINE)
        )
        return
    vectors = client.get_collection(name).config.params.vectors
    size = vectors.size if isinstance(vectors, models.VectorParams) else None
    if size != dim:
        raise CollectionMismatch(
            f"Qdrant collection {name} holds {size}-dimension vectors, but the model makes "
            f"{dim}. Point the model setting back, or move the old collection aside."
        )


def stored_versions(
    client: QdrantClient,
    collection: str,
    scope: models.Filter | None,
    key: str,
    fields: Iterable[str],
    count_as: str | None = None,
) -> dict[str, dict[str, object]]:
    """For each ``key`` value among the points in ``scope``, its payload ``fields``.

    The fields hold whatever says a stored item is up to date (a content hash, the
    chunk settings), so a caller re-embeds only what changed. With ``count_as``, each
    entry also gets the number of points stored under that name, so a caller can tell
    a complete item from one an interrupted run left half-written.
    """
    fields = tuple(fields)
    versions: dict[str, dict[str, object]] = {}
    offset = None
    while True:
        points, offset = client.scroll(
            collection,
            scope,
            limit=1000,
            offset=offset,
            with_payload=[key, *fields],
            with_vectors=False,
        )
        for p in points:
            payload = p.payload or {}
            entry = versions.setdefault(payload[key], {f: payload.get(f) for f in fields})
            if count_as:
                entry[count_as] = int(str(entry.get(count_as, 0))) + 1
        if offset is None:
            return versions
