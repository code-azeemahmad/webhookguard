# Deployment and Operations

## Initial services
- `nginx`: internet-facing reverse proxy/TLS.
- `frontend`: Next.js app.
- `api`: FastAPI.
- `worker`: Celery delivery workers.
- `scheduler`: periodic sweeper/beat duties.
- `outbox_dispatcher`: pending outbox publisher (may initially share scheduler process).
- `postgres`: private persistent database.
- `redis`: private broker/rate-limit store.
- `prometheus`, `grafana`: operational monitoring.

## Local development stack (implemented, T004)
`docker compose up --build --wait` after `cp .env.example .env` and replacing every `change-me` value (staging/production settings reject them). Services: `postgres`, `redis`, `migrate` (one-shot `alembic upgrade head` as the schema-owner role), `api`, `nginx` on `NGINX_HTTP_PORT` (default 8080). `scripts/compose-smoke.sh` runs an isolated stack and verifies the security properties in ADR-013.

- Passwords are interpolated into connection URLs and must be URL-safe (`secrets.token_urlsafe`).
- Database roles are created by `infrastructure/postgres/init/01-roles.sh` only when the data volume is first initialized. Changing role passwords in `.env` later requires `ALTER ROLE` or recreating the volume (`docker compose down -v`, which deletes data).
- Secrets are passed as environment variables in this local stack; production must use file-based secrets (T064).

## Network boundaries
Only Nginx should be exposed publicly. PostgreSQL and Redis must remain on private Docker networks. Worker egress should be restricted and pass through the SSRF-safe outbound networking layer.

## Configuration
Provide `.env.example` with names, never real secrets:
`APP_ENV`, `DATABASE_URL`, `REDIS_URL`, `SECRET_KEY`, `ENCRYPTION_KEY`, token expiry settings, Celery broker/result settings, `MAX_REQUEST_SIZE`, `MAX_REQUEST_HEADER_COUNT`, `MAX_REQUEST_HEADER_BYTES`, `DEFAULT_RETRY_LIMIT`, `DEFAULT_DELIVERY_TIMEOUT`, `LOG_LEVEL`, `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_POOL_TIMEOUT`, `DB_CONNECT_TIMEOUT`, `DB_STATEMENT_TIMEOUT_MS`, `DB_IDLE_IN_TRANSACTION_TIMEOUT_MS`.

Migrations (`alembic upgrade head`) need only `MIGRATION_DATABASE_URL` (falls back to `DATABASE_URL`) and optional `MIGRATION_LOCK_TIMEOUT`. Recommended: a schema-owner role for migrations and a DML-only role for the application. Concurrent migration runs serialize on an advisory lock.

`PUBLIC_BASE_URL` (browser-facing origin; `https://` in staging/production) and `SESSION_IDLE_TIMEOUT_SECONDS` / `SESSION_ABSOLUTE_TIMEOUT_SECONDS` configure dashboard sessions (ADR-015). Do not put HTTP Basic or SSO auth in front of the API unless the edge strips `Authorization` (ADR-016).

Use a managed secret store or secure environment injection in production. Rotate credentials and encryption keys deliberately.

## CI/CD
GitHub Actions: install dependencies → Ruff → Mypy → unit tests → integration tests → Docker build → staging deploy → smoke tests → production deploy with approval. Use backward-compatible migrations for overlapping app versions.

Implemented (T005, ADR-014): lint/types, unit + integration tests with an 80% coverage gate, dependency audit and workflow lint, image build with Compose smoke test. Not yet implemented: image publish/scan/attestation and migration compatibility checks (T063), staging/production deploy with GitHub Environments (T064), branch protection (T067).

## Operations
- Structured JSON logs with correlation IDs; redact secrets and payloads.
- Prometheus metrics: received events, attempts, successes/failures, delivery duration, pending/dead events, pending outbox, active workers, expired leases.
- Avoid high-cardinality labels (event/customer/user IDs).
- Grafana dashboards for API health, ingestion, delivery, worker/queue, retry/dead-letter, and DB health.
- Alerts for dead-letter growth, backlog, repeated failures, expired leases, Redis outage, DB pool exhaustion, and ingestion latency.

## Backup, restore, retention
Automate encrypted PostgreSQL backups and point-in-time recovery where supported. Perform restore drills. Define payload and attempt retention, deletion policies, and legal/privacy obligations before production.

## Clock synchronisation
Hosts running the API must keep their clocks synchronised (NTP). Stripe signature verification rejects timestamps more than 300 s from our clock, in either direction (ADR-021), and sessions, API key expiry and retry scheduling all depend on accurate time. Alert on clock skew.
