# Architecture Decision Records

## Accepted decisions

### ADR-001: Modular monolith
**Decision:** Use a modular monolith with separately runnable API, worker, scheduler, and dispatcher processes.  
**Reason:** Initial product does not justify microservice operational overhead; processes can scale independently.

### ADR-002: PostgreSQL is source of truth
**Decision:** Persist event state, attempt history, schedules, leases, and outbox in PostgreSQL.  
**Reason:** Redis delivery/queue state alone is not durable enough for the product's reliability promise.

### ADR-003: At-least-once delivery
**Decision:** Promise at-least-once attempts, not exactly-once delivery.  
**Reason:** A remote destination may process a request before the worker crashes or loses its response. Receiver-side idempotency is required.

### ADR-004: Transactional outbox
**Decision:** Insert event and outbox record in one DB transaction; publish identifiers asynchronously.  
**Reason:** Avoid event persistence succeeding while Redis publication fails.

### ADR-005: PostgreSQL owns retry schedule
**Decision:** Persist `next_attempt_at`; Celery executes work but is not the sole retry scheduler.  
**Reason:** Recoverability and inspectability.

### ADR-006: Atomic claims and leases
**Decision:** Use one shared atomic claim mechanism with database leases for worker and sweeper.  
**Reason:** Avoid concurrent duplicate claims and recover abandoned work.

### ADR-007: Replay preserves history
**Decision:** Replay creates a new delivery generation/execution.  
**Reason:** Original attempt history must remain immutable/auditable.

### ADR-008: SSRF defense at connection boundary
**Decision:** Validate destination at actual outbound connection and enforce egress controls.  
**Reason:** Creation-time URL validation cannot prevent DNS rebinding or redirect bypass.

### ADR-009: uv and Python 3.12
**Decision:** Manage backend dependencies with uv (`pyproject.toml` + committed `uv.lock`); target CPython 3.12.  
**Reason:** Single tool for environment, locking, and execution; 3.12 has broad support across asyncpg, Celery, and argon2-cffi. Confirmed 2026-12-08.

### ADR-010: Async API, sync worker
**Decision:** FastAPI and API-side repositories use async SQLAlchemy (asyncpg). Celery worker, dispatcher, and sweeper use sync SQLAlchemy (psycopg) and sync HTTPX. ORM models are shared; repositories are written per execution mode (claim/attempt repositories are worker-side sync code).  
**Reason:** Each runtime uses its native concurrency model; avoids running event loops inside Celery tasks. Confirmed 2026-12-08.

### ADR-011: Error handling, logging, and health conventions
**Decision:**
- Unexpected exceptions are converted to the 500 envelope by `UnhandledErrorMiddleware`, registered as the innermost user middleware; Starlette's catch-all `Exception` handler is not used (it re-raises to the server, duplicating unredacted tracebacks). Middleware added later (e.g. correlation IDs, T061) must be added *after* `register_exception_handlers` so it wraps the error path.
- API error codes come from an explicit status→code map (`ERROR_CODES`), not Python `HTTPStatus` names.
- Logs never contain concrete request paths for unhandled errors (route templates only); uvicorn's access log is disabled until a redacting access log exists (T061), because paths will carry capture tokens.
- Logging is configured by the process entry point (`app/asgi.py`), not by `create_app`.
- `APP_ENV` is required; staging/production fail fast on missing/blank secrets, and settings errors hide input values.
- `/health` lives outside `/api/v1` and uses the standard success envelope. OpenAPI docs are disabled only in production (available in staging for testing).  
**Reason:** Findings from the T002 code review (2026-12-08).

## Decisions requiring confirmation
- Session/JWT/cookie model and CSRF strategy.
- Multi-tenant identity model: individual users only for MVP or organization/workspace abstraction from day one.
- Provider signature adapters included in MVP and first supported providers.
- Exact dedupe behavior when provider event ID is absent.
- Endpoint pause/delete semantics for queued and in-flight events.
- Replay data model and cancellation semantics.
- Redirect policy (recommended: disabled).
- HTTP destinations policy (HTTPS-only vs opt-in HTTP).
- Payload encryption and retention defaults.
- API key authentication scopes and rotation policy.
- Numeric SLOs, quotas, rate limits, and pricing.
- Deployment target, secrets manager, TLS/certificate automation, and backup RPO/RTO.
