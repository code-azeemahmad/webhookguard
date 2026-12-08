# Master Task Backlog

Statuses: `not_started`, `in_progress`, `blocked`, `done`. All tasks begin `not_started`; update only after inspecting and verifying actual implementation.

## Foundation
- [x] T001 Inspect repository baseline and reconcile target structure. `done` — see `docs/reconnaissance.md`.
- [x] T002 Initialize backend project, settings, logging, liveness `/health`. `done` (`/health/ready` moved to T003)
- [x] T003 Configure PostgreSQL, SQLAlchemy (async API + sync worker engines, ADR-010), Alembic, migrations, `/health/ready`. `done` (ADR-012)
- [ ] T004 Add Docker Compose, Nginx development routing, `.env.example`. Add Redis readiness check; restrict `/health/ready` to internal callers at Nginx; run migrations as a one-shot job with a separate DB role.
- [ ] T005 Configure Ruff, Mypy, Pytest, CI baseline.
- [ ] T006 Allow `uv run pytest|ruff|mypy` and `uv sync` in `.claude/settings.json`; fix README "Fastapi" casing.

## Identity and endpoints
- [ ] T010 Implement users, password hashing, authentication/session lifecycle. Add a session-scoped "schema at head" test fixture; verify `compare_server_default` has no false positives with real server defaults.
- [ ] T011 Implement API key generation, hashing, listing, revocation.
- [ ] T012 Add tenant-scoped repository/service patterns and isolation tests.
- [ ] T013 Implement endpoint model, capture token generation/hash lookup.
- [ ] T014 Implement endpoint CRUD, pause/resume, audit records.

## Ingestion and asynchronous processing
- [ ] T020 Implement bounded raw request capture and metadata preservation.
- [ ] T021 Implement provider signature adapter interface and initial provider(s).
- [ ] T022 Implement configurable dedupe key and uniqueness enforcement.
- [ ] T023 Persist event and outbox in one transaction; acknowledge after commit.
- [ ] T024 Configure Celery/Redis and ID-only task payloads.
- [ ] T025 Implement idempotent outbox dispatcher and recovery.

## Delivery and reliability
- [ ] T030 Define event state machine, generation model (add `webhook_events.current_generation`, see reconnaissance #1), atomic claims.
- [ ] T031 Implement SSRF-safe outbound HTTP transport.
- [ ] T032 Implement delivery attempt persistence and response bounds.
- [ ] T033 Implement retry classification, exponential backoff, jitter, Retry-After.
- [ ] T034 Implement dead-letter state and replay generation.
- [ ] T035 Implement processing leases, renewal, and sweeper recovery.
- [ ] T036 Add failure-injection and concurrency integration tests.

## Security
- [ ] T040 Implement destination SSRF/DNS rebinding/redirect defenses.
- [ ] T041 Implement inbound signature verification and timestamp tolerance.
- [ ] T042 Implement outbound signing and secret encryption/rotation.
- [ ] T043 Implement sensitive-data redaction.
- [ ] T044 Implement distributed rate limits and quotas.
- [ ] T045 Complete tenant isolation and security test matrix.

## Frontend
- [ ] T050 Build auth pages and authenticated dashboard shell.
- [ ] T051 Build overview metrics and recent activity.
- [ ] T052 Build endpoint list/create/edit/detail/pause/resume.
- [ ] T053 Build event list, filters, and cursor pagination.
- [ ] T054 Build event details and attempt timeline.
- [ ] T055 Build replay/cancel UX and API key management.
- [ ] T056 Build analytics pages.

## Operations and release
- [ ] T060 Add Prometheus metrics, Grafana dashboards, alerts.
- [ ] T061 Add correlation-ID middleware (added after `register_exception_handlers`, ADR-011) and a redacting JSON access log (route templates, no query strings); consider omitting exception messages from logs in staging/production.
- [ ] T062 Add k6 load tests and establish baseline.
- [ ] T063 Add CI Docker build and staging smoke tests.
- [ ] T064 Configure production deployment, TLS, private networks.
- [ ] T065 Configure encrypted backups, restore drill, retention.
- [ ] T066 Verify end-to-end Definition of Done.

## Task execution rule
Before marking a task done, record implementation references, tests run, and any follow-up work in `progress.md`. Split tasks that exceed a focused reviewable change.
