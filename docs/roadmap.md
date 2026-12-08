# Product Roadmap

Sequence is dependency-driven. Estimated durations from the source plan are rough individual-developer estimates, not commitments.

| Phase | Scope | Exit gate |
|---|---|---|
| 1. Foundation | Repository, FastAPI, config, PostgreSQL, SQLAlchemy, Alembic, Docker, Ruff, Pytest, health checks | Compose starts; migrations and tests pass |
| 2. Auth | Registration/login, password hashing, sessions/tokens, API keys | Protected routes and key revocation verified |
| 3. Endpoints | CRUD, capture token, pause/resume, destination/retry config | Ownership and token secrecy tests pass |
| 4. Ingestion | Raw bytes, limits, signature interface, dedupe, durable transaction | Event + outbox commit before 2xx |
| 5. Async plumbing | Redis, Celery, queues, dispatcher, ID-only messages | Committed outbox reaches worker; duplicate publish safe |
| 6. Delivery | Atomic claim, SSRF-safe client, request forwarding, attempt history | Success/failure persisted correctly |
| 7. Retries | Classification, backoff+jitter, Retry-After, dead letter | Retry schedule and exhaustion tests pass |
| 8. Recovery | Leases, sweeper, expired claim recovery | Crash/failure injection recovers work |
| 9. Security | SSRF, signatures, encryption, redaction, rate limits, audit, tenant tests | Security test matrix passes |
| 10. Frontend | Auth, overview, endpoint/event pages, details, attempts, replay, analytics, API keys | Core user journey works end-to-end |
| 11. Quality/observability | Integration/E2E/load tests, metrics, Grafana, alerts | Operational signals and baseline documented |
| 12. Deployment | CI/CD, Nginx, production Compose, backups, restore, retention | Staging smoke tests and restore drill pass |

## Delivery stages
- Stage 1 — Functional MVP: phases 1–7 plus basic dashboard/replay.
- Stage 2 — Reliability/security: phase 8–9 and tenant/SSRF/failure tests.
- Stage 3 — Operations: phase 11–12, then team workspaces and advanced analytics if approved.

Do not start frontend integration against unstable API contracts. Do not add Kubernetes, microservices, or AI integrations without evidence and an approved decision.
