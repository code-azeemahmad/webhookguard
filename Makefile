# Local equivalents of the CI jobs (.github/workflows/ci.yml).
.PHONY: help sync lint format typecheck test test-unit frontend monitoring load old-app smoke journey check

BACKEND := backend
UV := cd $(BACKEND) && uv run --locked

help: ## List targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-10s %s\n", $$1, $$2}'

sync: ## Install locked backend dependencies
	cd $(BACKEND) && uv sync --locked

lint: ## Ruff format check + lint
	$(UV) ruff format --check .
	$(UV) ruff check .

format: ## Apply Ruff formatting and safe fixes
	$(UV) ruff format .
	$(UV) ruff check --fix .

typecheck: ## Mypy (strict)
	$(UV) mypy

test-unit: ## Tests that need no Docker
	$(UV) pytest -m "not integration" -q

test: ## All tests with coverage (Docker or TEST_DATABASE_URL/TEST_REDIS_URL)
	$(UV) pytest -q --cov --cov-report=term-missing

frontend: ## Dashboard: lint, types, tests, build
	cd frontend && npm ci --ignore-scripts && npm run lint && npm run typecheck && npm test && npm run build

monitoring: ## Check the Prometheus configuration and test the alerts
	scripts/check-monitoring.sh

old-app: ## Run the previous version's tests on the new schema, if the migrations changed
	scripts/check-old-app.sh origin/main

smoke: ## Build image, start isolated Compose stack, run security checks
	scripts/compose-smoke.sh

journey: ## Go through the dashboard in Chrome against an isolated Compose stack
	cd frontend && npm ci --ignore-scripts
	scripts/journey.sh

load: ## Load test an isolated Compose stack (docs/load-baseline.md)
	tests/load/run.sh

check: lint typecheck test frontend ## Everything CI runs before the smoke job
