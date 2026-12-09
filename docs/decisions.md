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

### ADR-012: Database access foundation and test infrastructure
**Decision:**
- Engines are created from `DATABASE_URL` via `app/db/engine.py`; any `postgres://`/`postgresql[+driver]://` URL is normalized to `postgresql+asyncpg` (API) or `postgresql+psycopg` (worker, Alembic). Engines use `hide_parameters=True`, `pool_pre_ping`, and bounded pools (`DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_POOL_TIMEOUT`).
- PostgreSQL error text can echo rejected values even with `hide_parameters`, so logs withhold exception messages (types, frames, and `sqlstate` only) in staging/production; full messages only in dev/test.
- `/health/ready` checks PostgreSQL now; the Redis check is added with the Redis client.
- Engines set connect timeouts and server-side `statement_timeout` / `idle_in_transaction_session_timeout` (`DB_CONNECT_TIMEOUT`, `DB_STATEMENT_TIMEOUT_MS`, `DB_IDLE_IN_TRANSACTION_TIMEOUT_MS`). A libpq `sslmode` in the URL is translated to asyncpg's `ssl` argument.
- Request sessions autobegin; services `commit()` explicitly before returning; never `session.begin()` on the request session and never commit in dependency teardown (see `database.md`).
- Alembic reads only `MIGRATION_DATABASE_URL` (fallback `DATABASE_URL`), without the app's deployed-secret validation, so the DDL role can differ from the app's DML role. Online migrations take a transaction-scoped advisory lock with `lock_timeout` (`MIGRATION_LOCK_TIMEOUT`, default 5s). Offline (`--sql`) mode never receives credentials. All models are registered via `app/models/__init__.py`; a constraint naming convention is mandatory.
- Integration tests use real PostgreSQL: `TEST_DATABASE_URL` when set (CI), otherwise `testcontainers` (dev dependency) with `postgres:16-alpine`. `TEST_DATABASE_URL` must name a `test`/`*_test` database. Schema-changing tests run in a throwaway database. Tests clear all settings env vars. Non-Docker runs use `pytest -m "not integration"`.  
**Reason:** T003 implementation and review (2026-12-08); testing.md requires real PostgreSQL for transaction/concurrency coverage.

### ADR-013: Local Compose topology, edge proxy trust, and container hardening
**Decision:**
- Networks: `public` (Nginx's published port only), `proxy` (internal; Nginx → API), `backend` (internal; API/migrations → PostgreSQL/Redis). The API has no internet egress. Only Nginx publishes a port.
- Proxy trust: Nginx overwrites `X-Forwarded-For`/`X-Real-IP` with `$remote_addr` and strips `Forwarded`/`X-Forwarded-Host`. Uvicorn trusts forwarding headers only from Nginx's fixed proxy-network address (`FORWARDED_ALLOW_IPS`), never `*`. If a load balancer is added in front (T064), the trusted hop changes and must be re-evaluated.
- Unknown `Host` headers are dropped (444). Public URLs (e.g. capture URLs, T013) must be built from configuration, never from the request Host.
- Nginx: body limit and in-memory body buffer both equal `MAX_REQUEST_SIZE` (single source, envsubst template), so bodies are never written to disk. Error-log level is `error` globally and `crit` for `/webhooks/in/` because error lines embed the token-bearing request line. Access log is JSON with masked capture paths and no query strings. `underscores_in_headers on` so provider headers are captured transparently.
- Database roles: schema-owner role for migrations, DML-only app role; the app role cannot create tables or temp tables, cannot connect to other databases, gets no default EXECUTE on new functions, and cannot write `alembic_version` (revoked after each migration via `MIGRATION_APP_ROLE`).
- Containers: API, migrations, and Nginx run non-root with read-only root filesystems, `cap_drop: ALL`, and `no-new-privileges`; Redis gets its password via a tmpfs config file (never argv) with `maxmemory-policy noeviction` and no persistence.
- **Constraint for T024/T025/T031/T040:** workers that make outbound requests must not sit on `backend` and an unrestricted egress network simultaneously. Route delivery traffic through an egress proxy on its own network, and include Docker subnets and `127.0.0.11` in the private-range denylist.  
**Reason:** T004 implementation and security review (2026-12-08).

### ADR-014: CI baseline and supply-chain policy
**Decision:**
- GitHub Actions (`.github/workflows/ci.yml`): `lint` (Ruff format/lint, mypy strict), `test` (unit, then integration against PostgreSQL/Redis service containers; combined coverage gate 80%), `security` (pip-audit on the exported lock, zizmor workflow lint), then `smoke` (image build + `scripts/compose-smoke.sh`). `make check` / `make smoke` run the same steps locally.
- Default token `contents: read`; `persist-credentials: false`; only `pull_request`/`push` triggers (never `pull_request_target`/`workflow_run`); GitHub-hosted runners only. The uv cache is written only by trusted `push` runs.
- Actions are pinned by full commit SHA; uv, pip-audit, and zizmor by exact version; all container images (Dockerfile bases, Compose, CI services) by digest. `uv.lock` is enforced (`UV_LOCKED=1`).
- Dependabot covers actions, uv, Dockerfile, and Compose images with a 7-day cooldown (14 for majors); majors arrive as individual PRs. CI service images are updated manually alongside Compose.  
**Reason:** T005 implementation and security review (2026-12-08).

### ADR-015: Server-side sessions for the dashboard
**Decision (confirmed by product owner 2026-12-08):**
- Browser authentication uses server-side sessions: a 256-bit random session token in an `HttpOnly` cookie; PostgreSQL stores only its SHA-256 hash with idle and absolute expiry. No JWTs.
- Cookie: `__Host-wg_session` with `Secure; HttpOnly; SameSite=Lax; Path=/` in staging/production; `wg_session` without `Secure` in dev/test (local Compose is plain HTTP).
- Lifetimes: idle timeout and absolute lifetime are configurable (`SESSION_IDLE_TIMEOUT_SECONDS`, `SESSION_ABSOLUTE_TIMEOUT_SECONDS`). **Provisional defaults** 30 minutes idle / 7 days absolute; confirm before production.
- Login always issues a new session (and revokes any session presented with the request) to prevent fixation. Logout revokes the session server-side and clears the cookie.
- `POST /auth/refresh` is removed: sessions extend on activity up to the absolute lifetime.
- CSRF: `SameSite=Lax` plus an `Origin` check against `PUBLIC_BASE_URL` (fallback `Sec-Fetch-Site: same-origin`) on every state-changing cookie-authenticated request and on register/login/logout. Requests with neither header are rejected.
- Programmatic clients use API keys via `Authorization: Bearer` (T011); both credential types resolve to the same current-user dependency.
- Passwords: Argon2id (`argon2-cffi` defaults), hashed off the event loop; length 12–128. Login failures return one generic error and perform a dummy hash for unknown emails to reduce timing-based account enumeration. Registration of an existing email returns 409 (enumeration via registration is accepted for the MVP; mitigated by rate limits in T044).
- No email verification or password reset in the MVP (no email provider).

**Implementation constraints (T010 review, 2026-12-08):**
- Argon2id parameters are pinned to RFC 9106 low-memory (t=3, 64 MiB, p=4), not library defaults. Hashing runs on a dedicated pool of 4 threads (never the loop's default executor, which serves DNS lookups for DB/Redis connections); more than 32 in-flight hash jobs per process fail fast with `503 SERVICE_BUSY`. Peak hashing memory is ~256 MiB per API process. Rate limits (T044) are still required.
- Passwords are NFKC-normalized before length checks and hashing (register and login).
- `last_seen_at` is written at most every `min(60s, idle_timeout/4)`. The `CurrentUser` dependency may commit that update, so it must be resolved before handlers write.
- The request `Origin` must be a bare serialized origin (no userinfo/path/query; no surrounding whitespace). `PUBLIC_BASE_URL` may not contain userinfo.
- Every state-changing `/api/v1` operation must reject cross-site requests (test over all OpenAPI operations). For T011: CSRF applies whenever the cookie is the credential; a request presenting both a cookie and a Bearer key must be handled explicitly (reject, or authenticate by the key alone with no cookie fallback).
- Rehashing outdated hashes on login adds one hash to that successful login (accepted timing difference). The cookie `Max-Age` equals the absolute lifetime (survives browser restarts; the server enforces idle expiry).  
**Reason:** Same-origin dashboard, PostgreSQL already consulted per request, immediate revocation required; least security-critical code. See the options analysis in the 2026-12-08 session notes (`project-management/progress.md`).

## Decisions requiring confirmation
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
