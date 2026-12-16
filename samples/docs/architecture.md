# Architecture

ragforge is built as a pipeline of small parts with narrow interfaces, so each part
can be replaced without touching the others.

## Write path

Ingest reads Markdown, splits it into chunks, turns each chunk into a vector and
stores the vectors in Qdrant. Chunking is recursive: it splits at paragraph breaks
first, then at line breaks, then between sentences, then between words. It counts
size in the embedding model's own tokens, so a chunk never holds more text than the
model reads. Neighbouring chunks share a little text, so a sentence near a boundary
keeps its context.

Every stored chunk records its source document, the document's content hash, the
chunk's position and the exact embedding model version. Point IDs are derived from
those values, which makes ingest idempotent: running it twice stores the same points.

## Read path

A question is embedded with the same model, and Qdrant returns the nearest chunks.
The answer cites the chunks it used, so a reader can check every claim.

## Interfaces

- `Embedder` turns text into vectors and counts tokens. The default implementation
  runs sentence-transformers on the CPU.
- `Retriever` finds the chunks nearest a query vector.
- `Settings` is the only way code reads configuration.

## Services

Qdrant stores vectors. Postgres will store document and chunk metadata. Both run in
Docker for local development and listen on 127.0.0.1 only.
