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

## Network boundaries
Only Nginx should be exposed publicly. PostgreSQL and Redis must remain on private Docker networks. Worker egress should be restricted and pass through the SSRF-safe outbound networking layer.

## Configuration
Provide `.env.example` with names, never real secrets:
`APP_ENV`, `DATABASE_URL`, `REDIS_URL`, `SECRET_KEY`, `ENCRYPTION_KEY`, token expiry settings, Celery broker/result settings, `MAX_REQUEST_SIZE`, `DEFAULT_RETRY_LIMIT`, `DEFAULT_DELIVERY_TIMEOUT`.

Use a managed secret store or secure environment injection in production. Rotate credentials and encryption keys deliberately.

## CI/CD
GitHub Actions: install dependencies → Ruff → Mypy → unit tests → integration tests → Docker build → staging deploy → smoke tests → production deploy with approval. Use backward-compatible migrations for overlapping app versions.

## Operations
- Structured JSON logs with correlation IDs; redact secrets and payloads.
- Prometheus metrics: received events, attempts, successes/failures, delivery duration, pending/dead events, pending outbox, active workers, expired leases.
- Avoid high-cardinality labels (event/customer/user IDs).
- Grafana dashboards for API health, ingestion, delivery, worker/queue, retry/dead-letter, and DB health.
- Alerts for dead-letter growth, backlog, repeated failures, expired leases, Redis outage, DB pool exhaustion, and ingestion latency.

## Backup, restore, retention
Automate encrypted PostgreSQL backups and point-in-time recovery where supported. Perform restore drills. Define payload and attempt retention, deletion policies, and legal/privacy obligations before production.
