# Changelog

All notable project changes should be recorded here. Use date and concise Added/Changed/Fixed/Security/Operations sections.

## 2026-12-28 — Emails about alerts (T064)

### Added
- The server reports its alerts to Healthchecks.io, which sends emails, also when the server is down (ADR-060). New setting `WG_ALERT_PING_URL`. New alerts: public address, certificate, age of the backup, disk.

## 2026-12-28 — Live (T064)

### Operations
- WebhookGuard runs in production: https://webhookguard.azeemahmad.me, API on https://api.webhookguard.azeemahmad.me. Nobody is told about alerts yet.

## 2026-12-28 — Dashboard on Cloudflare (T064)

### Changed
- In production the dashboard runs on Cloudflare Workers, and the server serves only the API and the capture addresses (ADR-059). New settings: `WG_DASHBOARD_DOMAIN` on the server, `scripts/deploy-dashboard.sh` for the dashboard. `WG_FRONTEND_IMAGE` is gone.
### Security
- Only the dashboard's exact origin may use the API from a browser. Pages refuse everything but `GET` and `HEAD`.

## 2026-12-28 — Dashboard journey in CI (T066)

- CI goes through the dashboard as a customer, in a real browser against the whole stack (`scripts/journey.sh`). New development dependency `playwright-core`, ADR-058.

## 2026-12-28 — Python version, crossed logins (T068)

- Tests and image use the same exact Python version, and CI checks it.
- Two logins at the same moment that end each other's sessions no longer give an error 500: one gets `503 SERVICE_BUSY` and can be repeated.

## 2026-12-27 — Fields to hide (T049)

- Each endpoint has a list of field names whose values are not shown, in addition to passwords, tokens and signatures. Only the view changes; deliveries send the original. `hidden_fields` in the endpoints API, migration `0022`, ADR-057.

## 2026-12-27 — Daily limits (T047)
### Added
- Each customer can send 10,000 webhooks and 50 MB a day (UTC). Beyond that, captures get `429 DAILY_LIMIT_REACHED`. The overview shows today's usage and warns from 80%. It also says when webhooks were refused because they no longer fit. `GET /usage`, migration `0021`, ADR-056.
- Replacing, pausing or deleting a capture address no longer has to wait while a flood of webhooks arrives.
### Operations
- Limits of a single customer: see "Limits of a customer" in `docs/deployment.md`.

## 2026-12-27 — Changing the password (T070)
### Added
- The account page can change the password. This signs out all other browsers. `POST /auth/password`, 5 attempts in 15 minutes. ADR-055.

## 2026-12-27 — Signing out other sessions (T015)
### Added
- An account page, behind the email address at the top of the dashboard: it lists the open sessions and can sign out all others. `GET /auth/sessions`, `POST /auth/sessions/end-others`. ADR-054.
- The sign-in form can sign out all other sessions (`end_other_sessions`).

## 2026-12-27 — Analytics page (T056)
### Added
- The dashboard has an analytics page: webhooks received, failed and retried over time, delivery times, and a comparison of endpoints. `GET /analytics/report`, also for API keys. ADR-053.
- `GET /analytics/overview` also returns `retried`.
### Changed
- Figures are counted many times faster: with a million webhooks, the overview takes under a second instead of failing after five.
### Operations
- Migration `0020` replaces an index of `webhook_events`. Captures, deliveries and event pages wait while it is built: 11 seconds for a million webhooks on a development machine.

## 2026-12-27 — Stopping during a backup, again
### Changed
- The backup container waits for restic when it is stopped, whatever else fails while stopping, and logs what failed (`stop_signal_failed`, `stop_wait_failed`). In one CI run it had still ended early, with exit code 1, and left a lock.

## 2026-12-27 — Overview page (T051)
### Added
- The dashboard opens with an overview: success rate, delivery time, counts by state and the latest events, for the last 24 hours, 7 days or 30 days. `GET /analytics/overview`, also for API keys. ADR-052.
### Operations
- PostgreSQL's container gets 256 MB of shared memory instead of 64 MB. A manual `VACUUM` of a large table failed with less.

## 2026-12-27 — Stopping during a backup
### Fixed
- The backup container could end before restic had removed its lock, in about one of four stops during a backup. The lock then held up cleaning up old backups for up to 30 minutes. Found by the production smoke test.

## 2026-12-27 — Audit records are deleted after one year
### Added
- The sweeper deletes API keys a year after they were revoked. ADR-051. Migration `0019`.
- The sweeper deletes audit records after one year and sessions a day after they expired. ADR-051. Migration `0018` stops logins for a moment.
### Changed
- The alert `OldWebhooksNotDeleted` is now `OldDataNotDeleted`.
### Security
- The application's database role can no longer delete users, and with them their audit records.

## 2026-12-27 — Webhooks are deleted after 30 days (T065, second part)
### Added
- The sweeper deletes webhooks 30 days after they were received, with their delivery attempts (`EVENT_RETENTION_DAYS`). ADR-050. Migration `0017` (index). The alert `OldWebhooksNotDeleted` reports when that keeps failing.

## 2026-12-27 — Backups (T065, first part)
### Added
- On a server, encrypted backups every hour to storage at another provider, a weekly test of restoring one, and `scripts/restore.sh` for a new server. ADR-049.
### Operations
- `scripts/deploy.sh` needs the `WG_BACKUP_…` settings at the end of `.env.example`.

## 2026-12-27 — Rights of database roles (T064, fourth part)
### Added
- CI fails if a migration takes a right away from a database role that the previous version may still need. ADR-048.

## 2026-12-27 — Outgoing connections, daily scans (T064, third part)
### Security
- On a server, a firewall limits the egress proxy to HTTPS ports on public addresses, and Grafana to nothing. The proxy asks public DNS servers only. ADR-047.
- The newest published images are scanned every day.

## 2026-12-27 — Production server (T064, second part)
### Added
- `docker-compose.production.yml` and `scripts/deploy.sh`: one server with HTTPS and a certificate that renews itself. ADR-046, `docs/deployment.md`.
### Fixed
- Nginx kept sending requests to the API's old address if the API got a new one.

## 2026-12-27 — Safer settings when deployed (T064, first part)
### Changed
- With `APP_ENV` set to `staging` or `production`, migrations need all five `MIGRATION_*_ROLE` settings. ADR-045.
- `/docs` and `/openapi.json` are off in staging too.

## 2026-12-27 — Published images (T063)
### Added
- CI scans both images for known vulnerabilities and, on `main`, publishes them to `ghcr.io` with signed attestations. ADR-044, `docs/deployment.md`.
- CI runs the previous version's tests on the new schema when the migrations change.

## 2026-12-27 — Load tests (T062)
### Added
- Load tests with k6 (`make load`, or the workflow "Load test") and a first baseline: `docs/load-baseline.md`. ADR-043.
### Fixed
- An overloaded API answered `500` when no database connection became free in time. It now answers `503 SERVICE_BUSY` with `Retry-After: 5`.
- Changing, pausing or resuming an endpoint, or replacing its capture address, could answer with an error after the change was saved. A new capture address, shown only once, was then lost.

## 2026-12-27 — Metrics and alerts (T060)
### Added
- Metrics of all processes, a monitor process, Prometheus with 14 alerts, and a Grafana dashboard. Optional: `docker compose --profile monitoring up --build --wait`, then http://127.0.0.1:3001. ADR-042.
- Dependency `prometheus-client`; migration `0016` (two indexes).
### Operations
- On an existing volume, create the monitor role by hand before running `migrate`, also without the profile (see `docs/deployment.md`). `.env` needs `WG_MONITOR_DB_USER`, `WG_MONITOR_DB_PASSWORD` and `WG_GRAFANA_ADMIN_PASSWORD`.
- Alerts are only visible in Grafana. Nobody gets a message yet.

## 2026-12-27 — Security matrix (T045)
### Added
- A test that every operation of the API refuses missing, forged, revoked and deactivated credentials.
- `docs/rls-review.md`: a proposal on row-level security, to be decided.

## 2026-12-26 — Events, replay and API keys in the dashboard (T053, T054, T055)
### Added
- Dashboard: a list of events with filters, a page for each event with its attempts and the request, replay, and management of API keys.

## 2026-12-26 — Endpoint pages (T052)
### Added
- Dashboard: list, create, change, pause, resume and delete endpoints, replace the capture address, sign deliveries, and check providers' signatures.

## 2026-12-26 — Dashboard shell (T050)
### Added
- The dashboard: creating an account, signing in and out, and the frame for the pages to come. `http://localhost:8080` now shows it. ADR-041.

### Security
- The dashboard's server holds no secrets, has no direct route to the API and never sees cookies. Pages have a strict content security policy.

### Operations
- New service `frontend` and network `web`. Recreate Nginx when upgrading. CI has a job for the dashboard, which the smoke test waits for.

## 2026-12-26 — Recording logins (T046)
### Security
- Logins and logouts are in the audit log. Failed logins are in the server log, without the email address typed. ADR-040.

## 2026-12-26 — Request IDs and access log (T061)
### Added
- Every API answer has an `X-Request-ID`. The same ID is in the logs of Nginx and the API.
- One log line per API request, without path, query string or client address, and one that names the event of each capture. ADR-039.

## 2026-12-26 — Hiding secrets in payloads (T043)
### Security
- The events API replaces secrets in query strings, JSON and form bodies and destination answers with `[redacted]`, by field name. Deliveries and replays still send the original. ADR-038.
- Logs also recognise secret names in `camelCase`, such as `accessKey`.

## 2026-12-26 — Tests against hostile DNS answers (T040)
### Added
- Tests that run the deployed egress proxy against DNS answers that change or mix public and internal addresses, and against redirects to internal addresses. No internal server was contacted. ADR-037.

### Security
- The egress proxy refuses `168.63.129.16`, Azure's platform services.

### Operations
- Restart `egress-proxy` to load the new policy. For production, give the proxy DNS resolvers that know public names only (T064).

## 2026-12-26 — Checking providers' signatures (T041)
### Added
- Endpoints can check the signatures of Stripe, GitHub and Shopify. Requests without a valid one get `401 SIGNATURE_INVALID` and are not stored. `PUT /api/v1/endpoints/{id}/signature-verification` turns this on or replaces the secret, `DELETE` turns it off. ADR-036.
- Endpoint responses have a `verification` field with the last rejection. Events have `signature_verified`.

### Security
- On endpoints that check signatures, knowing the capture URL is no longer enough to send events, or to block a genuine one with a forged duplicate. Only a dashboard session can change the check.

### Operations
- Migration `0015`. Update every API process before anyone turns the check on: older ones accept everything unchecked.

## 2026-12-26 — New capture URLs need a dashboard login
### Changed
- **API keys can no longer issue a new capture token** (`POST /endpoints/{id}/rotate-token` → `403 SESSION_REQUIRED`). Rotate in a dashboard session. ADR-035.

### Security
- A leaked API key can no longer get an endpoint's capture URL and have its own events signed and delivered.

## 2026-12-26 — Signed deliveries (T042)
### Added
- Endpoints can sign what they deliver, so receivers can check that a request comes from WebhookGuard. `POST /api/v1/endpoints/{id}/signing-secret` creates or replaces the secret, `DELETE` turns signing off. How to check a signature: `docs/api.md`. ADR-034.
- Endpoint responses have a `signing` field.
- `python -m app.modules.signing.reencrypt` encrypts the stored secrets with a new key.

### Security
- Signing secrets are stored encrypted. Only a dashboard session can create, replace or remove them. An event that cannot be signed waits instead of being sent unsigned.

### Operations
- **New required setting `ENCRYPTION_KEYS`** for the API and the worker. Back it up apart from the database.
- Migration `0014`. Update the worker before the API.
- New dependency: `cryptography`.

## 2026-12-26 — Rate limits (T044)
### Added
- Limits on logins, registrations, captures, replays, event reads, and changes to endpoints and API keys. Requests over a limit get `429 RATE_LIMITED` with `Retry-After`. Values: `docs/api.md`. ADR-033.
- `DESTINATION_HOST_LIMIT` (default 2): deliveries in progress to one destination host, for all customers together. It has an effect only with more than 2 worker processes. Events for a busy host wait a few seconds and use no attempt.

### Changed
- **API keys can no longer change an endpoint's destination** (`403 SESSION_REQUIRED`). This needs a dashboard login. Everything else in `PATCH /endpoints/{id}` still works with a key.

### Security
- A stolen API key can no longer send past events to another server.

### Operations
- The API's Redis user has new rights: restart Redis when deploying. If Redis is down, limits per customer are not applied and the API logs `rate_limit_unavailable`.

## 2026-12-26 — Failure-injection tests (T036)
### Added
- Tests that kill a worker process, cut database connections at commit, send one message to many workers, and run everything together under random failures. No product code changed.

## 2026-12-26 — Index for listing events by status
### Changed
- Listing `dead` or `cancelled` events no longer reads the whole table.

### Operations
- Migration `0013` blocks event writes, and so captures, while it builds the index.

## 2026-12-26 — Events API (FR-15)
### Added
- `GET /api/v1/events` with filters and cursor pages, `GET /api/v1/events/{id}` and `GET /api/v1/events/{id}/attempts`. ADR-032.

### Security
- Only dashboard sessions see captured requests and destination responses; API keys get `null`. Values of signature, token and key headers are hidden.
- Logs now also hide fields whose names contain `hmac` (such as `X-Shopify-Hmac-Sha256`), `x-auth`, `access-key`, `apikey`, `credential`, `jwt` or `passwd`.

## 2026-12-26 — Replay (T034)
### Added
- `POST /api/v1/events/{id}/replay` delivers a `delivered` or `dead` event again, with all its attempts available anew. Earlier attempts are kept, and the replay is audited. ADR-031.
- Destinations receive `X-WebhookGuard-Generation`: 1 for the original delivery, one more for each replay.

### Security
- Replays are not rate limited yet (T044); each customer's limit on deliveries in progress applies.

## 2026-12-26 — More attempts by default
### Changed
- `DEFAULT_RETRY_LIMIT` is 12 instead of 8, so retries cover about 10 hours on average. Only new endpoints get it: existing ones keep the number they were created with. An `.env` file that sets the old value still overrides it.

## 2026-12-26 — Retry schedule (T033)
### Added
- Failed deliveries wait longer after each attempt: a random time up to 1 minute at first, doubling to at most 6 hours. ADR-030.
- `Retry-After` from the destination is respected, up to 6 hours.

### Changed
- `410 Gone` and blocked destinations are not retried: the event is `dead` at once. Everything else, `404` included, is still retried up to `max_attempts`.

## 2026-12-26 — Limit on each customer's deliveries in progress (part of T044)
### Added
- `TENANT_DELIVERY_LIMIT` (default 1): how many deliveries one customer may have in progress. Set it for the dispatcher and the worker. ADR-029.
- Two indexes on `outbox` (migration `0012`).

### Changed
- The dispatcher serves customers in turn instead of first come, first served. Events over the limit wait in PostgreSQL and go out when a delivery ends.
- The dispatcher's database role can also read `outbox.user_id` and event, endpoint and account state; no payloads, destinations or emails.

### Security
- One customer's slow destinations can no longer occupy every worker (open since T032).

### Operations
- Keep the limit below the total number of worker processes. Migration `0012` blocks outbox writes, and so captures, while it builds the indexes.

## 2026-12-26 — Real delivery and attempt history (T032)
### Added
- The worker sends captured events to their destinations. ADR-028.
- Table `delivery_attempts`, and `delivered_at` / `last_error` on events (migration `0011`).
- Delivery headers `X-WebhookGuard-Event-Id` (stable, for ignoring duplicates) and `X-WebhookGuard-Attempt`.

### Changed
- Failed sends are retried after 5 minutes, up to the endpoint's `max_attempts`; then the event is `dead`.
- An outage of our own egress proxy uses none of the customer's attempts.
- The worker needs `EGRESS_PROXY_URL` in every environment, and gets 130 s to stop (`stop_grace_period`).
- Captured headers that differ from an excluded name only by `_` instead of `-` are no longer stored.

### Security
- The worker's database role can now read payloads and destinations. It cannot delete attempts or read stored responses.
- The sweeper's database role can no longer choose the times of outbox records.

### Operations
- **After upgrading, events that are still pending are sent, however old they are.** Pause endpoints first if that is not wanted.

## 2026-12-26 — Sweeper recovery (T035)
### Added
- `sweeper` process and Compose service: queues events again after a lost message, a crashed worker, a due retry, or the end of a pause or deactivation. ADR-027.
- Migration `0010`: three partial indexes on `webhook_events`.
- New env vars: `WG_SWEEPER_DB_USER` / `WG_SWEEPER_DB_PASSWORD`, and `MIGRATION_SWEEPER_ROLE` (set for the migrate job).

### Security
- The sweeper has its own PostgreSQL role: it reads state, adds outbox records and changes nothing. It has no Redis access.
- The tenant code guard now checks every argument of a query, not only the first.

### Operations
- On an existing volume, create the sweeper role by hand before running `migrate` (see `docs/deployment.md`).

## 2026-12-26 — Outbound transport and egress proxy (T031)
### Added
- `OutboundTransport`: HTTPS requests through an egress proxy, with one deadline, bounded responses and no redirects. Not used by the worker until T032. ADR-026.
- `egress-proxy` Compose service (Smokescreen v1.0.1), with the `delivery` and `egress` networks.
- New env var `EGRESS_PROXY_URL` (worker only; required in staging/production).

### Changed
- Destination URLs may use only ports 443 and 8443; others get `422`. Endpoints already saved with another port keep it until edited, but requests to them will be refused.
- A final dot in the destination host is removed (`https://example.com./` becomes `https://example.com/`).
- Undelivered events of deactivated accounts are held until the account is reactivated.
- HTTPX is now a runtime dependency.

### Security
- The proxy refuses non-public addresses at connection time and connects to the address it checked.
- The worker and dispatcher no longer receive `SECRET_KEY`.
- HTTPX and HTTPCore logs are limited to warnings: they would contain destination URLs and headers.

### Operations
- Re-run `migrate`: the worker role needs access to `users (id, is_active)` and refuses to start without it.
- In production, limit the proxy's network to outbound TCP 443/8443 and DNS.

## 2026-12-26 — Delivery states and atomic claims (T030)
### Added
- Event states `processing`, `retry_scheduled`, `delivered`, `dead` and `cancelled`, with one transition table.
- `DeliveryClaimer`: one worker at a time owns a numbered attempt, under a 180 s lease. ADR-025.
- Migration `0009`: `current_generation`, `attempt_count`, `next_attempt_at`, `claim_token`, `lease_expires_at` and their CHECKs.
- New env vars: `WG_WORKER_DB_USER` / `WG_WORKER_DB_PASSWORD`, and `MIGRATION_WORKER_ROLE` (set for the migrate job).

### Changed
- The worker claims each event and releases it, because there is no outbound transport yet. Events stay `pending`.

### Security
- The worker has its own PostgreSQL role: no payloads, headers, destinations, token hashes or users.
- The worker refuses to start if its database login or grants are wrong.

### Operations
- Existing data volumes need the worker role created by hand, or a recreated volume (docs/deployment.md).

## 2026-12-09 — Outbox dispatcher (T025)
### Added
- Outbox dispatcher (`python -m app.workers.dispatcher`, `dispatcher` Compose service).
  - It claims committed outbox records in PostgreSQL (`FOR UPDATE SKIP LOCKED`, 120 s lease, claim token).
  - It publishes event IDs to the worker queue and marks each record published.
  - It recovers crashed claims after the lease. ADR-024.
- Migration `0008`: outbox `available_at`, `claim_token`, `publish_attempts`, `last_publish_error`, CHECKs, and the index `ix_outbox_unpublished_available_at`.
- New env vars:
  - `WG_REDIS_DISPATCHER_PASSWORD`;
  - `WG_DISPATCHER_DB_USER` / `WG_DISPATCHER_DB_PASSWORD`;
  - `MIGRATION_DISPATCHER_ROLE` (set for the migrate job).

### Changed
- A failed publish is retried forever: 1 s doubling to 60 s, with jitter, per record and process-wide. Published records are kept until retention (T065).
- The publisher no longer declares the queue. Celery routes through the anonymous exchange, and the worker declares the queue when it consumes.

### Security
- The dispatcher has its own PostgreSQL role. It can read and update the outbox claim columns only: no event bodies, no other tenant data, no inserts, deletes or DDL.
- The Redis user `wg_dispatcher` may only `PING` and `LPUSH` to the delivery queue.
- The tenant code guard now limits each unscoped class to its module and models, and catches column selects.

### Operations
- Existing data volumes need the dispatcher role created by hand, or a recreated volume (docs/deployment.md).
- Dispatcher health means the database loop is running. A broker outage shows up as `outbox_publish_failed` logs.

## 2026-12-09 — Celery worker and Redis ACL users (T024)
### Added
- Celery 5.7 worker (`app/workers/`, `worker` Compose service). Task messages carry the event ID only (`enqueue_delivery` → `webhookguard.deliver_event`). JSON only, late acks, prefetch 1, `wg:celery:` key prefix, no remote control or events. ADR-023.
- Heartbeat-file health check for the worker (`python -m app.workers.heartbeat`).
- Per-service Redis ACL users from `infrastructure/redis/acl.rules`: `wg_api` (PING only) and `wg_worker` (Celery keys only). New env vars `WG_REDIS_API_PASSWORD`, `WG_REDIS_WORKER_PASSWORD`, `WG_REDIS_MAXMEMORY`, `WG_REDIS_MEM_LIMIT`, `WORKER_CONCURRENCY`.

### Changed
- `REDIS_PASSWORD`/`requirepass` removed; the Redis `default` user is disabled. Each service's `REDIS_URL` names its own ACL user, and staging/production require a user and password.

### Security
- Pickle refused. Celery's log records are sanitised so task arguments and message bodies never reach logs.
- Redis runs as uid 999 with no capabilities and a memory cap. Passwords are stored as hashes and never appear on argv.
- The worker has no internet egress (backend network only).
- Accepted exception: `wg_worker` may use `EVALSHA`/`SCRIPT LOAD`, because kombu's lock release needs Lua (ADR-023).

## 2026-12-09 — Deduplication (T022)
### Added
- Endpoint settings `dedupe_strategy` (`none` default, `stripe`, `github`, `shopify`, `header`) and `dedupe_header`. Redeliveries with a known key get `200 {"event_id": <original>, "duplicate": true}` and store nothing. ADR-022.
- `webhook_events.dedupe_key` / `dedupe_outcome` with a per-endpoint partial unique index (migration `0007`). Requests without a usable key are stored and marked `missing`.

### Changed
- Capture `202` responses now include `"duplicate": false`.

### Security
- Keys are namespaced by source and long or non-printable values are hashed, so a raw value cannot collide with a digest. Credential, proxy and hop-by-hop headers can't be chosen as the dedupe header. Concurrent duplicates store exactly one event.

## 2026-12-09 — Inbound signature adapters (T021)
### Added
- `app/modules/security/signatures`: Stripe, GitHub and Shopify verifiers behind one interface (`get_verifier(provider).verify(request, secret, now)`), returning `verified`/`missing`/`invalid`/`expired`. Library only; T041 wires it into ingestion. ADR-021.

### Security
- Exact raw bytes, constant-time comparison, strict header parsing (repeated or ambiguous headers are invalid), Stripe 300 s tolerance in both directions, `expired` only for genuine signatures, secrets hidden from `repr`, pickling and equality.

## 2026-12-09 — Durable ingestion (T020 + T023)
### Added
- `POST /webhooks/in/{token}`: bounded raw capture; event and outbox record committed in one transaction before `202 {"event_id"}`. ADR-020.
- `webhook_events` and `outbox` tables (migration `0006`), tenant-owned with composite FKs.
- Settings `MAX_REQUEST_HEADER_COUNT` (100) and `MAX_REQUEST_HEADER_BYTES` (32 KiB).

### Security
- Unknown, malformed, rotated, deleted and deactivated-owner tokens get the same `404`; paused endpoints get `503` with `Retry-After: 60`.
- Credential, hop-by-hop and proxy headers are not stored, and neither is the token-bearing path. The endpoint is locked `FOR SHARE`, so a rotation, deletion or pause that commits first always wins.
- The Compose smoke test checks a real capture through Nginx, and that the payload and token stay out of the logs.
- Captures wait at most 2 s behind an endpoint change (`503 ENDPOINT_BUSY`). Nginx's request ID header is now `X-WG-Request-ID`, so a provider's `X-Request-ID` is stored unchanged.

### Changed
- `CaptureTokenLookup.resolve()` was replaced by `lock_for_capture()`.

## 2026-12-09 — Endpoint API and audit records (T014)
### Added
- `POST/GET /api/v1/endpoints`, `GET/PATCH/DELETE /api/v1/endpoints/{id}`, `POST /api/v1/endpoints/{id}/pause`, `/resume`, `/rotate-token`, using a session or an API key. ADR-018.
- `audit_logs` table (migration `0005`): endpoint create/update/delete/pause/resume/token rotation and API key create/revoke, with actor (session or API key) and changed fields. ADR-019.

### Changed
- API key authentication now identifies the key, so audit records name it; key revocation locks the key row.

### Security
- Audit records never contain destination URL values or tokens, and are written in the same transaction as the change. The application role cannot update, delete or truncate them (also checked in the Compose smoke test).
- Capture token shown only on creation and rotation; rotation invalidates the old token immediately. Endpoint responses are `no-store`. Foreign, deleted and unknown endpoints get the same `404`.
- Endpoint changes are validated before any row lock and serialized by it, so concurrent edits keep a complete audit trail.

## 2026-12-08 — Endpoint domain model (T013)
### Added
- `webhook_endpoints` table (migration `0004`): tenant-owned, soft delete (`deleted_at`), pause (`paused_at`), per-endpoint `max_attempts` (1–20) and `timeout_seconds` (1–30) defaulting from settings. ADR-018.
- Capture tokens `wgc_…` (256-bit) with capture URLs built from `PUBLIC_BASE_URL`; `CaptureTokenLookup` for ingestion.
- At most 100 non-deleted endpoints per user (provisional).

### Changed
- `DEFAULT_RETRY_LIMIT` bounded to 1–20 and `DEFAULT_DELIVERY_TIMEOUT` to 1–30 s.
- API key and endpoint names share one display-name rule (`app/common/text.py`).

### Security
- Capture tokens stored only as SHA-256 hashes; shown only at creation (and on rotation, T014).
- Save-time destination checks: https only; printable ASCII only; no credentials, fragments, localhost or single-label hosts; no non-public IP literals, including non-canonical IPv4 spellings, multicast, zone IDs and IPv4 embedded in IPv6. The stored URL is the normalised, validated one. Error messages never echo the URL. Connection-time SSRF controls remain T040.

## 2026-12-08 — Tenant scoping (T012)
### Added
- Tenant model (user = tenant) and tenant-scoped data access: `TenantOwned` mixin, `TenantScopedRepository`, `CurrentTenant`/`SessionTenant` dependencies. ADR-017.
- CI guards: schema guard (every table tenant-owned or exempt; composite FKs between tenant tables), code guard (no unscoped queries on tenant models), cross-tenant harness and operation coverage guard.

### Changed
- API keys use the tenant-scoped repository; authentication lookup is a separately named unscoped class.

### Security
- Ownership (`user_id`) and IDs are immutable on loaded rows; scoped updates cannot change them; other tenants' IDs get the same 404 as missing IDs.

## 2026-12-08 — API keys (T011)
### Added
- `POST /api/v1/api-keys`, `GET /api/v1/api-keys`, `DELETE /api/v1/api-keys/{key_id}` (session-only), and `Authorization: Bearer wgk_…` authentication for API routes (`api_keys` table; migration `0003`).
- Optional key expiry (1–365 days); `last_used_at` tracking; at most 25 unrevoked keys per user (provisional).

### Security
- Keys (256-bit) stored only as SHA-256 hashes; plaintext shown once. Keys cannot manage keys.
- Ambiguous credentials (cookie plus `Authorization`, or repeated `Authorization`) are rejected; invalid keys never fall back to the session. Strict Bearer parsing; `WWW-Authenticate: Bearer` on 401. ADR-016.

## 2026-12-08 — Dashboard authentication (T010)
### Added
- `POST /api/v1/auth/register`, `/login`, `/logout`, `GET /api/v1/auth/me` with server-side sessions (`users`, `user_sessions`; migration `0002`).
- Settings: `PUBLIC_BASE_URL`, `SESSION_IDLE_TIMEOUT_SECONDS`, `SESSION_ABSOLUTE_TIMEOUT_SECONDS`.

### Changed
- `POST /auth/refresh` removed from the API contract; sessions extend on activity up to the absolute lifetime.
- Coverage now measures async ORM code correctly (greenlet concurrency).

### Security
- Session tokens (256-bit) stored only as SHA-256 hashes; `HttpOnly`, `SameSite=Lax`, `__Host-` + `Secure` when deployed; rotation on login and server-side revocation on logout.
- Origin-based CSRF protection on every state-changing API operation.
- Argon2id with pinned parameters on a bounded worker pool (fail-fast 503 under load); generic login errors with dummy verification for unknown emails; NFKC password normalization. ADR-015.

## 2026-12-08 — CI baseline (T005)
### Added
- GitHub Actions CI: lint/format/types, unit + integration tests on PostgreSQL/Redis with an 80% coverage gate, dependency audit (pip-audit) and workflow lint (zizmor), Docker image + Compose smoke test.
- Dependabot for actions, uv, Dockerfile, and Compose images; root `Makefile` mirroring CI.

### Security
- Actions pinned by SHA; images pinned by digest; locked dependencies enforced; read-only token; cache writes only from trusted runs. ADR-014.

## 2026-12-08 — Local stack (T004)
### Added
- Backend Docker image (multi-stage uv build, non-root), Docker Compose stack (PostgreSQL, Redis, one-shot migrations, API, Nginx), `.env.example`, `scripts/compose-smoke.sh`.
- Redis client and Redis readiness check; `/health/ready` reports database and Redis.

### Security
- Edge: only Nginx is published; forged forwarding/Host headers neutralized; capture tokens and query strings kept out of access and error logs; bodies never buffered to disk; readiness internal-only.
- Separate schema-owner and DML-only database roles; app role cannot alter schema or migration state.
- API has no internet egress; read-only, capability-dropped, non-root containers; Redis password never on a command line.
- Staging/production reject placeholder (`change-me`) secrets. ADR-013.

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
