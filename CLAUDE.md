# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project
ragforge: a production-grade RAG system built step by step. Stack: Typer CLI and (from Task 2b) a FastAPI query service; Qdrant for vectors (local mode embedded, server in production); Postgres for document metadata (Task 3b); sentence-transformers embeddings on CPU; an OpenAI-compatible LLM gateway (Ollama by default in dev); pydantic-settings config.
- Spec: `SPEC.md` (V1 scope, success criteria, boundaries), which summarizes `docs/PRD.md` (full requirements). Phased plan and architecture decisions: `tasks/plan.md`. Per-task acceptance criteria and expected files: `tasks/todo.md`.
- Much of the README describes the *planned* interface (Make targets, API, deployment). Check the code before assuming something exists.

## Tooling
- Use uv for everything: `uv run <cmd>`, `uv add <pkg>`, `uv add --dev <pkg>`. Never use `pip install`, and don't hand-edit `uv.lock`.
- torch comes from the CPU-only PyTorch index (`[tool.uv.sources]` in pyproject.toml). Don't add CUDA wheels.
- `make` targets wrap uv: `make install`, `make lint` (ruff check + format check + mypy), `make format` (auto-fix), `make test`, `make check` (lint + test), `make up` / `make down` (services), `make api` (API with reload), `make migrate` (Alembic `upgrade head` on Postgres), `make ingest SOURCE=...` (default `samples/docs`). `make help` lists these. README targets for later tasks (`eval`, `worker`, `build`, …) exist as stubs that exit 2 and name the task that adds them.
- mypy runs in strict mode on `src/`, `tests/` and `apps/` (config in `pyproject.toml`), locally, in pre-commit and in CI. Fix type errors rather than adding `# type: ignore`.
- pre-commit: `uv run pre-commit install` once; hooks run ruff, mypy and file hygiene checks through the project's uv environment.
- Run `/verify` (lint, format check, mypy, tests) before finishing a task.
- `/pr-fix [n]` fixes what blocks an open PR: failing CI, unresolved review comments, conflicts with `main`. It asks before committing or pushing, never force-pushes and never merges.
- Single test: `uv run pytest tests/unit/test_embedded.py::<test_name> -q`. Tests under `tests/integration/` need Docker (testcontainers) and are skipped by default; run them with `uv run pytest -m integration`. `pythonpath = ["tests/unit"]` is what lets any test do `from conftest import FakeEmbedder`; keep a single `conftest.py` and unique test file names (mypy and pytest reject duplicates).
- CLI: `uv run ragforge index <path>` and `uv run ragforge ask <path> "<question>"` (the first real run downloads the embedding model).

## Architecture (current: Phase 0 done, Phase 1 in progress; embedded mode)
- `src/ragforge/__init__.py` is the Typer app (`main` is the console-script entry point). Embedded mode needs no Docker or API key: it uses Qdrant **local mode** on disk in `.ragforge/` (gitignored), not the Docker server.
- Pipeline: `chunking.split_lines` (fixed-size, whole lines, 1-based line ranges for `path:line` citations) → `embeddings.Embedder` → `retrieval.LocalQdrantIndex`.
- `Embedder` and `Retriever` are Protocols shared with the production stack. `Embedder` also reports `model_version` (the Hub commit), `max_tokens` and `count_tokens()`, so chunking uses the model's own tokenizer; keep `FakeEmbedder` in `tests/unit/conftest.py` in step with it. Keep embedded-mode-specific code small (target: at most 300 non-blank, non-comment lines across the CLI and `retrieval/qdrant_local.py`) and behind these interfaces.
- Qdrant helpers used by both embedded mode and ingest (`find_files`, `match`, `collection_name`, `ensure_collection`, `stored_versions`) live in `retrieval/qdrant_common.py`; don't copy them. `LocalQdrantIndex.sync` is incremental: one collection per embedding model; points are scoped by `root` (the resolved indexed folder) and carry `VERSION_FIELDS` (file sha256 + chunk settings). A file is re-embedded only when one of those changes; deleted files and newly non-UTF-8 files have their points dropped. Point IDs are deterministic (uuid5), so re-indexing never duplicates.
- `SentenceTransformerEmbedder` imports torch lazily so the CLI starts fast. Don't import torch/sentence-transformers at module level.
- Tests never load a real model: they monkeypatch `ragforge.make_embedder` with a hashed bag-of-words `FakeEmbedder` and point `RAGFORGE_INDEX_DIR` at a tmp dir. Fixture docs are in `tests/fixtures/corpus/`. Follow the same pattern for new CLI tests.

## Ingest (Task 3a)
- `ragforge.ingest.ingest()` reads `.md`/`.markdown` under a source, chunks with `chunking.split_tokens` (recursive: paragraphs → lines → sentences → words, sized in model tokens, `chunk_tokens` / `chunk_overlap_tokens`), embeds, and upserts into the Qdrant server; `apps/ingestion/cli.py` is only the entry point for `make ingest`.
- One collection per embedding model (`collection_name`); its vector size comes from `Embedder.dim`, and a size mismatch is an error, never a silent recreate. Payload: `doc_id` (uuid5 of `source_uri`), `source_uri` (`file://` URI), `version` (content sha256), `chunk_config`, `chunk_index`, `chunk_count`, `text`, `embed_model`, `embed_model_version`. Point ID: uuid5 of `source_uri:version:chunk_index`.
- A document is re-embedded only when `version` or `chunk_config` changes, or fewer than `chunk_count` of its points are stored (an interrupted run); its old points are deleted first. A `qdrant_url` holding a user or password is refused. Deleted source files keep their points until Task 8.
- Tests use `QdrantClient(":memory:")` and the fake embedder; `make_client` is monkeypatched for the command.

## Postgres record (Task 3b)
- `ragforge.storage` (`storage/db.py`): SQLAlchemy Core tables `documents` (one row per source file: id = `doc_id`, `source_uri`, `version`, `chunk_config`, `chunk_count`, `collection`, `embed_model`, `embed_model_version`, `indexed_at`) and `chunks` (id = the Qdrant point ID, `doc_id`, `chunk_index`), plus `DocumentStore` (`records` / `save` / `delete`). The tables must match the Alembic migrations in `migrations/`; a test compares them (SQLite and, opt-in, Postgres). New schema = a new migration, never an edit to an applied one.
- Alembic config is `[tool.alembic]` in `pyproject.toml`; `migrations/env.py` takes the engine from `Settings` (`make_engine`), or from `config.attributes["engine"]` in tests. No URL or password goes in config files.
- `make_engine` builds the URL from `database_url` + `database_user` + `database_password`; `database_url` must be `postgresql://` with no credentials (userinfo, `user`/`password`/`sslpassword` query params). Postgres errors in the CLI are fixed messages, never exception text.
- Ingest reads `store.records()` before any Qdrant write (missing tables → "run `make migrate`"), writes Qdrant then Postgres per document (one transaction). If Qdrant is current but the Postgres record differs, only Postgres is rewritten (`report.recorded`, no re-embedding), with `embed_model_version` taken from the Qdrant payload. That repair keeps `indexed_at` (when the vectors were made) if the stored row has the same version. Postgres is read before the model loads. Postgres errors become one line through `storage.db.explain`, in the CLI and in `make migrate` (`migrations/env.py`). Both load settings through `config.load_checked()`, which turns every settings failure into a one-line `ConfigError` that never echoes a value. Unit tests use SQLite with `StaticPool`; the command's `make_store` is monkeypatched.

## LLM gateway (Task 4a)
- `generation/llm.py`: `LLMGateway.chat()` (sync, OpenAI-compatible `/chat/completions`) returns a `Completion` with `Usage` (model, prompt and completion tokens); a reply without valid `usage` is an error. `answer(gateway, question, hits)` is the one call the CLI and the API share. Failures are `LLMError` subclasses (`LLMTimeout`, `LLMUnreachable`, `LLMBadStatus` with `.status_code`, `LLMBadResponse`), one line with URL credentials redacted; map them to fixed labels in the API, never echo the text. Tests use `httpx.MockTransport` (`tests/unit/test_gateway.py`). Retries and fallback are Task 18.

## API (Task 2b)
- `ragforge.api.create_app()` builds the FastAPI app; `apps/api/main.py` is only the uvicorn entry point (`make api`, 127.0.0.1:8000, docs at `/docs`). Put API code in `src/ragforge/api/`, not in `apps/`.
- `/healthz` touches nothing. `/readyz` runs every `Check` (an async callable that raises `DependencyError("<short reason>")`) concurrently with a 2 s timeout and answers 503 naming the failures. Reasons are fixed labels (`unreachable`, `auth failed`, `not ready`, `timeout`, `error`); never return exception text, which can hold hosts or secrets.
- The Qdrant check calls `/collections` as well as `/readyz`, because Qdrant serves `/readyz` without the API key. Tests pass fake checks to `create_app(checks=...)`, and an `httpx.MockTransport` to `qdrant_check`; they never need Docker.

## Local services & config
- Embedded mode (above) needs no services. The production stack's services are defined in `docker-compose.yml` (profile `core`: Qdrant server + Postgres, ports on 127.0.0.1 only). `make up` starts them and waits until healthy; `make down` stops them and keeps the volumes. `make up` needs `RAGFORGE_QDRANT_API_KEY` and `RAGFORGE_DATABASE_PASSWORD` in `.env` (both services require credentials, even locally). If the services are needed and down, ask the user to run `make up` (or `/qdrant-up`). Never delete the volumes (`down -v`) unless the user asks.
- Config goes through pydantic-settings: `ragforge.config.Settings.load()` layers `configs/base.yaml` → `configs/$RAG_ENV.yaml` (default `dev`) → `.env` → `RAGFORGE_*` env vars. `RAGFORGE_CONFIG_DIR` (env or `.env`) points at another configs folder, for the API and containers. Secrets (`SecretStr` fields: `llm_api_key`, `qdrant_api_key`, `database_password`) come only from env; a secret, a URL with any user part (even just a username) or an unknown key in YAML is a `ConfigError`, which is why `database_user` is its own setting. Don't hardcode URLs or keys. Keep `Settings` the single config entry point, and list every new field in `configs/base.yaml` (except secrets) and `.env.example`; tests check both.

## Workflow
- Propose a short plan before implementing each step or feature, and wait for approval before writing code.
- Commits follow Conventional Commits and must be signed off (`git commit -s`): CI's DCO job rejects PRs with any commit lacking `Signed-off-by`.
- No Claude attribution anywhere in git or GitHub. The author, committer and `Signed-off-by` are the human's git identity only. Don't add `Co-Authored-By: Claude …` or any other Claude/Anthropic trailer to commits, and don't add "Generated with Claude Code" (or similar) to PR descriptions, issues or comments. This overrides any default attribution instructions.
- Run the code-reviewer agent after a task is implemented, before committing.
- `/dev-workflow` drives the lifecycle (spec → plan → build → test → constraints → review → … → ship) with these rules and gates built in; see `.claude/skills/dev-workflow/SKILL.md`.
