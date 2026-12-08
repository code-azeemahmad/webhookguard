# Changelog

All notable project changes should be recorded here. Use date and concise Added/Changed/Fixed/Security/Operations sections.

## 2026-12-08 — Database foundation (T003)
### Added
- Async (asyncpg) and sync (psycopg) SQLAlchemy engines, request-scoped session dependency, declarative base with constraint naming convention, model registry.
- `GET /health/ready` (PostgreSQL check; 503 `NOT_READY` envelope).
- Alembic with empty baseline revision, advisory-lock-serialized online migrations, credential-free offline mode.
- Real-PostgreSQL integration tests via testcontainers (or `TEST_DATABASE_URL`).

### Security
- `hide_parameters` on all engines; log exception messages withheld outside dev/test because PostgreSQL error text can echo rejected values.
- Connect, statement, and idle-in-transaction timeouts; migrations use a separate `MIGRATION_DATABASE_URL` without app secrets.
- ADR-012.

## 2026-12-08 — Milestone 0 and backend skeleton
### Added
- `docs/reconnaissance.md`: repository baseline, gap matrix, spec inconsistencies, blockers.
- ADR-009 (uv + Python 3.12) and ADR-010 (async API, sync worker).
- Backend project (`backend/`): FastAPI app factory, environment settings with fail-fast secret validation, JSON logging with header redaction, standard success/error envelopes, `GET /health`.
- Root `.gitignore`.

### Security
- Error responses never include stack traces or echoed request input; API docs disabled in production.
- Settings validation errors never print secret values; `APP_ENV` is required.
- Log redaction covers header mappings, raw ASGI headers, and secret-like field names; uvicorn access log disabled pending redacting access log.
- ADR-011: error-handling, logging, and health conventions.

## 2026-12-08 — Documentation baseline
### Added
- Product, requirements, architecture, stack, database, API, security, design, roadmap, implementation, testing, deployment, decisions, assumptions, glossary, and folder structure documentation.
- Root Claude Code instructions and project-management baseline.
- Project skills and focused subagent guidance.

### Notes
- This is a documentation baseline derived from the supplied implementation plan, not an application release.
