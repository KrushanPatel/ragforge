# Spec: Ragforge — V1

Status: approved (2026-12-15)

This is a summary of [docs/PRD.md](docs/PRD.md) and [tasks/plan.md](tasks/plan.md), written for working on the code. Where they disagree, the PRD wins on requirements and design, and the plan wins on order and architecture decisions. Per-task acceptance criteria are in [tasks/todo.md](tasks/todo.md).

**What V1 covers:** Phases 0 and 1 of the plan, through Checkpoint 1:
- the embedded first-run mode;
- a thin but real production path from ingestion to `/v1/query` to evaluation.

Phases 2 to 8 are listed under [Out of Scope](#out-of-scope-deferred).

## Objective

Ragforge answers questions over a team's own documents, with citations to the source passages.

**Users**
- **Developers trying it out:** they point `ragforge` at a folder and get cited passages within 5 minutes. No Docker and no API key needed.
- **Teams running it as a service:** they ingest documents, query them over an HTTP API, and measure quality with an eval harness.

The PRD's *Product Context* still has open items: who the end users are, which team owns the system, and what the first corpus is. See Open Questions.

**User stories**
1. As a developer, I run `ragforge ask ./docs "question"` and get the top passages with `path:line` citations. If an LLM is configured, I also get a cited answer.
2. As a developer, I re-run `ragforge index` after editing files. Only the changed files are re-embedded, and deleted files drop out of results.
3. As an operator, I set every option in layered config (YAML files, then `.env`, then env vars), and secrets never sit in files.
4. As an operator, I run `make up`, `make ingest`, and `POST /v1/query` to get a cited answer whose citations are present in the retrieved context.
5. As a maintainer, I run `make eval` and get Recall@10, MRR, and nDCG on a golden set, and can diff two runs.

## Tech Stack

- **Language and packaging:** Python ≥ 3.12, tested on 3.12 and 3.13 in CI. **uv** for every command. Build backend is `uv_build`.
- **CLI:** Typer and Rich.
- **Config:** pydantic-settings, with layered YAML through `Settings.load()`.
- **Embeddings:** sentence-transformers. torch is the CPU-only build from the PyTorch index. The default model is `BAAI/bge-small-en-v1.5`.
- **Vector store:** Qdrant. Embedded mode uses local on-disk mode in `.ragforge/`. The production stack uses the Qdrant server, with collection aliases for blue/green re-indexing.
- **LLM:** any OpenAI-compatible chat endpoint, called through httpx. The dev default is Ollama.
- **V1 production slice (planned):**
  - FastAPI and uvicorn for the API.
  - Postgres for document and chunk metadata, with SQLAlchemy and Alembic.
  - docker-compose for local services.
- **Added in later phases:** OpenSearch (BM25), Redis (queue and cache), and OpenTelemetry/Prometheus. Each task adds only the dependencies it needs, via `uv add`.

## Commands

These work today:

```bash
uv sync                                              # install (the dev group is included)
uv run ragforge index <path>                         # build or refresh the embedded index
uv run ragforge ask <path> "<question>"              # top passages (+ a cited answer if an LLM is set)
uv run pytest -q                                     # all tests
uv run pytest tests/unit/test_embedded.py::<name> -q # one test
uv run ruff check --fix && uv run ruff format        # lint + format, auto-fixing
uv run ruff check && uv run ruff format --check      # lint + format check, as CI runs it
uv build                                             # build the sdist and wheel
```

Planned for V1. These targets don't exist yet; each one comes with the task named:

```bash
make install lint test   # Task 1b. `make lint` runs ruff + mypy
make up / make down      # Task 2a. Core services; `down` keeps the volumes
make api                 # Task 2b. Serves the API, OpenAPI docs at /docs
make ingest              # Tasks 3a–3b. Synchronous Markdown ingest
make eval                # Task 5. Writes evals/reports/<timestamp>.{json,md}
```

## Project Structure

```
src/ragforge/__init__.py      → Typer app; `main` is the console-script entry point
src/ragforge/config.py        → Settings, the only config entry point
src/ragforge/chunking/        → chunkers (today: fixed.split_lines with 1-based line ranges)
src/ragforge/embeddings/      → Embedder Protocol + sentence-transformers adapter
src/ragforge/retrieval/       → Retriever Protocol + LocalQdrantIndex (embedded mode)
src/ragforge/generation/      → LLM client (OpenAI-compatible)
configs/                      → base.yaml, then <RAG_ENV>.yaml (dev | staging | prod)
tests/unit/                   → pytest unit tests; fakes only, no real models or services
tests/fixtures/corpus/        → fixture documents for CLI tests
docs/PRD.md                   → requirements and design
docs/ideas/                   → idea docs (e.g. five-minute-first-run.md)
tasks/plan.md, tasks/todo.md  → phased plan and per-task acceptance criteria
.github/workflows/ci.yml      → jobs: lint, test (3.12, 3.13), build, audit, dco
```

Planned layout, added by the task that first needs it. Empty folders are not created ahead of time.

- `apps/api` and `apps/ingestion`: the service entry points.
- `src/ragforge/{connectors,parsing,…}`: per the README layout.
- `migrations/`: Alembic.
- `evals/`: the eval harness (`datasets/`, `reports/`, `run_eval.py`).
- `prompts/`: versioned YAML prompts, from Phase 4.

## Code Style

Ruff enforces the style: line length 100, rules `E F I B UP SIM`. The conventions:

- Shared seams are `typing.Protocol`s that both embedded mode and the production stack implement.
- Dataclasses are frozen where possible.
- Every public function has type hints.
- Docstrings explain *why* and edge cases, not what the code obviously does.

```python
class Embedder(Protocol):
    """Turns text into vectors. Shared by embedded mode and the production pipeline."""

    @property
    def model_name(self) -> str: ...

    @property
    def dim(self) -> int: ...

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...
```

Other rules:
- **No heavy imports at module level.** torch and sentence-transformers are imported lazily, so the CLI starts fast.
- **No hardcoded URLs, keys or model names** in code paths. Add a `Settings` field, then list it in `configs/base.yaml` and `.env.example`; a test checks `.env.example`.
- **Keep embedded-mode code small.** Code only embedded mode uses stays at most 300 lines, and everything else sits behind the shared Protocols.

## Testing Strategy

| Level | What | Where and how | When |
|---|---|---|---|
| Unit | chunking, config layering, index sync, CLI, LLM client | `tests/unit/`, pytest. `FakeEmbedder` is monkeypatched over `ragforge.make_embedder`, and `RAGFORGE_INDEX_DIR` points at a tmp dir | Now |
| Contract | `/v1/query` response matches the README schema; LLM provider adapter | pytest, with `httpx.MockTransport` or recorded responses | V1 (Tasks 4a–4b) |
| Integration | ingest → query against compose services | pytest + testcontainers, opt-in and kept out of the default run | V1 (Tasks 3b–4b) |
| Evaluation | Recall@10, MRR, nDCG on the golden set; metric functions unit-tested against hand-computed cases | `make eval`, `evals/run_eval.py` | V1 (Task 5) |
| Security, load, chaos | ACL leakage per role, injection suites, k6, fault injection | per PRD *Testing Strategy* | Deferred |

The rules:
- Unit tests never load a real model and never need a network or Docker.
- Every bug fix comes with a test that fails without the fix.
- `/verify` (lint, format check, tests) must pass before every commit.
- No coverage percentage is enforced. Every acceptance criterion in `tasks/todo.md` must have a test or a recorded manual check.

## Boundaries

**Always:**
- Use uv: `uv run`, `uv add`, `uv add --dev`.
- Run `/verify` before finishing a task.
- Propose a short plan and wait for approval before writing code for a step.
- Run the code-reviewer agent before committing.
- Follow Conventional Commits, signed off with `git commit -s` (CI runs a DCO check).
- Work on a feature branch named `<type>/<desc>` and merge through a PR.
- Route config through `Settings`.
- Keep deterministic point and chunk IDs, so re-indexing never duplicates.

**Ask first:**
- Adding a dependency.
- Changing CI workflows, branch protection, or merge policy.
- Adding a Docker service.
- Changing the Postgres schema.
- Changing the default embedding model. This forces a full re-index.
- Changing the vector payload fields or `VERSION_FIELDS`.
- Deviating from the plan's Architecture Decisions.
- Merging with `--admin`.

**Never:**
- Use `pip install`, hand-edit `uv.lock`, or add CUDA torch wheels.
- Put secrets or URLs with credentials in YAML or in the repo.
- Import torch at module level.
- Load real models or call real services in unit tests.
- Skip or delete a failing test without approval.
- Delete feature branches after merge. They record development progress.

## Success Criteria

V1 is done when every item below holds. Each comes from a checkpoint in `tasks/todo.md`.

1. **Cold start.** On a clean machine, `git clone && uv sync && uv run ragforge ask ./docs "…"` finishes in under 5 minutes. Record the measured time in `tasks/todo.md`.
2. **Useful retrieval.** For 5 realistic questions over this repo's docs, the top 3 passages answer each one.
3. **Small embedded mode.** Code only embedded mode uses is at most 300 non-blank, non-comment lines (the CLI module plus `retrieval/qdrant_local.py`). This is met: 275 on 2026-12-15, with the command recorded in `tasks/todo.md` Task 0c.
4. **Layered config.** Precedence is base → env YAML → `.env` → env vars. A secret or unknown key in YAML raises `ConfigError`. This was done in Task 1a.
5. **Tooling.** `make lint test` passes, including ruff and mypy, and the CI `lint` job runs mypy.
6. **Services.** `make up` → `make api` → `curl /readyz` returns 200. When a dependency is down, `/readyz` returns 503 and names it.
7. **Idempotent ingest.** Ingesting `samples/docs` stores matching chunk counts in Qdrant and Postgres. Re-running creates no duplicates, and every point records the embedding model name and version.
8. **Query API.** The `/v1/query` response matches the README schema, every citation is present in the retrieved context, and an LLM failure returns a structured 502 or 503, not a stack trace.
9. **Eval harness.** `make eval` writes a report with Recall@10, MRR and nDCG. A baseline report is saved, and `--compare A B` diffs two reports.
10. **Checks pass.** CI passes on every PR (lint, tests on 3.12 and 3.13, build, audit, DCO).

## Out of Scope (Deferred)

These are planned, but not part of V1. Each line names the phase of `tasks/plan.md` that delivers it.

- **Layout-aware parsers** (PDF, DOCX, HTML), structure-aware token chunking, and update/delete propagation by version. *Phase 2.* They aren't needed for a thin end-to-end slice.
- **Async queue ingestion** and the `/v1/documents` API, plus cleaning, dedup, and PII redaction. *Phase 2.*
- **Better retrieval:** BM25/OpenSearch with RRF hybrid, cross-encoder rerank, query rewriting, and the context builder. *Phase 3.* Each needs the V1 eval baseline first, to measure its gain.
- **Generation hardening:** versioned prompts, SSE streaming, citation validation beyond the V1 check, and gateway resilience. *Phase 4.*
- **Security:** OIDC auth, rate limits, ACLs and tenant isolation, guardrails, and the permission-keyed cache. *Phase 5.* The cache must come after the ACLs.
- **Observability and quality:** tracing, metrics, dashboards, adversarial evals, LLM-as-judge, CI eval gates, and feedback. *Phase 6.*
- **Deployment:** images, CI deploy, Helm, Terraform, and load tests. *Phase 7.* This is blocked on the choice of cloud.
- **Connectors and admin:** S3, Confluence, SharePoint, Google Drive, and DB connectors, plus the admin UI. *Phase 8.*

## Open Questions

From `tasks/plan.md` and the PRD's *Product Context*:

1. **Golden dataset (blocks Task 5):** which documents and domain, and who reviews the Q&A triples? Without an answer, Task 5 uses a provisional set over `samples/docs`.
2. **Product Context:** who the end users are, which team owns the system, the success metrics, and the non-goals for the first release.
3. ~~**Embedded-mode size.**~~ Resolved 2026-12-15: the target was raised from 150 to 300 lines.
4. **Cloud** (AWS, GCP or Azure), **production queue** (Kafka or a managed one), **production LLM** (hosted or self-hosted), and **admin UI stack**. None of these blocks V1.
5. **Source of truth:** should this file stay a summary of the PRD, or replace the PRD's role? Keeping both means updating both whenever requirements change.
