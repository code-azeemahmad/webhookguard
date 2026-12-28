# Master Task Backlog

Statuses: `not_started`, `in_progress`, `blocked`, `done`. All tasks begin `not_started`; update only after inspecting and verifying actual implementation.

## Foundation
- [x] T001 Inspect repository baseline and reconcile target structure. `done` — see `docs/reconnaissance.md`.
- [x] T002 Initialize backend project, settings, logging, liveness `/health`. `done` (`/health/ready` moved to T003)
- [x] T003 Configure PostgreSQL, SQLAlchemy (async API + sync worker engines, ADR-010), Alembic, migrations, `/health/ready`. `done` (ADR-012)
- [x] T004 Add Docker Compose, Nginx development routing, `.env.example`, Redis readiness check, internal-only readiness, one-shot migrations with separate DB roles. `done` (ADR-013; `scripts/compose-smoke.sh`)
- [x] T005 Configure Ruff, Mypy, Pytest, CI baseline. `done` (ADR-014; `.github/workflows/ci.yml`, `Makefile`)
- [ ] T006 Allow `uv run pytest|ruff|mypy` and `uv sync` in `.claude/settings.json`; fix README "Fastapi" casing.

## Identity and endpoints
- [x] T010 Implement users, password hashing, authentication/session lifecycle. Add a session-scoped "schema at head" test fixture; verify `compare_server_default` has no false positives with real server defaults. `done` (ADR-015; migration `0002`)
- [x] T011 Implement API key generation, hashing, listing, revocation. Must resolve to the same `CurrentUser`; define cookie+Bearer precedence and keep CSRF for cookie credentials (ADR-015 constraints). `done` (ADR-016; migration `0003`)
- [x] T012 Add tenant-scoped repository/service patterns and isolation tests. `done` (ADR-017)
- [x] T013 Implement endpoint model, capture token generation/hash lookup. `done` (ADR-018; domain layer only, routes in T014)
- [x] T014 Implement endpoint CRUD, pause/resume, audit records. `done` (ADR-018, ADR-019)
- [x] T015 Ended sessions and revoked API keys are deleted (ADR-051); users can see their open sessions and end all others (ADR-054).
- [x] T070 Signed-in users can change their password, which ends all sessions. `done` (ADR-055)

## Ingestion and asynchronous processing
- [x] T020 Implement bounded raw request capture and metadata preservation. `done` (ADR-020; merged with T023, migration `0006`) Resolve endpoints with `CaptureTokenLookup`; decide paused (reject per ADR-018) and deactivated-user captures (open question). Re-read the endpoint `FOR SHARE` (token hash, `deleted_at IS NULL`) inside the ingestion transaction so a rotation or delete that commits first always wins; test the interleaving (ADR-018).
- [x] T021 Implement provider signature adapter interface and initial provider(s). `done` (ADR-021; Stripe, GitHub, Shopify; library only)
- [x] T022 Implement configurable dedupe key and uniqueness enforcement. `done` (ADR-022; migration `0007`)
- [x] T023 Persist event and outbox in one transaction; acknowledge after commit. `done` with T020 (ADR-020)
- [x] T024 Configure Celery/Redis and ID-only task payloads. Replace `requirepass` with a Redis ACL user lacking `@dangerous` (disable `default`); worker containers get no `--proxy-headers` and no egress (ADR-013).
- [x] T025 Implement idempotent outbox dispatcher and recovery (ADR-024). Add a publish-only `wg_dispatcher` Redis user; "published" means handed off; publish outside the claim transaction; no `countdown`/`eta` (ADR-023 follow-ups). Done: own DB role (outbox columns only), `wg_dispatcher` = `PING` + `LPUSH` (no queue declaration needed: anonymous exchange).

## Delivery and reliability
- [x] T030 Define event state machine, generation model (add `webhook_events.current_generation`, see reconnaissance #1), atomic claims. Treat task messages as hints (forged IDs possible); bound attempts per event so a poison event cannot redeliver forever (ADR-023). Load event and tenant from PostgreSQL, never the message; ignore unknown/terminal IDs, with a forged/replayed-ID test; give the worker its own DB role like the dispatcher's (ADR-024). `done` (ADR-025; migration `0009`). The worker claims and releases; nothing is sent until T031/T032.
- [x] T031 Implement SSRF-safe outbound HTTP transport. Dedicated egress network/proxy for the dispatcher; denylist includes Docker subnets and `127.0.0.11` (ADR-013). Worker gets a third internal network holding only the egress proxy; drop `SECRET_KEY` from the worker and dispatcher envs (ADR-023, ADR-024). `done` (ADR-026). Smokescreen egress proxy; ports 443 and 8443 only; events of deactivated accounts are held. The worker does not send yet (T032).
- [x] T032 Implement delivery attempt persistence and response bounds. Settle results by claim token and generation, never `release()` after a request may have been sent; handle the task soft time limit. Use `OutboundTransport` (ADR-026): it returns 3xx as a response and raises `OutboundError` with a kind to store; allow for its deadline in the lease budget. Before sending: extend the worker role's grants, (T035, its prerequisite, is done). `done` (ADR-028; migration `0011`). Every failure is retried after a fixed 5 minutes until T033.
- [x] T033 Implement retry classification, exponential backoff, jitter, Retry-After. Replace the fixed `RETRY_DELAY` (ADR-028); only `410 Gone` and `blocked` stop retrying at once; everything else, `404` included, keeps retrying with growing delays (product owner, 2026-12-26). The sweeper queues due retries, at most 40 a second over all tenants (ADR-027): enough for the default workers. `done` (ADR-030).
- [x] T034 Implement dead-letter state and replay generation. A replayed event's old outbox records lengthen the sweeper's resend interval (ADR-027): count only the current generation's. `done` (ADR-031): `POST /events/{id}/replay`; the old records are deleted. Cancel (`POST /events/{id}/cancel`) is not part of it and still undefined.
- [x] T035 Implement processing leases, renewal, and sweeper recovery. Re-enqueue events still unclaimed after a deadline (Redis restart/OOM loses messages; ADR-023), including events published by the dispatcher but never claimed (ADR-024). Also covers events released before T032, held by a pause or a deactivated account (ADR-026), refused during a database error, or left `processing` by a crashed worker (ADR-025). Use `DeliveryClaimer`; add the expired-lease index; test crash, immediate redelivery, then recovery. `done` (ADR-027; migration `0010`). Lease renewal was not needed: the 180 s lease outlasts the 120 s task limit.
- [x] T036 Add failure-injection and concurrency integration tests. `done`: every scenario in `docs/testing.md` has a test; no product code had to change.
- [x] T037 Events API: list with filters and cursor pages, details, attempts (FR-15). Added 2026-12-26; no earlier task covered it. `done` (ADR-032). Index for the status filter: migration `0013`. Open: rights of API keys.

## Security
- [x] T040 Complete destination SSRF/DNS rebinding/redirect defenses: permanent tests of the deployed proxy with a hostile DNS server and an internal server that must never be contacted; whole deliveries with changing names and redirects; Azure's platform address refused; security review. `done` (ADR-037).
- [x] T041 Implement inbound signature verification and timestamp tolerance: opt-in per endpoint for Stripe, GitHub and Shopify, encrypted secrets, forged requests rejected with `401`. `done` (ADR-036; migration `0015`).
- [x] T042 Implement outbound signing and secret encryption/rotation: opt-in signing secret per endpoint, 24-hour overlap on rotation, AES-256-GCM with replaceable keys. `done` (ADR-034).
- [x] T043 Implement sensitive-data redaction: secrets in query strings, JSON and form bodies and destination answers are hidden by field name when shown. `done` (ADR-038).
- [x] T044 Implement distributed rate limits and quotas: Nginx limits per address and capture URL, limits per customer on replays, event reads and changes, a limit on deliveries in progress per customer (ADR-029) and per destination host, and a dashboard session for changing destinations. `done` (ADR-033). Not included: login audit (T046), daily quotas (T047), a total deadline for request bodies (connections per address are limited instead), `uvicorn --limit-concurrency` (it would refuse health checks).
- [x] T045 Complete tenant isolation and security test matrix. Tests done: other customers (`RESOURCE_FAMILIES`) and bad credentials, both for every operation. Row-level security was approved for later: T069 (`docs/rls-review.md`). Includes the PostgreSQL row-level security design review deferred by ADR-017 (worker/dispatcher/sweeper bypass, per-transaction tenant setting).
- [x] T046 Audit logins and logouts, and log failed logins. `done` (ADR-040). Open: showing customers failed logins to their account.
- [x] T047 Daily limits per customer: 10,000 webhooks and 50 MB, others for single customers. `done` (ADR-056)
- [ ] T048 Serve customers in turn when they share a busy destination host. Today the customer being served can keep its place (ADR-033). Needs a design, probably with a schema change. **Wait until there are more than 2 workers:** with 2 the limit per host (2) is never reached, so it would change nothing. Do it before raising `WORKER_CONCURRENCY` above `DESTINATION_HOST_LIMIT`.
- [x] T049 Let customers name more fields to hide, for each endpoint. `done` (ADR-057)

## Frontend
- [x] T050 Build auth pages and authenticated dashboard shell. `done` (ADR-041).
- [x] T051 Build overview metrics and recent activity. `done` (ADR-052)
- [x] T052 Build endpoint list/create/edit/detail/pause/resume. `done`, with the capture address, signing secrets and signature checks.
- [x] T053 Build event list, filters, and cursor pagination. `done`
- [x] T054 Build event details and attempt timeline. `done`
- [x] T055 Build replay UX and API key management. `done`. Not included: cancelling an event, whose meaning is still undecided (`docs/decisions.md`, "Decisions requiring confirmation").
- [x] T056 Build analytics pages. (ADR-053)

## Operations and release
- [x] T060 Prometheus metrics, Grafana dashboard, alerts. `done` (ADR-042). Alerts are visible in Grafana only: sending them, and a check from outside, moved to T064.
- [x] T061 Correlation IDs and a redacting access log. `done` (ADR-039). Exception messages were already left out in staging and production. Moved: shipping audit records to an external append-only store (ADR-019 accepted limits) to T064, dispatcher metrics to T060.
- [x] T062 Add k6 load tests and establish baseline. `done` (ADR-043, `docs/load-baseline.md`). Targets for speed are still to be decided.
- [x] T063 Build, scan and publish images in CI, and check migrations against the previous version. `done` (ADR-044). Smoke tests on a staging server moved to T064.
- [ ] T064 Configure production deployment, TLS, private networks. `started`: migrations refuse to run without the restricted roles, and `/docs` is off in staging (ADR-045). One server with Docker Compose, HTTPS and a deploy script that verifies the image (ADR-046). Dashboard and backups on Cloudflare, server on AWS (ADR-059). Live since 2026-12-28, checked by hand with a real account and delivery. Still to do: One API process for now (ADR-048): one stores 130 to 200 webhooks a second (`docs/load-baseline.md`), and several in one container need the multiprocess mode of `prometheus-client` (ADR-042). Alerts by email, also when the server is down: ADR-060, on the server since 2026-12-28; the test alert arrived. Consider shipping audit records to an external append-only store (ADR-019). `real_ip` handling only if a load balancer fronts Nginx. Done: outgoing connections, DNS and daily scans (ADR-047); lost rights of database roles, secrets stay in `.env` (ADR-048).
- [x] T065 Configure encrypted backups, restore drill, retention. `done` (ADR-049, ADR-050). Webhooks, attempts and outbox records are deleted after 30 days. Open: how long audit records are kept, a real storage provider (with T064), and telling customers about the period in the dashboard.
- [ ] T066 Verify end-to-end Definition of Done. The dashboard journey runs in CI in a real browser (`scripts/journey.sh`, ADR-058). Checked on production by hand on 2026-12-28: sign-up, endpoint, webhook, delivery, sign-out. Failure injection and crash recovery are tested in CI only (`docs/testing.md`). **Not proven on the deployed server:** an attempt on 2026-12-28 stopped no service, because Systems Manager's shell may not kill container processes, and was then ended. Do it on a staging server, or before there are customers.
- [x] T067 Branch protection on `main`: the checks `lint`, `test`, `security` and `smoke` must pass, also for administrators; no force pushes, no deletion. `done` 2026-12-28 (repository settings). If one of these jobs gets another name in `ci.yml`, change it there too, or nothing can be merged.
- [x] T068 Pin the exact Python version: `backend/.python-version`, checked against the image in CI. `done` (ADR-009)
- [ ] T069 Add row-level security before team workspaces (FR-26), as described in `docs/rls-review.md`.

## Task execution rule
Before marking a task done, record implementation references, tests run, and any follow-up work in `progress.md`. Split tasks that exceed a focused reviewable change.
