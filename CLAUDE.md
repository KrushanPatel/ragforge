# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project
ragforge: a production-grade RAG system built step by step. Stack: Typer CLI and (from Task 2b) a FastAPI query service; Qdrant for vectors (local mode embedded, server in production); Postgres for document metadata (Task 3b); sentence-transformers embeddings on CPU; an OpenAI-compatible LLM gateway (Ollama by default in dev); pydantic-settings config.
- Spec: `SPEC.md` (V1 scope, success criteria, boundaries), which summarizes `docs/PRD.md` (full requirements). Phased plan and architecture decisions: `tasks/plan.md`. Per-task acceptance criteria and expected files: `tasks/todo.md`.
- Much of the README describes the *planned* interface (Make targets, API, deployment). Check the code before assuming something exists.

## Tooling
- Use uv for everything: `uv run <cmd>`, `uv add <pkg>`, `uv add --dev <pkg>`. Never use `pip install`, and don't hand-edit `uv.lock`.
- torch comes from the CPU-only PyTorch index (`[tool.uv.sources]` in pyproject.toml). Don't add CUDA wheels.
- `make` targets wrap uv: `make install`, `make lint` (ruff check + format check + mypy), `make format` (auto-fix), `make test`, `make check` (lint + test). `make help` lists these. README targets for later tasks (`up`, `down`, `api`, `ingest`, `eval`, `worker`, `build`, …) exist as stubs that exit 2 and name the task that adds them.
- mypy runs in strict mode on `src/` and `tests/` (config in `pyproject.toml`), locally, in pre-commit and in CI. Fix type errors rather than adding `# type: ignore`.
- pre-commit: `uv run pre-commit install` once; hooks run ruff, mypy and file hygiene checks through the project's uv environment.
- Run `/verify` (lint, format check, mypy, tests) before finishing a task.
- Single test: `uv run pytest tests/unit/test_embedded.py::<test_name> -q`.
- CLI: `uv run ragforge index <path>` and `uv run ragforge ask <path> "<question>"` (the first real run downloads the embedding model).

## Architecture (current: Phase 0 done, Phase 1 in progress; embedded mode)
- `src/ragforge/__init__.py` is the Typer app (`main` is the console-script entry point). Embedded mode needs no Docker or API key: it uses Qdrant **local mode** on disk in `.ragforge/` (gitignored), not the Docker server.
- Pipeline: `chunking.split_lines` (fixed-size, whole lines, 1-based line ranges for `path:line` citations) → `embeddings.Embedder` → `retrieval.LocalQdrantIndex`.
- `Embedder` and `Retriever` are Protocols that the later production stack (Tasks 3a–4b) is meant to reuse. Keep embedded-mode-specific code small (target: at most 300 non-blank, non-comment lines across the CLI and `retrieval/qdrant_local.py`) and behind these interfaces.
- `LocalQdrantIndex.sync` is incremental: one collection per embedding model; points are scoped by `root` (the resolved indexed folder) and carry `VERSION_FIELDS` (file sha256 + chunk settings). A file is re-embedded only when one of those changes; deleted files and newly non-UTF-8 files have their points dropped. Point IDs are deterministic (uuid5), so re-indexing never duplicates.
- `SentenceTransformerEmbedder` imports torch lazily so the CLI starts fast. Don't import torch/sentence-transformers at module level.
- Tests never load a real model: they monkeypatch `ragforge.make_embedder` with a hashed bag-of-words `FakeEmbedder` and point `RAGFORGE_INDEX_DIR` at a tmp dir. Fixture docs are in `tests/fixtures/corpus/`. Follow the same pattern for new CLI tests.

## Local services & config
- Embedded mode (above) needs no services. The Docker Qdrant server at `http://localhost:6333` is for the production stack; the canonical container setup lives in `.claude/skills/qdrant-up/SKILL.md`. If it's needed and down, ask the user to run `/qdrant-up`.
- Config goes through pydantic-settings: `ragforge.config.Settings.load()` layers `configs/base.yaml` → `configs/$RAG_ENV.yaml` (default `dev`) → `.env` → `RAGFORGE_*` env vars. Secrets (`SecretStr` fields) come only from env; a secret, a URL with credentials or an unknown key in YAML is a `ConfigError`. Don't hardcode URLs or keys. Keep `Settings` the single config entry point, and list every new field in `configs/base.yaml` and `.env.example` (a test checks the latter).

## Workflow
- Propose a short plan before implementing each step or feature, and wait for approval before writing code.
- Commits follow Conventional Commits and must be signed off (`git commit -s`): CI's DCO job rejects PRs with any commit lacking `Signed-off-by`.
- No Claude attribution anywhere in git or GitHub. The author, committer and `Signed-off-by` are the human's git identity only. Don't add `Co-Authored-By: Claude …` or any other Claude/Anthropic trailer to commits, and don't add "Generated with Claude Code" (or similar) to PR descriptions, issues or comments. This overrides any default attribution instructions.
- Run the code-reviewer agent after a task is implemented, before committing.
- `/dev-workflow` drives the lifecycle (spec → plan → build → test → constraints → review → … → ship) with these rules and gates built in; see `.claude/skills/dev-workflow/SKILL.md`.
