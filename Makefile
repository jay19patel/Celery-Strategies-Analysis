.PHONY: help dev dev-backend dev-frontend docker docker-logs docker-down demo demo-clear install test lint fmt typecheck check clean

help:  ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}'

dev:  ## Backend (:8000) and dashboard (:3000) with hot reload
	$(MAKE) -j2 dev-backend dev-frontend

dev-backend:  ## Backend only, with hot reload
	cd backend && ../.venv/bin/python -m uvicorn app.main:app --reload

dev-frontend:  ## Dashboard only, with hot reload
	cd frontend && npm run dev

docker:  ## Build and start the backend in Docker (detached)
	docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build

docker-logs:  ## Follow the backend container's logs
	docker compose logs -f backend

docker-down:  ## Stop the backend container (the data volume stays)
	docker compose down

demo:  ## Add two sample trades, with their tracks, to Performance (the running Docker backend if there is one, else the local database)
	@if docker compose ps --status running --services 2>/dev/null | grep -qx backend; then docker compose exec backend python -m app.demo; \
	else cd backend && ../.venv/bin/python -m app.demo; fi

demo-clear:  ## Remove the sample trades again
	@if docker compose ps --status running --services 2>/dev/null | grep -qx backend; then docker compose exec backend python -m app.demo --clear; \
	else cd backend && ../.venv/bin/python -m app.demo --clear; fi

install:  ## Install backend and frontend dependencies
	uv venv -p 3.13 .venv
	uv pip install -p .venv/bin/python -e "backend[dev]"
	cd frontend && npm install

test:  ## Backend and dashboard tests
	cd backend && ../.venv/bin/pytest
	cd frontend && npx vitest run

lint:  ## Lint backend and frontend
	.venv/bin/ruff check backend
	cd frontend && npx eslint src

typecheck:  ## Typecheck the dashboard
	cd frontend && npx tsc --noEmit

fmt:  ## Auto-fix backend lint
	.venv/bin/ruff check --fix backend

check: lint typecheck test  ## Everything CI should run

clean:  ## Remove caches
	find . -type d -name __pycache__ -not -path "./.venv/*" -exec rm -rf {} + 2>/dev/null || true
	rm -rf backend/.pytest_cache backend/.ruff_cache frontend/.next
