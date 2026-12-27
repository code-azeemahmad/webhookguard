# WebhookGuard

WebhookGuard is a multi-tenant webhook reliability SaaS that durably captures inbound webhook requests, forwards them asynchronously, records every delivery attempt, retries failures, and provides recovery and observability.

## Documentation-first development

1. Read `CLAUDE.md`.
2. Read `docs/PRD.md`, `docs/architecture.md`, `docs/requirements.md`, and `docs/decisions.md`.
3. Implement one task at a time from `project-management/tasks.md`.
4. Follow the phase gates in `docs/roadmap.md`.
5. Verify with `docs/testing.md`; update progress and decisions as implementation changes.

## Planned stack

- Backend: Python, FastAPI, SQLAlchemy 2.x, Alembic, Pydantic v2
- Data and jobs: PostgreSQL, Redis, Celery, Celery Beat
- Frontend: Next.js, React, TypeScript, Tailwind CSS, shadcn/ui, TanStack Query, React Hook Form, Zod, Recharts
- Operations: Docker, Docker Compose, Nginx, GitHub Actions, Prometheus, Grafana, k6

## Local development

```bash
# Backend tests (integration tests need Docker or TEST_DATABASE_URL / TEST_REDIS_URL)
cd backend && uv sync && uv run pytest
uv run pytest -m "not integration"     # no Docker required

# Full stack: PostgreSQL, Redis, migrations, API, Nginx on http://localhost:8080
cp .env.example .env                   # then replace every change-me value
docker compose up --build --wait
curl http://localhost:8080/health       # dashboard: http://localhost:8080

# The same with metrics and alerts: Grafana on http://127.0.0.1:3001 (user admin,
# WG_GRAFANA_ADMIN_PASSWORD from .env)
docker compose --profile monitoring up --build --wait

# Dashboard with live reload on http://localhost:3000. Needs Node 24 and the stack above, started
# with PUBLIC_BASE_URL=http://localhost:3000 in .env: the API refuses other origins.
cd frontend && npm ci --ignore-scripts && npm run dev

# End-to-end smoke test (isolated project, random secrets, torn down afterwards)
scripts/compose-smoke.sh
```

## Repository status

The backend captures webhooks durably and queues them, with accounts, API keys and endpoint management. It delivers them with retries, and finished events can be replayed. Events and their delivery attempts can be listed through the API. The dashboard shows and manages endpoints, events, replays and API keys; it opens with an overview. An analytics page shows webhooks, failures and delivery times over time. See `project-management/progress.md` for the current state.

See `docs/assumptions-and-open-questions.md` for unresolved choices.
