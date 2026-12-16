# Getting started

ragforge answers questions over your own documents and cites the passages it used.
It runs in two modes.

## Embedded mode

Embedded mode needs no Docker and no API key. It keeps its index on disk in
`.ragforge/` and runs the embedding model on your CPU.

```bash
uv sync
uv run ragforge index ./docs
uv run ragforge ask ./docs "How do I rotate the API key?"
```

The first run downloads the embedding model (BAAI/bge-small-en-v1.5, about 130 MB).
Later runs re-embed only the files that changed.

## Service mode

Service mode runs Qdrant and Postgres in Docker and serves an HTTP API.

1. Copy `.env.example` to `.env` and set `RAGFORGE_QDRANT_API_KEY` and
   `RAGFORGE_DATABASE_PASSWORD`. `openssl rand -base64 24` makes a good value.
2. Run `make up` to start the services. It waits until both are healthy.
3. Run `make ingest SOURCE=./samples/docs` to load documents.
4. Run `make api` and open http://localhost:8000/docs.

`make down` stops the services and keeps their data.
