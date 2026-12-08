# Implementation Plan

## Working method
Implement one vertical slice at a time. Each task must include schema/API/service/UI impact, tests, and documentation updates.

## Milestone 0 — Repository reconnaissance
- Inspect existing repository, package manifests, conventions, CI, tests, and deployment.
- Preserve existing code and identify actual baseline before creating or moving files.
- Reconcile the proposed structure with existing repository; do not overwrite blindly.

## Milestone 1 — Backend foundation
1. Create FastAPI app/config/database/session lifecycle.
2. Add SQLAlchemy base and Alembic.
3. Add PostgreSQL/Redis Compose services and health checks.
4. Add `/health` and `/health/ready`.
5. Configure Ruff, Mypy, Pytest and CI baseline.

## Milestone 2 — Identity and tenant boundary
1. User model and migration.
2. Password hashing and auth/session flow.
3. Current-user dependency.
4. API key create/list/revoke with one-time secret display.
5. Tenant-scoped repository/service patterns and negative tests.

## Milestone 3 — Endpoint lifecycle
1. Endpoint model and migration.
2. Capture token generation/hash lookup.
3. Endpoint CRUD and pause/resume.
4. Validate URL syntax at configuration time (not a substitute for connection-time SSRF controls).
5. Audit endpoint changes.

## Milestone 4 — Durable ingestion
1. Raw body and metadata capture.
2. Nginx/application request limits.
3. Provider signature adapter interface.
4. Dedupe strategy and unique constraint.
5. Transaction writes event + outbox.
6. Acknowledge only after commit.
7. Integration tests for duplicates and Redis outage.

## Milestone 5 — Outbox and worker execution
1. Celery config and JSON serialization.
2. Outbox claim/publish protocol.
3. Queue identifiers only.
4. Idempotent worker task.
5. Test duplicate publication and broker outage recovery.

## Milestone 6 — Delivery engine
1. Define delivery generation and atomic claim state machine.
2. Build hardened outbound networking boundary.
3. Create attempt record and bounded response capture.
4. Classify outcomes and persist state transitions.
5. Verify duplicate task/worker concurrency behavior.

## Milestone 7 — Retry and recovery
1. Retry classification and full-jitter backoff.
2. Respect bounded valid Retry-After.
3. Persist next_attempt_at in PostgreSQL.
4. Lease creation/renewal/expiry.
5. Sweeper finds due work and expired leases through same claim path.
6. Failure injection tests.

## Milestone 8 — Security hardening
1. SSRF/DNS rebinding/IPv6/redirect defense at connection boundary.
2. Inbound provider signature adapters.
3. Outbound signing.
4. Secret encryption and rotation.
5. Redaction.
6. Distributed rate limits and quotas.
7. Audit events and tenant isolation suite.

## Milestone 9 — Frontend
1. Establish typed API client and auth handling.
2. Build dashboard shell and navigation.
3. Endpoint CRUD and copy capture URL.
4. Event list/filter/cursor pagination.
5. Event detail and attempt timeline.
6. Replay flow with confirmation.
7. Analytics charts and API key management.

## Milestone 10 — Operability and release
1. Prometheus instrumentation and Grafana dashboards.
2. Structured logs and alerts.
3. k6 baseline and load scenarios.
4. CI image build and staging deploy.
5. Nginx/TLS and production Compose.
6. Backup/restore and retention runbooks.
7. Release smoke tests and operational handover.
