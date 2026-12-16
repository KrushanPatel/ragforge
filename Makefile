# Every target wraps uv (see CLAUDE.md). Run `make help` for the list.
.DEFAULT_GOAL := help
.PHONY: help install lint format typecheck test check up down \
	api migrate ingest eval worker build reindex promote-index load-test

help: ## Show available targets
	@grep -hE '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-14s %s\n", $$1, $$2}'

install: ## Install the project, dev tools and the pre-commit hooks
	uv sync --locked
	uv run --locked pre-commit install

lint: ## Ruff lint + format check, then mypy
	uv run ruff check
	uv run ruff format --check
	uv run mypy

format: ## Auto-fix lint issues and format
	uv run ruff check --fix
	uv run ruff format

typecheck: ## mypy only
	uv run mypy

test: ## Run the test suite
	uv run pytest -q

check: lint test ## Everything CI's lint and test jobs run

up: ## Start Qdrant + Postgres (core profile) and wait until healthy
	docker compose --profile core up -d --wait

down: ## Stop the local services; data volumes are kept
	@# Compose checks the required secrets on every command, but `down` uses neither,
	@# so it works even without a .env (a value from the shell or .env still wins).
	RAGFORGE_QDRANT_API_KEY=$${RAGFORGE_QDRANT_API_KEY:-unused} \
	RAGFORGE_DATABASE_PASSWORD=$${RAGFORGE_DATABASE_PASSWORD:-unused} \
	docker compose --profile core down

SOURCE ?= samples/docs
migrate: ## Create or upgrade the Postgres tables (needs `make up`)
	uv run alembic upgrade head

ingest: ## Chunk, embed and upsert the Markdown under SOURCE (default samples/docs) into Qdrant; record it in Postgres
	uv run python -m apps.ingestion.cli $(SOURCE)

api: ## Serve the API on 127.0.0.1:8000 with reload (docs at /docs; /readyz needs `make up`)
	uv run uvicorn apps.api.main:app --reload --reload-dir src --reload-dir apps --host 127.0.0.1 --port 8000

# Planned targets from the README. Each fails clearly until its task lands.
eval: ; @$(call planned,Task 5)
worker: ; @$(call planned,Task 9)
build: ; @$(call planned,Task 27)
reindex promote-index load-test: ; @$(call planned,Task 31)

define planned
echo "make $@: not implemented yet ($(1) in tasks/todo.md)" >&2; exit 2
endef
