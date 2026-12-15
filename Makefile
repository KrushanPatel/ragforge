# Every target wraps uv (see CLAUDE.md). Run `make help` for the list.
.DEFAULT_GOAL := help
.PHONY: help install lint format typecheck test check \
	up down api ingest eval worker build reindex promote-index load-test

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

# Planned targets from the README. Each fails clearly until its task lands.
up down: ; @$(call planned,Task 2a)
api: ; @$(call planned,Task 2b)
ingest: ; @$(call planned,Task 3a)
eval: ; @$(call planned,Task 5)
worker: ; @$(call planned,Task 9)
build: ; @$(call planned,Task 27)
reindex promote-index load-test: ; @$(call planned,Task 31)

define planned
echo "make $@: not implemented yet ($(1) in tasks/todo.md)" >&2; exit 2
endef
