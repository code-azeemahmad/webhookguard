# WebhookGuard

WebhookGuard is a multi-tenant webhook reliability SaaS that durably captures inbound webhook requests, forwards them asynchronously, records every delivery attempt, retries failures, and provides recovery and observability.

## Documentation-first development

1. Read `CLAUDE.md`.
2. Read `docs/PRD.md`, `docs/architecture.md`, `docs/requirements.md`, and `docs/decisions.md`.
3. Implement one task at a time from `project-management/tasks.md`.
4. Follow the phase gates in `docs/roadmap.md`.
5. Verify with `docs/testing.md`; update progress and decisions as implementation changes.

## Planned stack

- Backend: Python, Fastapi, SQLAlchemy 2.x, Alembic, Pydantic v2
- Data and jobs: PostgreSQL, Redis, Celery, Celery Beat
- Frontend: Next.js, React, TypeScript, Tailwind CSS, shadcn/ui, TanStack Query, React Hook Form, Zod, Recharts
- Operations: Docker, Docker Compose, Nginx, GitHub Actions, Prometheus, Grafana, k6

## Repository status

This documentation package was generated from the supplied implementation plan. No source-code repository was supplied for inspection, so this is a project specification and bootstrap structure, not a claim that application code exists.

See `docs/assumptions-and-open-questions.md` for unresolved choices.
