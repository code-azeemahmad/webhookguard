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
**Exact version (T068, 2026-12-28):** `backend/.python-version`, which uv uses in CI and for development. CI fails if the image has another one: when an update of the base image changes it, change the file too, so that the tests run with what is deployed.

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
- `/health` lives outside `/api/v1` and uses the standard success envelope. OpenAPI docs are disabled only in production (since ADR-045 also in staging).  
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
- Containers: API, migrations, and Nginx run non-root with read-only root filesystems, `cap_drop: ALL`, and `no-new-privileges`; Redis gets its password via a tmpfs config file (never argv) with `maxmemory-policy noeviction` and no persistence. *Superseded for Redis by ADR-023:* per-service ACL users replace `requirepass`, the `default` user is disabled, and Redis runs non-root with no capabilities and a `maxmemory` cap.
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
- Every state-changing `/api/v1` operation must reject cross-site requests (test over all OpenAPI operations). Cookie and Bearer credential handling for API keys is defined in ADR-016.
- Rehashing outdated hashes on login adds one hash to that successful login (accepted timing difference). The cookie `Max-Age` equals the absolute lifetime (survives browser restarts; the server enforces idle expiry).  
**Reason:** Same-origin dashboard, PostgreSQL already consulted per request, immediate revocation required; least security-critical code. See the options analysis in the 2026-12-08 session notes (`project-management/progress.md`).

### ADR-016: API keys for programmatic access
**Decision (confirmed by product owner 2026-12-08):**
- **Scopes:** none in the MVP. A key acts with its user's full API access, except key management (below). Scopes can be added later as an additive column; existing keys would default to full access.
- **Expiry and rotation:** expiry is optional and chosen at creation as `expires_in_days` (1–365) or never. Rotation is manual: create a new key, move clients over, revoke the old one. There is no automatic rotation.
- **Credential conflict:** a request carrying both the session cookie and `Authorization` is rejected with `400 AMBIGUOUS_CREDENTIALS`. There is never a silent choice between credentials, and never a fallback from an invalid key to the cookie.
- **Key management is session-only:** creating, listing, and revoking keys requires a dashboard session. A key gets `403 SESSION_REQUIRED`, so a leaked key cannot mint replacement keys that outlive its revocation.
- **Format and storage:**
  - The key is `wgk_` followed by 256 bits from `secrets.token_urlsafe(32)`. Only its SHA-256 digest is stored, the same as session tokens.
  - The first 12 characters (`key_prefix`) are stored for display.
  - The plaintext is returned once, in the creation response.
- **Authentication:**
  - `Authorization: Bearer <key>` (scheme case-insensitive). Any other scheme, a malformed value, or an unknown, revoked, or expired key, or a key whose user is inactive, gives `401 NOT_AUTHENTICATED`.
  - CSRF origin checks apply to cookie credentials only: a header credential cannot be sent cross-site by a browser.
  - `last_used_at` is written at most once per minute.
- **Limits:** at most 25 unrevoked keys per user (provisional; revoke keys to free slots); otherwise `409 API_KEY_LIMIT_REACHED`. Listing returns only unrevoked keys (active and expired), so it is bounded. Revoked keys are hidden; their audit trail belongs to audit records (T014).
- **Tenant isolation:** every key query filters by the owning user. Another user's key id gets `404`, never `403`.

**Implementation constraints (T011 review, 2026-12-08):**
- Credential resolution lives in `app/api/principal.py`, so `auth` and `api_keys` never import each other. It runs before any database query: repeated `Authorization` headers, or a cookie together with `Authorization`, give `400 AMBIGUOUS_CREDENTIALS`. Anonymous cross-site writes give `403`.
- Bearer parsing is strict (RFC 6750): `Bearer`, ASCII space(s), then the token. Tabs and other whitespace are rejected. A key must exactly match `wgk_` plus 43 base64url characters before it is hashed. A 401 on the header path carries `WWW-Authenticate: Bearer`.
- `last_used_at` is recorded on successful authentication, including when the operation itself is then refused (e.g. `403 SESSION_REQUIRED`).
- Key names reject control and format characters (Unicode `Cc`/`Cf`, including bidi overrides).
- Future account-level actions (password change, account deletion, session listing) must use `SessionUser`, like key management. Reactivating a deactivated user re-enables their unrevoked keys.
- **Edge authentication constraint:** because any `Authorization` header is treated as the credential, HTTP Basic (or SSO/Negotiate) in front of the app must not forward `Authorization` to the API. Otherwise every dashboard request gets `400`. Whether to support such deployments is an open question (`assumptions-and-open-questions.md`).  
**Reason:** Least privilege for the credential most likely to leak (stored in scripts and CI). It is consistent with ADR-015's session design, and avoids inventing a scope taxonomy before resource routes exist.

### ADR-017: Tenant model and tenant-scoped data access
**Decision (tenant model and enforcement layer confirmed by product owner 2026-12-08; details from the T012 reviews):**
- **Tenant = user** for the MVP (PRD §8 excludes team and organization RBAC; team workspaces are FR-26, P2).
- **Every tenant-owned table carries `user_id`**, including deep children (events, attempts, replays): `user_id UUID NOT NULL REFERENCES users ON DELETE CASCADE`, indexed, declared through the `TenantOwned` mixin (`app/db/tenancy.py`). This keeps the guard, predicates, indexes, and any future RLS policy uniform (no joins), and lets workers derive the tenant from a claimed row.
- **Parent and child tenants must match, enforced by the database:**
  - a parent that has tenant-owned children adds `UNIQUE (id, user_id)`;
  - a child references it with a composite FK `(parent_id, user_id) REFERENCES parent (id, user_id)`;
  - every parent ID taken from a request (path, query, or body) is first resolved through the caller's scoped repository.
- **One seam for scoping:** request code obtains a `TenantContext` only from `CurrentTenant` / `SessionTenant` (`app/api/principal.py`). Tenant-owned data is loaded only through `TenantScopedRepository` subclasses:
  - every statement they build carries the tenant predicate;
  - ORM flushes of objects loaded that way are addressed by primary key;
  - `add()` accepts only new objects and stamps the tenant;
  - `_update_one()` refuses `id`/`user_id`;
  - a flush-time check makes `id` and `user_id` immutable on loaded rows;
  - per-tenant invariants serialize on `lock_tenant()` (`SELECT … FOR NO KEY UPDATE` on the user row, which does not block foreign-key inserts).
- **Unscoped access is explicit, named, and narrow.** There are three categories, each a separately named class documented at its definition and allowlisted in the code guard:
  1. credential lookups by secret hash (sessions, `ApiKeyCredentialLookup`);
  2. capture-token ingestion (T020);
  3. system processes (worker, dispatcher, sweeper) that claim rows by lease. These derive a `TenantContext` from the claimed row and load related tenant data through scoped repositories, so a corrupted reference fails closed. The worker-side `TenantContext` factory is added to the guard's allowlist when it is first needed.
- **Other tenants' resources are indistinguishable from missing ones:** another tenant's resource ID gets the identical response to a nonexistent ID (`404`), for reads and mutations. Never "load by ID, then check owner".
- **Enforced by tests:**
  - **Schema guard:** every table is tenant-owned (mixin, NOT NULL, cascading FK, leading index) or exempt with a reason, and FKs between tenant-owned tables must be composite with `user_id`.
  - **Code guard (AST):** no `select`/`update`/`delete`/`insert`/`session.get`/`merge` on a tenant-owned model outside scoped repositories or allowlisted unscoped classes; no `TenantContext(...)` outside `principal.py`.
  - **Cross-tenant harness:** listings; identical 404 for foreign and missing IDs, via session and API key; the owner's view unchanged after foreign probes; a positive control.
  - **Operation guard:** every API operation belongs to a resource family or is exempt with a reason.
- **PostgreSQL row-level security** was deferred to a design review in T045. Approved on 2026-12-27 as proposed in `docs/rls-review.md`: before team workspaces (FR-26), not for the first release (T069). It would need policy bypass for the system roles, and every connection path would need to set the tenant variable.  
**Reason:** NFR-03 and security.md. These checks turn "remember to filter" into structure and failing tests before the first customer-facing resources (endpoints, T013) arrive.

### ADR-018: Webhook endpoints, capture tokens, and lifecycle semantics
**Decision (product owner confirmed the first four bullets, 2026-12-08):**
- **Capture URL shown once.** The capture token is `wgc_` plus 256 random bits. Only its SHA-256 digest and a 12-character display prefix are stored (FR-04). The full capture URL, `{PUBLIC_BASE_URL}/webhooks/in/{token}`, built from configuration and never from the request Host (ADR-013), is returned only on creation and on token rotation. A lost URL is recovered by rotating (`POST /endpoints/{id}/rotate-token`, T014); the old token stops working immediately.
- **HTTPS-only destinations.** `http://` and every other scheme are rejected.
- **Pause holds deliveries.** A paused endpoint rejects new captures (FR-05). Captured events not yet delivered are not dispatched while it is paused and continue on resume. An attempt already in flight finishes. The worker-side enforcement belongs to T030–T034.
- **Delete is soft.**
  - `deleted_at` is set and the capture token stops working at once.
  - Pending deliveries are cancelled (worker-side, T030–T034).
  - The endpoint disappears from listings and reads (`404`).
  - Its events and attempts remain until a retention purge; retention periods are still TBD (NFR-10).
  - Deleted endpoints cannot be resumed, rotated, or updated.
- **Save-time destination validation** (syntactic only; ADR-008 keeps the real SSRF defence at the outbound connection, T040). A destination must be:
  - an absolute `https` URL of at most 2048 characters, with a host and no fragment;
  - free of userinfo (credentials in URLs leak into logs and UIs; provisional);
  - printable ASCII only: spaces, control characters (tab, CR, LF, NUL), DEL and non-ASCII are rejected (IDNs must be punycode; paths percent-encoded), because parsers disagree on them;
  - not an IP literal that is not globally routable unicast (`is_public_address`): IPv4/IPv6, multicast, IPv6 zone IDs, and any IPv4 address embedded in IPv6 (mapped, IPv4-compatible, 6to4, Teredo, NAT64 `64:ff9b::/96` and `64:ff9b:1::/48`);
  - not a host whose last label is numeric or hex (`127.1`, `0x7f.0.0.1`, `0177.0.0.1`): WHATWG and `inet_aton` treat these as IPv4 addresses, so only canonical dotted-quad literals are accepted;
  - not `localhost`/`*.localhost`, and not a single-label host (e.g. `postgres`, `redis`, which are Docker service names).

  The stored URL is re-serialised from the validated parts (scheme and host lowercased), so the string T040's client parses is exactly the one that was checked. DNS is not resolved at save time: resolution there cannot prevent rebinding. Resolved addresses are checked by the egress proxy, and only ports 443 and 8443 are accepted (ADR-026).
- **Delivery settings per endpoint:**
  - `max_attempts` (1–20) and `timeout_seconds` (1–30) are stored on the endpoint, defaulting from `DEFAULT_RETRY_LIMIT` / `DEFAULT_DELIVERY_TIMEOUT` (the settings are bounded to the same ranges);
  - at most 100 non-deleted endpoints per user (provisional; serialized with `lock_tenant()`);
  - the endpoint name is 1–100 printable characters (no control, format, line/paragraph separator, private-use, surrogate or unassigned code points; the same `DisplayName` rule as API keys) and the database requires non-blank names;
  - `EndpointService` validates the name, destination and settings itself (422 `INVALID_ENDPOINT_SETTINGS` / `INVALID_DESTINATION`), so callers that bypass the API schema cannot reach a database constraint error.
- **Data model:**
  - `webhook_endpoints` is `TenantOwned`, with `UNIQUE (id, user_id)` so events can use composite FKs (ADR-017);
  - no `is_active` column: state derives from `paused_at` / `deleted_at`;
  - outbound signing secrets: ADR-034.
- **Ingestion lookup:** `CaptureTokenLookup` is the named unscoped class (ADR-017, category 2). It resolves a token hash to a non-deleted endpoint, and the ingestion path (T020) decides on paused endpoints. Captures for a deactivated user are refused with `404` (decided in T020, ADR-020).  
**Reason:** FR-03/04/05, security.md (show secrets once; HTTPS by default; destination URLs are secret-bearing), and consistency with ADR-016's show-once/rotate model.

**T014 API semantics (implementation defaults, not product decisions):**
- Endpoint routes accept a session or an API key (ADR-016: keys have full access except key management). Later narrowed: destinations (ADR-033), signing secrets (ADR-034) and token rotation (ADR-035) need a session.
- `PATCH /endpoints/{id}` takes any non-empty subset of `name`, `destination_url`, `max_attempts`, `timeout_seconds`; `null` is rejected (no "reset to default"), and unknown fields are rejected. Input is validated before any lock is taken. Changes are applied under a row lock (`SELECT ... FOR NO KEY UPDATE`, refreshing any cached copy) so concurrent edits serialize and each audit diff starts from the previous writer's result. A request that changes nothing after normalisation returns `200`, leaves `updated_at` alone and records nothing. Editing a paused endpoint keeps it paused.
- `pause` and `resume` are idempotent: repeating one returns `200` with the current state and records no audit entry. Deleted endpoints return `404` (`ENDPOINT_NOT_FOUND`) for every operation, as do other tenants' endpoints.
- `POST /endpoints/{id}/rotate-token` issues a new token and returns the capture URL once; the old token stops resolving for every lookup that starts after the rotation commits. Rotation and delete are not idempotent (a second delete is `404`; each rotation issues a new token).
- **Requirement for T020:** a capture that resolved the old token (or a just-deleted endpoint) before a rotation or delete committed must not insert its event afterwards. The endpoint row lock is `FOR NO KEY UPDATE`, which does not conflict with the `KEY SHARE` lock an FK insert takes, so ingestion must re-read the endpoint `FOR SHARE` by token hash and `deleted_at IS NULL` in its own transaction (PostgreSQL re-checks the condition after waiting), with a test that interleaves rotation/delete and capture.
- The owner can read the endpoint's full `destination_url` (they set it and need it to edit); it is still never logged or written to audit records. Responses carry `Cache-Control: no-store`.
- No pagination: listings are bounded by the 100-endpoint limit.

### ADR-019: Audit records
**Decision (product owner confirmed the first three bullets, 2026-12-09):**
- **Lifetime:** `audit_logs` is an ordinary tenant-owned table: rows cascade when their user is deleted. Revisit with account deletion and retention periods (NFR-10).
- **Scope (T014):** endpoint `created`, `updated`, `deleted`, `paused`, `resumed`, `token_rotated`; API key `created`, `revoked`. Login, logout and failed logins: ADR-040. Replay: `event.replayed` (ADR-031).
- **Content:**
  - actor: `session` or `api_key`, with the key's ID and display prefix (never the key);
  - action, resource type and resource ID;
  - `details`: for updates, changed field names with old and new values for non-secret fields (`name`, `max_attempts`, `timeout_seconds`). For the destination, only that it changed and the new host: destination URLs can carry credentials in the path or query, so their values are never stored;
  - no client IP or user agent.
- **Consistency:** the audit row is written in the same transaction as the change, so a change is never committed without its record (and no-op requests record nothing).
- **Append-only:** after migrations, the application role loses `UPDATE`, `DELETE` and `TRUNCATE` on `audit_logs` (`migrations/privileges.py`). Cascades from `users` still run, because referential actions execute with the table owner's privileges.
- There is no read API yet; one is added with the dashboard's audit view.
- **Accepted limits (documented, not prevented):**
  - Append-only applies to `audit_logs` itself. The application role could still delete a user, which cascades that user's audit history (a consequence of the cascade decision above; it lost that right in ADR-051), and it can insert records with any timestamp or actor. Protecting history from a compromised application needs an external log sink (T061/T064).
  - `destination_host` is stored, so a secret placed in a hostname label would be kept; the owner chose host-level detail knowingly.
  - An API key revoked while one of its requests is in flight can complete that request; revocation applies to requests that authenticate afterwards.
  - The restriction is applied only when `MIGRATION_APP_ROLE` is set, which deployed environments require since ADR-045, and the Compose smoke test asserts the privileges.

**Reason:** FR-23, security.md ("audit endpoint changes, pause/resume, replay, and key revocation"), ADR-017 (tenant ownership), and the rule that secret-bearing data is never logged.

### ADR-020: Durable ingestion (capture, event and outbox)
**Decision (product owner confirmed the first four bullets, 2026-12-09):**
- **Scope:** T020 (capture) and T023 (event + outbox in one transaction) are one task, because a capture cannot be acknowledged until both commit (FR-09). Dedupe (T022), signature adapters (T021) and the dispatcher (T025) stay separate.
- **Deactivated owners:** captures for an endpoint whose owner is deactivated get `404 CAPTURE_NOT_FOUND`, identical to unknown, malformed, rotated and deleted tokens (consistent with ADR-016). Reactivation re-enables capture.
- **Paused endpoints:** `503 ENDPOINT_PAUSED` with `Retry-After: 60`. Most providers retry 5xx, so events sent during a short pause usually arrive after resume. A paused endpoint is distinguishable from an unknown one only to holders of its token.
- **Stored headers:** every received header except hop-by-hop and framing headers (`Connection` and the headers it names, `Keep-Alive`, `Proxy-Connection`, `TE`, `Trailer`, `Transfer-Encoding`, `Upgrade`, `Content-Length`, `Expect`), headers set by our proxy (`Host`, `Forwarded`, `X-Real-IP`, `X-Forwarded-*`), and credentials (`Authorization`, `Proxy-Authorization`, `Cookie`). Stored as a JSON array of `[name, value]` pairs: lowercase names, received order, duplicates kept, values decoded as Latin-1 so the bytes round-trip.
- **Not stored:** the request path, because it contains the capture token. The client IP is also not stored.
- **Query string:** stored verbatim (still percent-encoded) as `query_string TEXT`, which replaces the `path`/`query_params JSONB` columns in database.md. Only request-target characters are accepted (visible ASCII except `#`, else `400`), up to 8 KiB (`414`).
- **Limits (application level, in addition to Nginx):** body `MAX_REQUEST_SIZE` (declared length checked before reading; streamed bodies counted; `413`), header count `MAX_REQUEST_HEADER_COUNT` (100) and total header bytes `MAX_REQUEST_HEADER_BYTES` (32 KiB) over *all* received headers (`431`). A body that does not match its `Content-Length` gets `400`.
- **Order of work:** check the token format (no body read and no query when malformed), then read and bound the whole request, then open the transaction: lock the endpoint `FOR SHARE` (by token hash, `deleted_at IS NULL`, active owner) via `CaptureTokenLookup.lock_for_capture`, insert the event and one outbox record through tenant-scoped repositories, and commit. Return `202 {"event_id"}` only after the commit. No transaction is open while the body is read, and none spans network I/O. There is a single lookup: an unauthenticated well-formed token costs one body read (bounded by Nginx and `MAX_REQUEST_SIZE`) and one indexed query; rate limits come in T044.
- **Rotation, deletion and pause win:** `FOR SHARE` conflicts with the `FOR NO KEY UPDATE` that endpoint changes hold. If a change commits while a capture waits, PostgreSQL re-checks the row, and the capture gets `404` (rotate, delete) or `503` (pause) and inserts nothing. A capture already holding the lock finishes first. Tests interleave both orders. The owner's `is_active` is read without a lock: a capture concurrent with deactivation may still commit (accepted; deactivation has no API yet).
- **Bounded lock waits:** the ingestion transaction sets `lock_timeout = 2s`. A capture still waiting after that gets `503 ENDPOINT_BUSY` with `Retry-After: 5`, so a burst on one locked endpoint cannot hold pool connections for the whole statement timeout. Rejected captures (`404`/`503`) roll back at once rather than at dependency teardown. Overlapping `FOR SHARE` lockers could starve endpoint changes, so both wait in a fair queue first (ADR-056): a test rotates an endpoint under 8 concurrent capture loops and requires it to finish within 5 s (measured: about 0.2 s).
- **Behind Nginx:**
  - Nginx's correlation header is `X-WG-Request-ID`, and the `X-WG-` prefix is never stored. A provider's own `X-Request-ID` passes through unchanged.
  - Nginx drops the client's `Connection` header, so headers it nominates are removed only when the app is reached directly.
  - Header count and byte limits include the 5 headers Nginx adds.
  - Bodies over `client_max_body_size` and over-long header lines are rejected by Nginx itself, with Nginx's own (non-JSON) `413`/`400`.
- **Commit outcome unknown:** if the connection drops after `COMMIT` reaches the server, the provider gets `500` but the event exists. A retry then stores a duplicate. This is consistent with at-least-once delivery; dedupe is T022.
- **Stored as received, not yet protected:** credential-like headers outside the excluded names (e.g. `X-Api-Key`, signature headers), query strings and bodies are stored in plaintext. Decide what the dashboard shows and what delivery forwards before T03x/T05x; payload encryption is deferred (below).
- **Tenant:** `lock_for_capture` derives the `TenantContext` from the endpoint row (ADR-017 category 2; `capture.py` is on the guard's factory allowlist). The earlier unlocked `CaptureTokenLookup.resolve()` was removed, so no lookup path can skip the lock or the owner check. `webhook_events` and `outbox` are tenant-owned with composite FKs `(endpoint_id, user_id)` and `(event_id, user_id)`.
- **Outbox:** `outbox (id, user_id, event_id, created_at, published_at)` (CHECK `published_at >= created_at`), with a partial index on `created_at WHERE published_at IS NULL`. Claim and lease columns are added by the dispatcher (T025; implemented in ADR-024, which also replaces that index). There is no unique constraint on `event_id`, so replay can add records.
- **Event status:** `pending` only. Delivery states arrive with T030+ (a CHECK pinned to `EventStatus` by a test).
- **Redis is not involved:** ingestion succeeds while Redis is unavailable (tested). Publishing is the dispatcher's job.
- **Deferred:** payload encryption at rest and retention (FR-22, NFR-10, T045/T06x); rate limits (T044); dedupe columns (T022); signature verification (T021).

**Reason:** FR-05–FR-10, NFR-06, CLAUDE.md (no acknowledgement before event and outbox commit; exact raw bytes; PostgreSQL is authoritative), and ADR-018's requirement that rotation and deletion beat in-flight captures.

### ADR-021: Inbound signature adapters
**Decision (product owner confirmed the first two bullets, 2026-12-09):**
- **Launch providers:** Stripe, GitHub and Shopify. Each uses a different scheme, so the interface is tested against all three.
- **Scope of T021:** the adapters only, as a pure library (`app/modules/security/signatures`). Per-endpoint provider choice, encrypted secret storage (after T042), and enforcement at ingestion with a reject-or-flag policy come in T041.
- **Interface:** `get_verifier(SignatureProvider).verify(SignedRequest(body, headers), SigningSecret, now) -> SignatureOutcome`.
  - `headers` are the `[name, value]` pairs ingestion stores (ADR-020), looked up case-insensitively, so T041 can verify at capture time or later from a stored event.
  - `now` is injected; adapters do no I/O and no logging.
  - `SigningSecret` never shows its value in `repr`/`str`.
- **Outcomes:**
  - `verified`;
  - `missing`: the provider's signature header is absent;
  - `invalid`: malformed, ambiguous or not matching;
  - `expired`: genuine, but its signed timestamp is outside the tolerance. It is reported only after the signature matches, so it reveals nothing to a forger.
- **Strict parsing:**
  - **Repeated headers:** a repeated signature header is `invalid` even if one copy matches, because picking one copy would let a forged copy ride alongside a genuine one.
  - **Encodings:** hex must be exactly 64 digits (either case). Base64 must be standard, padded, 32 bytes, with no whitespace or URL-safe alphabet.
  - **Bounded work:** at most 8 Stripe `v1` signatures are checked, and all of them are compared (no early exit).
  - **Stricter than Stripe's own libraries:** any malformed or ambiguous Stripe element invalidates the whole header. This covers no `=`, a bad `v1` beside a valid one, a second `t`, `t`/`v1` keys with stray whitespace or case (e.g. merged duplicate headers), and a non-canonical `t`.
- **Schemes (checked against provider docs):**
  - **Stripe:** `t=…,v1=…`, HMAC-SHA256 over `"{t}." + body`, keyed with the secret string including its `whsec_` prefix. Any `v1` may match (secret rolling), and `v0` and other elements are ignored. Exactly one numeric `t` is required. The 300 s tolerance (Stripe's library default) is applied in both directions, so future timestamps beyond it are also rejected.
  - **GitHub:** `X-Hub-Signature-256: sha256=<hex>` over the raw body. The legacy SHA-1 `X-Hub-Signature` is never accepted.
  - **Shopify:** `X-Shopify-Hmac-Sha256: <base64>` over the raw body.
- **Contracts for T041:**
  - **Fail closed:** accept a capture only if `outcome.accepted` (`VERIFIED`). For an endpoint configured with a provider, `MISSING` and `EXPIRED` are failures like `INVALID`; otherwise leaving out the header, or replaying an old genuine request, would bypass verification. The finer outcomes are for display and audit.
  - **Unknown provider:** an unknown or unloadable provider value rejects the capture, never skips verification.
  - **Time:** `now` must be timezone-aware (a naive one raises `ValueError` before any work). To re-verify a stored event, pass its `received_at`, not the current time.
  - **Secret rotation:** with several active secrets, try each and accept if any returns `VERIFIED`. Record the best outcome (`VERIFIED` > `EXPIRED` > `INVALID` > `MISSING`).
  - **Configuration:** the registry holds module-level verifiers with the default 300 s tolerance. If the tolerance becomes configurable, build the registry from settings in T041.
  - **Exact input:** verify the same `CapturedRequest.headers` and body that are stored.
- **Never treat a signature string as an identity:** different strings can verify as the same signature (hex case, unused base64 bits). Dedupe and the UI must not key on it.
- **Secret handling:** `SigningSecret` is a slotted class with no equality. Its value cannot be pickled, read with `vars`, or shown by `repr`/`str`. T042 keeps decrypted values short-lived.
- **Stripe clock dependency:** future timestamps are rejected too, so our clock running more than the tolerance behind would turn genuine events into `EXPIRED`. Clock synchronisation is an operational requirement (deployment.md).
- **No replay window for GitHub and Shopify:** they sign no timestamp. Their delivery IDs (`X-GitHub-Delivery`, `X-Shopify-Webhook-Id`) are not signed, so deduplication on them (T022) gives idempotency, not replay protection. Anyone holding a genuine captured request can resend it with a new ID. If replay resistance is wanted, T022 may also key on a hash of (provider, body) within a retention window.
- **Tests:** reference values computed independently with `openssl` (the GitHub value is the one published in GitHub's docs), plus mutation checks on repeated-header handling, the tolerance and strict base64.

**Reason:** FR-19 and security.md (exact raw bytes, constant-time comparison, timestamp tolerance where the scheme supports it, provider-specific adapters), and the PRD's example providers.

### ADR-022: Deduplication
**Decision (product owner confirmed the first four bullets, 2026-12-09):**
- **Key source:** a per-endpoint setting, `dedupe_strategy`, `none` by default.
  - Presets: `stripe` reads the body's top-level JSON `id`; `github` reads `X-GitHub-Delivery`; `shopify` reads `X-Shopify-Webhook-Id`.
  - `header` reads a custom request header named by `dedupe_header` (e.g. `Idempotency-Key`).
  - Identical payloads are never duplicates by themselves (FR-08); there is no body-hash fallback.
- **No usable key:** the request is stored as a new event and marked `dedupe_outcome = missing`, never rejected. This covers a configured header that is absent, empty or repeated, and for `stripe` a body that is not a JSON object or has no non-empty string `id`.
- **Duplicates:** a duplicate gets `200 {"event_id": <original>, "duplicate": true}`. Nothing is stored and no delivery is scheduled. First captures now return `202 {"event_id", "duplicate": false}`.
- **Window:** a key is remembered for as long as its event exists. It is unique per endpoint via a partial unique index `(endpoint_id, dedupe_key) WHERE dedupe_key IS NOT NULL`, so retention (later) ends it naturally.
- **Concurrency:** the event is inserted with `INSERT … ON CONFLICT DO NOTHING`. A concurrent capture with the same key waits for the first to commit or roll back, so exactly one event and one outbox record are stored (tested with 10 parallel captures, and deterministically for the commit and rollback cases). The wait is bounded by the capture `lock_timeout` (2 s); past it the capture gets `503 ENDPOINT_BUSY`. The duplicate path then reads the original's id and rolls back. If that event has vanished in between, the capture also gets `503 ENDPOINT_BUSY` so the sender retries.
- **Order:** pause and unknown-token checks come first (`503`/`404`), then dedupe.
- **Key format:** keys are namespaced by source (`stripe:…`, `github:…`, `shopify:…`, `header:<name>:…`), so changing the strategy never matches keys taken from somewhere else. Values that are printable ASCII up to 200 characters are stored as received (case-sensitive, unnormalised). Anything else is stored as `<namespace>:sha256:<hex>`, including values that themselves start with `sha256:`, so a raw value can never equal a digest. Keys are at most 512 characters (CHECK).
- **Stored on the event:** `dedupe_key` (NULL unless keyed) and `dedupe_outcome` (`disabled`/`keyed`/`missing`), with CHECKs tying them together and pinning the enum.
- **Settings rules:**
  - `dedupe_header` is required with, and only allowed with, `header`.
  - It must be a valid field name of at most 64 characters, stored lowercase, and a header ingestion actually keeps. Credential, hop-by-hop, proxy and `X-WG-` headers are refused. So are headers that cannot identify one delivery: provider signature headers (keying on a body HMAC would make identical payloads duplicates, against FR-08 and ADR-021) and content/client headers such as `Content-Type`, `User-Agent`, `Accept*` and `Date` (every event after the first would be dropped).
  - In `PATCH`, the two fields change together: `dedupe_header` only alongside `dedupe_strategy`, and switching away from `header` clears it.
  - Changes are audited like other settings.
- **Stripe parsing:** the body is parsed read-only, the stored bytes are never rewritten, and nested `id`s are ignored. The body must be strict UTF-8 (no BOM, no UTF-16/32 guessing). Duplicate object keys anywhere, invalid encodings and nesting deep enough to hit the recursion limit all count as no key, so such payloads are never deduplicated. The body is bounded by `MAX_REQUEST_SIZE`; parsing (~60 ms per MiB in the worst case) runs in a worker thread so the event loop is not blocked, while the endpoint lock is held for that time.
- **Not replay protection:** delivery IDs from GitHub and Shopify, and custom headers, are not signed (ADR-021). Dedupe gives idempotency against provider retries, not protection against someone with the capture URL resending a request under a new ID.
- **Suppression risk, and the T041 contract:** until T041 verifies signatures, anyone holding the capture URL can claim a key first. A later genuine delivery with that ID is then acknowledged as a duplicate and dropped, and rotating the token does not release claimed keys. T041 must therefore:
  - verify before the key is claimed;
  - let only `VERIFIED` captures hold a `dedupe_key`. If unverified captures are stored flagged rather than rejected, they are stored with `dedupe_key = NULL` and their own outcome (e.g. `unverified`);
  - never answer `200 duplicate` (or reveal an `event_id`) to a request whose own signature fails.

  Even then, GitHub and Shopify delivery IDs and custom headers are outside the signature, so someone holding the URL and one genuine signed request can resend its body under a predicted ID. That residual risk is accepted for those presets; Stripe's `id` is inside the signed body. Owners will need a way to release a key or purge an event; this is recorded as an open question.
- **Accepted disclosure:** the duplicate response tells anyone holding the capture URL whether a key was seen, and returns that event's id. The id grants nothing: every event read is tenant-scoped. The owner chose this response shape.

**Reason:** FR-08, NFR-02, glossary ("Deduplication key"), testing.md ("duplicate inbound event does not create duplicate logical event"), and the open question in reconnaissance.md that blocked T022.

### ADR-023: Celery worker and Redis ACL users
**Decision (product owner confirmed per-service users, no remote control, a validate-and-log task, and accepting the Lua exception with mitigations, 2026-12-09):**
- **Worker:** Celery 5.7 (`celery[redis]`, kombu 5.7) in `app/workers/`. The `worker` Compose service runs `celery --quiet --app=app.workers.main:celery_app worker --pool=prefork` on the `deliveries` queue, with gossip, mingle and event heartbeats off. It uses the same image and hardening as the API: non-root, read-only rootfs, `cap_drop: ALL`. It sits on the `backend` network only: no internet egress (T031 adds the egress path), no `proxy`/`public` membership, no forwarded-header trust.
- **Messages carry identifiers only (FR-10):** `enqueue_delivery(app, event_id: UUID)` is the only producer API. It sends `args=[str(event_id)]`, no kwargs and `retry=False`, and raises when the broker is unreachable (tested: within seconds). `deliver_event` accepts exactly one canonical lowercase UUID. Anything else is logged as `invalid_task_payload` (counts only, never content) and acked, because retrying cannot fix it. Until T030 the task only logs `delivery_task_received`: no database access.
- **Serialization:** JSON only (`task_serializer`, `accept_content`, `result_accept_content`). Pickle messages are refused before deserialization (integration tripwire test). No result backend; `task_ignore_result`.
- **At-least-once settings:**
  - `task_acks_late`, `task_reject_on_worker_lost`, `worker_prefetch_multiplier=1`. (`worker_cancel_long_running_tasks_on_connection_loss` was on until ADR-028.)
  - Hard limit 120 s, soft limit 100 s, visibility timeout 600 s. The timeout must exceed the hard limit, or a running task would be handed to a second worker.
  - Kombu redelivers expired unacked messages on a scan roughly every `unacked_restore_interval` × `unacked_restore_throttle` (about 100 s by default), so recovery of a crashed worker's message takes up to about 12 minutes.
  - PostgreSQL claims (T030) and the sweeper (T035) remain the authoritative recovery path.
- **Key prefix:** kombu `global_keyprefix = "wg:celery:"`, so every broker key (queue, bindings, unacked index and mutex) is under one ACL pattern (tested by key snapshot).
- **No remote control, events or pub/sub:** `worker_enable_remote_control=False`, `worker_send_task_events=False`, `task_send_sent_event=False`. The worker user needs no channel permissions, and nobody holding a credential can issue `inspect`/`control` commands.
- **Health:** a consumer bootstep touches `/tmp/worker-heartbeat` every 10 s while the consumer is connected. The step stops on connection loss, and the worker reconnects after `CLIENT KILL` (tested). Compose's health check requires the file to be fresh within 30 s (`python -m app.workers.heartbeat`). Limits:
  - The timer runs on the consumer's event loop, so it does not show that prefork children are making progress.
  - `restart: unless-stopped` does not restart unhealthy containers; the check gates `up --wait`, smoke runs and orchestrators.
- **Logging:** a `setup_logging` receiver installs the app's JSON formatter (`worker_hijack_root_logger=False`, `worker_redirect_stdouts=False`, `--quiet` for the banner). Celery logs task `argsrepr`/`kwargsrepr` (which a broker writer controls), return values, exception text and, on decode errors, whole message bodies, both as format arguments and in an `extra={"data": ...}` dict. `CeleryLogSanitizer` (a handler filter for `celery.*`/`kombu.*`) drops `data`, keeps only `id`, `name`, `runtime`, `hostname`, `description` and `internal` from task contexts, and withholds the arguments of `WARNING`+ templates. Tested with a forged `argsrepr` through a real worker.
- **Redis ACL users** (`infrastructure/redis/acl.rules`, the single source used by Compose and by the integration tests via `ACL SETUSER`):
  - `default` is `off`.
  - `wg_api`: `+ping` (readiness), and counting under `wg:ratelimit:*` since ADR-033.
  - `wg_worker`: `~wg:celery:* +@all -@dangerous -@scripting +evalsha +script|load -scan -randomkey -dbsize -select -pubsub`. No channels. Key patterns do not limit enumeration commands, so those are denied explicitly. Kombu needs none of them with db 0 (tested).
  - The entrypoint (`infrastructure/redis/entrypoint.sh`) renders `user <name> reset on #<sha256> <rules>` into tmpfs (mode 0600):
    - passwords come from `WG_REDIS_<NAME>_PASSWORD`, are stored only as hashes, and never appear on argv;
    - user names must match `wg_[a-z]+`, and inline comments are rejected (a `#<hex>` token would be read as a password hash);
    - a missing password fails startup.
  - Deployed settings reject a `REDIS_URL` without a username and password, or with `default`.
- **Lua exception (deviation from "no scripting"):** kombu's `restore_visible` takes a `redis-py` `Lock`, whose release runs Lua through `EVALSHA` (after `SCRIPT LOAD`). Without these commands the worker crashes at startup on an empty broker (regression test). Redis 7 applies the user's ACL to commands run inside scripts, so scripts stay within `wg:celery:*` and denied commands stay denied. Residual risk, accepted: whoever holds the worker credential can run arbitrary Lua.
  - A busy-loop script blocks Redis, and nobody can send `SCRIPT KILL`, so recovery is a restart. Redis is transport only (ADR-002), so a restart loses queued messages, which the outbox and sweeper recover.
  - Loaded scripts are never evicted (`SCRIPT FLUSH` is denied), but they count against `maxmemory`.
  - Mitigations: the image is pinned by digest (Redis 7.4.12); Redis runs as uid 999 with `cap_drop: ALL`; `maxmemory 64mb` (`WG_REDIS_MAXMEMORY`) under a 128 MiB container limit, with `noeviction`, so writes past the cap fail with OOM instead of evicting broker keys.
  - Rejected alternative: a custom kombu transport whose lock releases with `WATCH`/`MULTI`. It drops scripting entirely, but subclasses kombu internals.
- **Follow-ups:**
  - **T025 (done, ADR-024):** add a `wg_dispatcher` user (name `wg_[a-z]+`) with only what publishing needs (e.g. `PING`, `SMEMBERS`/`SADD` on the binding key, `LPUSH` on the queue; consider Redis 7 selectors), with a negative ACL test like the worker's. Treat "published" as "handed off": a Redis restart or OOM loses or refuses messages. Publish outside the outbox-claim transaction or under a lease, so a broker stall cannot hold row locks. Expect duplicate enqueues after a crash between publish and mark-published. A publisher must declare the queue (Celery's `send_task` does): kombu's Redis transport silently drops messages for an exchange with no binding yet. (Corrected in ADR-024: this applies only to named exchanges; the dispatcher publishes through the anonymous exchange without declaring.) Never use `countdown`/`eta`, because delays past the visibility timeout cause duplicate delivery; PostgreSQL owns scheduling (ADR-005).
  - **T030:** treat a message only as a hint (the worker credential can push forged IDs). Load tenant, endpoint and state from PostgreSQL and claim atomically. Bound attempts per event, so a poison event that kills prefork children (`task_reject_on_worker_lost`) cannot redeliver forever.
  - **T031:** give the worker a third internal network that holds only the egress proxy, and keep the proxy off `backend`. The proxy denylist must include the backend and proxy subnets, `127.0.0.11`, and the Redis/PostgreSQL addresses. Before then, give the worker an env without `SECRET_KEY`; `Settings` currently requires it in deployed environments.
  - **T035:** re-enqueue events still unclaimed after a deadline (covers Redis restarts and lost messages).
  - **T044:** add rate-limit permissions to `wg_api` only.
  - **T064:** file-based secrets for the Redis passwords.

**Reason:** FR-10, ADR-002 (Redis transport only), ADR-010 (sync worker), ADR-013 (worker egress constraint, least privilege), CLAUDE.md (at-least-once, no unrestricted payload logging), T024 implementation findings and security/code review (2026-12-09).

### ADR-024: Outbox dispatcher
**Decision (product owner confirmed its own polling process, retry forever with backoff, keeping published records and a measured Redis user; and, after review, a dedicated database role, health tied to the database loop, and shrinking the Redis user to a no-declare publish, 2026-12-09):**
- **Process:** `python -m app.workers.dispatcher` runs as its own Compose service, `dispatcher`.
  - Hardening matches the worker: non-root, read-only rootfs, `cap_drop: ALL`, `backend` network only, no egress, no forwarded-header trust.
  - It polls PostgreSQL. After an empty or partial batch it waits 1 s (`POLL_INTERVAL_SECONDS`); after a full one it starts the next pass at once.
  - Several dispatchers can run at once (tested with four).
  - It is an unscoped system process (ADR-017 category 3). The tenant code guard allows `OutboxClaimer` in `app/modules/outbox/claims.py` to touch `OutboxRecord` only. The guard is keyed by module, class and models, and now also catches `select(Model.column)`.
- **Database role** `WG_DISPATCHER_DB_USER` (default `webhookguard_dispatcher`):
  - `01-roles.sh` creates it with `CONNECT` and schema `USAGE` only, and no default privileges.
  - After every upgrade, the migration job (`MIGRATION_DISPATCHER_ROLE`, `migrations/privileges.py`) grants `SELECT (id, event_id, created_at, available_at, published_at, claim_token, publish_attempts)` and `UPDATE (available_at, published_at, claim_token, publish_attempts, last_publish_error)` on `outbox`.
  - The role cannot read event bodies, endpoints, users or `outbox.user_id`, and cannot insert, delete or truncate. A real dispatch pass runs as this role in a migration test; the smoke test checks the denials.
  - Existing data volumes need the role created by hand (or `down -v`), like the other roles.
- **Claim columns** (migration `0008`):
  - `available_at`: when the record may next be claimed. It is creation time (from the database clock: `statement_timestamp()` at ingestion, so API clock skew cannot delay dispatch), then claim time plus the lease, or failure time plus the backoff.
  - `claim_token`.
  - `publish_attempts`: server default 0.
  - `last_publish_error`: the exception type name only, never the message.
  - CHECKs: `publish_attempts >= 0`, and `published_at IS NULL OR claim_token IS NULL`.
  - Index: `ix_outbox_unpublished_available_at (available_at, id) WHERE published_at IS NULL` replaces `ix_outbox_unpublished_created_at`.
  - Backfill: `available_at = created_at` for existing rows (tested).
- **Claim:** a single statement.
  - A CTE picks due records (`published_at IS NULL AND available_at <= now`), ordered by `(available_at, id)`, `LIMIT 100`, `FOR UPDATE SKIP LOCKED`.
  - The update sets `available_at = now + lease` and a fresh `claim_token`.
  - The claim commits before any publish, so no row lock is held across broker I/O.
  - `mark_published`, `record_failure` and `release` all match on `id` and `claim_token`, so a dispatcher that lost its claim changes nothing (tested). A published record never holds a token (enforced by the CHECK), so a token match also excludes published records.
  - All times come from the database clock.
- **Lease, 120 s:**
  - A dispatcher stops starting publishes once half the lease has passed (monotonic clock) or a stop is requested, and releases the rest of the batch for immediate re-claim.
  - The other half must cover the slowest publish that can still succeed: `PUBLISH_ROUND_TRIPS_BOUND` (10) × the 5 s broker socket timeout = 50 s. A unit test pins `LEASE × (1 − fraction) ≥ SLOWEST_PUBLISH`.
  - A crashed dispatcher's records are re-published after at most 120 s.
- **Publish and mark:**
  - Each event ID goes out through `enqueue_delivery` (ADR-023: ID only, `retry=False`), then is marked published in its own short transaction.
  - If the mark fails with a database error, the dispatcher logs `outbox_mark_failed` and releases the rest of the batch on a best-effort basis. The record itself stays claimed and is published again after the lease.
  - If the mark finds the claim lost (the lease ran out and another dispatcher took the record), it logs `outbox_claim_lost` and does not count the record.
- **At-least-once:** a crash between publish and mark publishes the record again after the lease (tested). Duplicate messages are expected, and T030's PostgreSQL claim makes handling them idempotent. "Published" means handed to Redis, which keeps no data across restarts; T035's sweeper re-enqueues events that stay unclaimed.
- **Failures:**
  - A failed publish (any `Exception`) increments `publish_attempts`, stores the exception type, and delays the record by `publish_backoff(attempts)`: 1 s doubling, ±20 % jitter, capped at 60 s. The rest of the batch gets the same delay.
  - The process also backs off: after consecutive failed passes it waits `publish_backoff(failed_passes)`, and the count resets after a pass that publishes something. Otherwise records captured during an outage are due at once and would probe the broker every second.
  - Publishing is retried forever; outbox records never reach a dead state.
  - Database errors end the pass, and the loop waits 1 s doubling to 30 s (the exponent is bounded, so a long outage cannot overflow).
  - Any other exception is logged as `outbox_dispatcher_crashed` through the JSON formatter (no exception message in deployed environments) and exits 1. Compose then restarts the process.
- **Health (product owner: tied to the database loop):**
  - The dispatcher touches `/tmp/dispatcher-heartbeat` after every settled record and after every pass in which the database answered, including passes whose publish failed.
  - Compose requires the heartbeat within `HEARTBEAT_MAX_AGE` (120 s ≥ 60 s maximum backoff + 50 s slowest publish; pinned to the Compose file by a unit test).
  - A broker outage or a wrong Redis password does not make the dispatcher unhealthy. Restarting it would not help. These problems show up in `outbox_publish_failed` logs and rising `publish_attempts`, and in metrics and alerts (ADR-042).
- **Shutdown:** `SIGTERM`/`SIGINT` set a stop event from a helper thread, because `Event.set()` inside a signal handler can deadlock against `Event.wait()`. The current publish finishes, unpublished claimed records are released, and the engine is disposed.
- **Logs:**
  - `outbox_published` (count);
  - `outbox_publish_failed` (outbox and event IDs, attempts, error type, retry delay, number held back);
  - `outbox_mark_failed`, `outbox_claim_lost`, `outbox_dispatch_error`, `outbox_dispatcher_crashed`.
  - Never exception messages, payloads, URLs or credentials. Tested with a distinctive broker password.
- **Redis user `wg_dispatcher`:** `%W~wg:celery:deliveries +ping +lpush`.
  - The publisher passes `declare=[]`. Celery sends a direct-queue task through the anonymous exchange, and kombu then `LPUSH`es straight to the queue key without reading any binding. The worker declares the queue when it consumes.
  - Measured with `MONITOR`, a publish is `HELLO`, `CLIENT SETINFO`, `PING`, `LPUSH`.
  - The first measurement included the declaration (`SADD` on the two binding sets, `LLEN`, `MULTI`/`EXEC`). It was replaced after review.
  - The user cannot read, pop, count, move or delete messages, write any other key, run scripts, enumerate keys or use pub/sub (integration and smoke tests).
  - Tests cover a message published before any worker has run (no binding in Redis; consumed later) and a Redis restart between publishes.
  - This corrects ADR-023's T025 note: kombu drops messages only for a *named* exchange with no binding, which this producer never uses.
  - Residual risk: a leaked dispatcher credential can push forged IDs and fill Redis up to `maxmemory`. T030 treats messages as hints.
- **Rejected:**
  - publishing inside the claim transaction (ADR-023);
  - `LISTEN/NOTIFY` wake-ups (polling is enough for now);
  - Celery `countdown`/`eta` for backoff (PostgreSQL owns scheduling, ADR-005);
  - giving up after N attempts (a stuck backlog is visible, a lost event is not);
  - an unhealthy status during broker outages (product owner).
- **Follow-ups:**
  - **T030:**
    - load the event and its tenant from PostgreSQL, never from the message;
    - ignore unknown or terminal IDs, with a test for forged and replayed IDs;
    - give the worker its own database role the same way.
  - **T031:** an environment for the dispatcher without `SECRET_KEY`, which it never uses but `Settings` requires in deployed environments.
  - **T035:** re-enqueue events that were published but never claimed.
  - **T044:** per-tenant fairness. Done: tenants take turns, with a limit each (ADR-029). This changes the claim, the indexes and the role's grants described above.
  - **T060 (done, ADR-042):** metrics for pending outbox, its oldest record, publish failures and lost claims.
  - **T065:** outbox retention.

**Reason:** FR-09, FR-10, ADR-002, ADR-005, ADR-017, ADR-020, the ADR-023 follow-ups, CLAUDE.md (PostgreSQL authoritative, atomic claims with leases, at-least-once, least privilege), and the T025 security and code reviews (2026-12-09: code 2 HIGH, 7 MEDIUM; security 2 MEDIUM; all addressed or tracked above).

### ADR-025: Delivery states and atomic claims
**Decision (product owner confirmed the `cancelled` state and counting crashed claims, 2026-12-26):**
- **States:** `pending`, `processing`, `retry_scheduled`, `delivered`, `dead`, `cancelled`. Allowed transitions are one table in `app/modules/events/states.py`. The last three are terminal within a generation.
- **Deleted endpoint:** its undelivered events become `cancelled`, separate from `dead`, so dead-letter counts show real failures. This happens when a claim meets the event, not at deletion. A live attempt is not interrupted (ADR-018).
- **Generation:** `webhook_events.current_generation` (from 1). Attempts are counted per generation; a replay starts a new one (ADR-031).
- **Crashed claims count:** `attempt_count` rises when the claim commits, before any work. An event that keeps killing its workers therefore ends up `dead` once it is claimed again after its last lease. The cost is that a crash before sending also uses an attempt.
- **Claim** (`DeliveryClaimer`, `app/modules/delivery/claims.py`, ADR-017 category 3):
  - A message is only a hint. Tenant, endpoint and state come from PostgreSQL.
  - It locks the event row with `FOR NO KEY UPDATE SKIP LOCKED`, so a racing worker never waits.
  - It checks, in order: unknown or locked; terminal; lease still live; endpoint deleted (`cancelled`); endpoint paused (unchanged); not due; attempts used up (`dead`). Otherwise it moves to `processing`.
  - The endpoint is read without a lock: `FOR SHARE` would need UPDATE rights on endpoints, and an attempt that races a pause or delete counts as already in flight (ADR-018).
  - Later writes match the claim token and generation, so a worker that lost its lease changes nothing. All times come from the database clock.
- **Lease, 180 s:** longer than the 120 s task hard limit (pinned by a unit test).
- **Nothing is sent yet:** until T032 the worker releases each claim at once, which refunds the attempt and leaves the event `pending`. `release` must never be used once a request may have been sent.
- **Database constraints:** a claim token and lease exist if and only if the event is `processing`; `next_attempt_at` if and only if it is `retry_scheduled`.
- **Migration `0009`:** the downgrade refuses to run if any event has delivery history the old schema cannot represent.
- **Database role** `WG_WORKER_DB_USER`, granted by `MIGRATION_WORKER_ROLE` like the dispatcher's (ADR-024). It reads event identity and state plus endpoint `max_attempts`, `paused_at` and `deleted_at`, and updates event state only. It cannot read bodies, headers, destinations, token hashes or users. Each migration replaces the grants, so access cannot accumulate.
- **Startup check:** the worker runs the claim's statements against no row before consuming, and exits if the login, schema or a grant is wrong. Otherwise it would consume and drop every message while looking healthy.
- **Celery tasks are not shared between apps** (`shared=False`). By default a second app in the same process silently runs the first app's task.

**Accepted limits until the sweeper (T035):** a consumed message is not re-queued, so these events wait for T035:
  - released events, i.e. every event captured before T032;
  - events refused because the endpoint is paused;
  - events whose claim hit a database error;
  - events whose worker crashed or hit the hard limit: Celery redelivers at once, the lease is still live, and the message is dropped.

  T035 must therefore ship before, or together with, real delivery (T032).

**Reason:** FR-14, FR-17, ADR-003, ADR-005, ADR-006, ADR-007, ADR-018, the ADR-023/ADR-024 follow-ups, and the T030 security and code reviews.

### ADR-026: Outbound transport and egress proxy
**Decision (product owner confirmed Smokescreen, ports 443 and 8443 only, and holding events of deactivated accounts, 2026-12-26):**
- **Egress proxy:** Stripe's Smokescreen v1.0.1 (MIT), pinned by digest, as the `egress-proxy` Compose service. It resolves each destination, refuses non-public addresses and connects to the address it checked, so a changing DNS answer cannot redirect a request. HTTPX cannot do this through a proxy: the name it sends in `CONNECT` is also the name it checks in the certificate.
  - Policy: `infrastructure/egress/smokescreen.yaml`. Smokescreen already refuses loopback, private, link-local, shared (CGNAT) and multicast addresses and IPv6 forms that embed IPv4. Testing showed that it lets other special-purpose ranges through (for example `198.18.0.0/15`, `240.0.0.0/4`, `fec0::/10`), so the policy denies them.
  - An integration test runs the pinned image with this file against 40 non-public addresses and names. Run it on every image update.
  - The image has no shell or health command, so the service has no health check.
- **Networks:** `delivery` (internal) holds the worker and the proxy; `egress` holds only the proxy. The worker is on `backend` and `delivery`, neither of which reaches the internet. The proxy is never on `backend`.
- **Transport** (`OutboundTransport`, `app/modules/delivery/transport.py`):
  - It validates the stored URL again before each request, so endpoints saved under older rules are refused.
  - One deadline covers the whole exchange. HTTPX timeouts apply per read, so a destination sending one byte at a time could hold a worker indefinitely. `asyncio.run` is used only for this deadline; the interface is synchronous (ADR-010). A stalled lookup of the proxy's own name is the one step it cannot cut short.
  - Certificates and host names are always checked. Proxy environment variables are ignored, so `NO_PROXY` cannot bypass the proxy.
  - Redirects are never followed; a 3xx is returned like any other response. It uses HTTPX's transport rather than its client, because the client parses `Location` even when not following it, and a malformed one lost the response.
  - Response bodies are read up to 64 KiB and never decompressed. T032 decides how much to store.
  - Headers that describe the connection (`Host`, `Content-Length`, hop-by-hop, `Proxy-*`) are never taken from the captured event.
  - Failures have a kind and no other detail: `blocked`, `timeout`, `connection`, `tls`, `protocol`, `proxy_unavailable`. The last is our fault, not the destination's; it is chosen by whether the tunnel had opened.
- **Ports:** 443 and 8443, checked on save (`422`) and before each request. The proxy has no port rule.
- **Final dot:** `https://example.com./` is stored as `https://example.com/`. Certificates never contain the dot, so such destinations always failed TLS.
- **Deactivated accounts:** a claim returns `account_inactive` and changes nothing, so no attempt is used and the event waits for reactivation. A deleted endpoint is still cancelled first. The worker role gains `SELECT (id, is_active)` on `users`.
- **`SECRET_KEY`:** only the API requires it and receives it. `WorkerSettings` and `DispatcherSettings` list what each process needs; the worker needs `EGRESS_PROXY_URL` when deployed.
- **HTTPX** moves from a development to a runtime dependency (already the documented choice).

**Accepted limits:**
- A compromised worker could use the proxy to reach any public host on any port, though no internal address. Production needs a firewall that limits the `egress` network to TCP 443/8443 and DNS (T064).
- The host's own public IP address counts as public. Services on it must not trust requests because they come from the proxy.
- Endpoints saved earlier with another port keep their URL until edited; their requests will be refused as `blocked`.
- A held event is not re-queued when the account is reactivated. The sweeper (T035) must pick it up.

**Reason:** ADR-008, ADR-010, ADR-013, ADR-018, NFR-04, docs/security.md, and the T031 security and code reviews.

### ADR-027: Sweeper: recovery through the outbox
**Context:** A queue message can be lost (Redis keeps nothing across a restart) or used up without a delivery: its worker crashed, its endpoint was paused, or its account was inactive. Retries (T033) also need something to queue them when they become due.

**Decision (product owner approved the three partial indexes of migration `0010`, 2026-12-26):**
- **A separate process** (`python -m app.workers.sweeper`) looks for stalled events every 5 s and adds an outbox record for up to 200 of them. The dispatcher sends it, and the worker decides through `DeliveryClaimer`. The sweeper never changes an event and never uses Redis, so there is still one path into `processing` (ADR-006), and a needless message is harmless.
- **Stalled** means all of the following:
  - the event is `pending`, `retry_scheduled` and due, or `processing` with an expired lease;
  - it is not held by a paused endpoint or an inactive account. Events of deleted endpoints are included, so that the claim cancels them;
  - no message is on its way: no unpublished outbox record, and none published recently since the event became due.
- **Resend interval:** 5 minutes, doubling with each message sent since the event became due, up to 1 hour. A fixed interval would keep adding duplicates to a queue that is only slow, until Redis (64 MB) was full and publishing stopped for everyone.
- **Tenants take turns** in each batch, and a tenant's due retries and expired leases go before its pending events. One tenant's backlog therefore cannot hold up the others.
- **Pending events are looked up per claimable endpoint,** so a paused endpoint's backlog is not read at all. With 50,000 held and 120,000 delivered events, a sweep that queues 200 takes about 50 ms on a development machine.
- **Parallel sweepers** are safe: a transaction-level advisory lock lets one work at a time.
- **Own database role** (`WG_SWEEPER_DB_USER`): reads state columns only and inserts outbox records. It cannot update or delete anything, or read payloads, headers or destinations.
- **No lease renewal.** The lease (180 s) is longer than the task's hard time limit (120 s), so a live worker cannot outlast its lease. Reconsider if the limit ever has to grow.

**Accepted limits:**
- At most 40 events a second are queued again, over all tenants. Enough for retries with the default workers (ADR-030).
- After a pause or deactivation ends, an event waits out the rest of its current interval, at most 1 hour and usually 5 minutes or less.
- Purging outbox records (T065) shortens the interval again. That is harmless.
- `outbox` rows accumulate until T065.
- Due retries of paused endpoints are still read on each sweep.
- The sweeper's role could set `created_at` and `available_at` on the records it inserts. Closed by ADR-028.

**Reason:** ADR-002, ADR-006, ADR-023, ADR-024, ADR-025, ADR-026, FR-18, and the T035 security and code reviews.

### ADR-028: Sending and delivery attempts
**Decision (product owner confirmed the schema, what is forwarded, the header names and the temporary retry rule, 2026-12-26):**
- **Sequence:** claim the event, record the attempt and load the payload in one transaction; send with no transaction open; record the outcome in a second transaction. If the worker stops in between, the lease runs out and the event is sent again (at-least-once, ADR-005).
- **What is sent:** a `POST` with the exact captured body to the endpoint's destination.
  - Every stored header is forwarded, provider signatures and custom headers such as `X-Api-Key` included. Credentials and connection headers were never stored (ADR-020).
  - The captured query string follows the destination URL's own query. The URL is validated first, without it, so the captured query cannot affect the host or port.
  - `X-WebhookGuard-Event-Id` is the same for every attempt, so receivers can ignore duplicates. `X-WebhookGuard-Attempt` is the attempt number. Captured headers starting with `X-WebhookGuard-` are dropped, so a provider cannot forge ours.
- **Success** is any 2xx (FR-12). Everything else fails, redirects included. The status counts as soon as it arrives: a body that stalls or breaks off changes nothing, because the destination has already answered.
- **No loops:** an event that WebhookGuard itself sent (it carries `X-WebhookGuard-Event-Id`) is captured but never forwarded; its attempts fail with `loop_detected`. Otherwise a destination that is a capture URL would create events for ever. This also means that two WebhookGuard endpoints cannot be chained.
- **Header names** are compared with `_` and `-` treated alike, on capture and on sending, because CGI-style receivers cannot tell them apart.
- **Interruptions:** the worker gets 130 s to stop, and a lost Redis connection no longer cancels running tasks (this changes ADR-023; the claim refuses the redelivered message). A known outcome is saved with up to three tries.
- **After a failure** the event is retried until the endpoint's `max_attempts`; then it is `dead`. The first version waited a fixed 5 minutes; ADR-030 replaced that.
- **`delivery_attempts`:** one row per attempt, unique on `(event_id, generation, attempt_number)`, written when the claim is made, so a crash leaves a trace.
  - `started`, then `succeeded` or `failed`; an outcome is final.
  - `lost`: the worker stopped first. The destination may have received the request.
  - `not_sent`: our own egress proxy was unavailable, so nothing was sent. The customer keeps the attempt: it is refunded, retried 5 minutes later, and the next claim uses the number and the row again. Logged at ERROR.
- **What is kept of an answer:** status, duration, the first 4 KiB of the body as text, and up to 50 headers or 8 KiB of them. Never cookies or credentials. It is untrusted text and must be escaped when shown.
- **On the event:** `delivered_at` (set if and only if `delivered`) and `last_error` (`http_503`, `timeout`, `worker_lost`, …; cleared by a success).
- **No `error_message` column,** which database.md had planned: the transport deliberately gives no details (ADR-026), so it would always be empty.
- **Worker role:** may now read bodies, headers, query strings, destinations and timeouts, and add and complete attempts. It cannot delete attempts, read stored responses, or read token hashes, dedupe keys or accounts.
- **Outbox times** have database defaults, and the sweeper's role can no longer set them. This closes the limit recorded in ADR-027.
- **API role:** may only read `delivery_attempts`.
- **Migration `0011`:** the downgrade refuses to run once attempts exist.

**Accepted limits:**
- **Slow destinations can delay everyone.** Workers are shared (2 by default) and a request may take 30 s, so a few events to a destination that never answers hold up all other deliveries. Closed by the limit per customer (ADR-029).
- If the outcome cannot be saved (a database outage of several seconds just after sending), the event is sent again once the lease expires, or becomes `dead` after its last attempt, even if the destination had accepted it.
- A proxy that accepts connections but never answers looks like a slow destination, so it uses attempts. A proxy `5xx` other than 502 and 504 uses none, without limit; it is logged at ERROR each time.
- Destinations given as IPv6 addresses are always `blocked`: the HTTP library sends them to the proxy malformed. Names with IPv6 addresses work.
- A sender can repeat a parameter of the destination URL in the captured query. Destinations should not trust query parameters set there.
- A destination may echo what it was sent, so stored answers can contain forwarded secrets. Treat both response columns as sensitive (T043, T065).
- The worker's role could rewrite outcomes; only the code makes them final.
- Retention of attempts is part of T065.

**Reason:** FR-11, FR-12, FR-14, NFR-02, ADR-005, ADR-017, ADR-020, ADR-025, ADR-026, ADR-027, and the T032 security and code reviews.

### ADR-029: Limit on each customer's deliveries in progress
**Decision (product owner asked for the limit before T033, and approved two outbox indexes, more read access for the dispatcher and a default of 1, 2026-12-26):**
- **Rule:** a customer (tenant) may have at most `TENANT_DELIVERY_LIMIT` deliveries in progress, 1 by default. There are 2 workers by default, so one customer's slow destinations cannot occupy both. This closes the open risk in ADR-028.
- **Where:** in the dispatcher's claim (`OutboxClaimer`, ADR-024), and checked again when a worker claims (`DeliveryClaimer`, ADR-025). Events over the limit stay unpublished in PostgreSQL and are sent as soon as a delivery ends. Customers take turns, each with its oldest record first, so the claim is no longer global FIFO (the T044 follow-up in ADR-024).
- **In progress** means, counting each event once:
  - `processing` with a live lease;
  - its outbox record is claimed by a dispatcher and not yet published;
  - its message was sent in the last minute and no attempt has used it. Events of paused endpoints and deactivated accounts do not count: workers turn them away without a trace.
- **Lost messages:** after 1 minute (`QUEUED_FOR`) a message no longer holds the customer's place. The sweeper sends the event again after 5 minutes (`RESEND_AFTER`, ADR-027).
- **The worker's check** is what guarantees the limit: it counts the customer's live leases under an advisory lock per customer, and refuses with `tenant_busy`. The dispatcher alone cannot guarantee it: messages may wait in the queue longer than a minute, or a customer may pause an endpoint, let its messages pile up while all workers are busy, and resume it (found in the security review). The worker and the dispatcher must have the same setting.
- **Several dispatchers:** a transaction-level advisory lock makes claims take turns. Two that counted at the same time could exceed the limit together. The lock is released before anything is published.
- **Polling:** while due records are held back, the dispatcher looks again after 50 ms (`LIMITED_POLL_INTERVAL_SECONDS`) instead of 1 s, because it only learns by looking that a delivery has ended.
- **Indexes** (migration `0012`): `ix_outbox_waiting_by_tenant (user_id, available_at, id) WHERE published_at IS NULL` and `ix_outbox_published_by_tenant (user_id, published_at) WHERE published_at IS NOT NULL`.
  - Measured with 600,000 records, 200 customers and one backlog of 100,000: a draft of the lookup took 7.7 s without them and 3 ms with them. The final claim takes about 46 ms, or 29 ms when every customer is at the limit, after a minute of about 200 deliveries a second. The cost grows with the deliveries of the last minute, far beyond what 2 workers can do.
  - The query is written so that PostgreSQL does not choose the older indexes on `available_at` or `user_id` alone, which would read other customers' backlogs or the history. A test checks the plan on small tables; two of the wrong choices appeared only at full size, so measure again after changing the query.
  - `ix_outbox_unpublished_available_at` stays: it answers whether any record is due.
- **Database role:** the dispatcher can now also read `outbox.user_id`, event IDs and delivery state, endpoint `paused_at` and account `is_active`. It still cannot read payloads, headers, destinations or emails, and still writes only to `outbox`.

**Limits:**
- With the default, a customer's events are delivered one at a time, even when other workers are idle. Raise the limit together with the number of workers.
- A lost message (a Redis restart, or a database error while a worker claims), or one that was turned away just before its endpoint was resumed, can hold a customer's place for up to 1 minute.
- An event the worker refuses waits for the sweeper, 5 minutes or more. This happens only when messages wait in Redis for more than a minute, after a pause and resume, or when Redis took a message but its reply was lost.
- Any database login can take the advisory locks and so stop the dispatcher or the workers. Customers cannot reach them.
- Events of a paused endpoint that were already waiting are sent one per pass, ahead of the customer's newer events.
- Several accounts can still occupy all workers together. The limit per destination host (ADR-033) stops this only when they share a host.

**Rejected:**
- refusing only in the worker: a normal burst would wait 5 minutes or more for the sweeper;
- one queue or worker pool per customer: Redis would hold the backlog, and PostgreSQL owns scheduling (ADR-005).

**Reason:** ADR-005, ADR-024, ADR-028, and fair use of shared workers before the service is open to untrusted users.

### ADR-030: Retry schedule
**Decision (product owner: only `410 Gone` and blocked destinations stop at once, everything else, `404` included, keeps retrying with growing delays, 2026-12-26). The product owner confirmed the times and raised the default from 8 attempts to 12.**
- **Permanent failures:** `410 Gone`, and `blocked` (our URL check or the egress proxy's `407` refuses the destination). The event becomes `dead` after that attempt, whatever `max_attempts` allows, and this is logged at WARNING. Any other `4xx` from the proxy but 429 now counts as `connection` and is retried: a wrong `EGRESS_PROXY_URL` could answer that way to every event (found in the code review; this changes ADR-026).
- **Everything else is retried** until `max_attempts`, then the event is `dead`. A wrong path, an expired credential or a receiver bug can still be corrected.
- **Backoff with full jitter** (FR-13): a random wait of up to 1 minute after the first attempt, and never less than 5 seconds. Without that minimum, the dispatcher could mark the last message sent after the event was due again, and the retry would wait 5 minutes. The longest wait doubles with each attempt, up to 6 hours. With the default 12 attempts, the 11 waits add up to about 10 hours on average and 20.5 hours at most.
- **`Retry-After`** on any failed answer, as seconds or a date (RFC 9110): the event waits at least that long, but at most 6 hours. It never shortens the backoff. Invalid values are ignored.
- **When our own egress proxy is unavailable,** the attempt is refunded and the event waits a fixed 5 minutes, as before.
- **Where:** `app/modules/delivery/retries.py`, pure functions. The due time is stored in PostgreSQL (`next_attempt_at`, from the database clock) and the sweeper queues the event when it comes (ADR-027).
- **The sweeper's 40 events a second are enough:** a worker process that needs 100 ms per delivery completes at most 10 a second, so the 2 default workers cannot keep up with 40. Raise its `BATCH_SIZE` when more than about 4 such processes run. A retry starts up to 5 s after it is due (the sweeper's poll interval).

**Limits:**
- A `dead` event is sent again only by a manual replay (ADR-031). After a mistake in the egress policy, every blocked event has to be replayed.
- An event that WebhookGuard sent itself (`loop_detected`, ADR-028) also uses all its attempts before it is `dead`. Nothing is sent, so this only delays the result.
- All events of an endpoint that is down are retried separately. There is no circuit breaker.

**Rejected:** treating every 4xx as permanent (product owner).

**Reason:** FR-13, ADR-005, ADR-027, ADR-028.

### ADR-031: Replay
**Decision (product owner approved the design, 2026-12-26):** `POST /api/v1/events/{id}/replay` delivers a finished event again as its next generation (ADR-007). It accepts a session or an API key.
- **Which events:** `delivered` and `dead`. Any unfinished event gets `409 EVENT_IN_PROGRESS`, so a double click cannot send twice while the first replay runs. An event of a deleted endpoint gets `409 ENDPOINT_DELETED`; `cancelled` events are always in this group. Unknown and foreign events get the same `404`.
- **One transaction:** lock the event row as a worker's claim does, start the next generation (`pending`, no attempts, `delivered_at` and `last_error` cleared), replace the event's outbox records with one new record, and write the audit record `event.replayed` (generation and previous status).
- **History:** `delivery_attempts` is not touched. The new generation's attempts are numbered from 1, and it gets all of `max_attempts` again.
- **Outbox:** the event's old records are deleted, because the sweeper waits longer with every message sent for an event (ADR-027). They hold no history. If the dispatcher holds one of them, it finds its claim lost, which it already handles.
- **What is sent:** the captured request, to the endpoint's *current* URL with its current settings. The retry schedule (ADR-030) and the limit per customer (ADR-029) apply. A paused endpoint holds the replay until it is resumed.
- **Receivers:** the event ID stays the same. The new header `X-WebhookGuard-Generation` (from 1) tells a replay from a retry; like all our headers, a provider cannot set it. A receiver that ignores known event IDs also ignores replays.
- **No schema change** and no new database rights.

**Limits:**
- Replays are rate limited since ADR-033. Before that, one customer could send the same event again and again without sending us its body, but only one delivery at a time (ADR-029). Every replay adds an audit record and at least one attempt.
- Someone with a stolen API key who knows an event's ID can change the endpoint's destination and replay the event to receive its payload. Closed by ADR-033: changing a destination needs a session.
- Cancelling an event (`POST /events/{id}/cancel`) is still undefined.

**Rejected:**
- a separate replay table, or a copy of the event: `current_generation` already separates the histories (ADR-025);
- counting only the current generation's outbox records: it needs a generation column on `outbox`;
- a new event ID for each replay: receivers could not connect it to the original.

**Reason:** FR-15, FR-16, ADR-007, ADR-025, ADR-027.

### ADR-032: Reading events
**Decision (product owner approved the routes and who sees what, 2026-12-26):** `GET /events`, `GET /events/{id}` and `GET /events/{id}/attempts`, for a session or an API key (FR-15).
- **Payloads are for the dashboard only.** The captured query string, headers and body, and the destination's response headers and excerpt, are shown to a session. An API key gets `null` in their place, and the captured request is not even read. A leaked key must not be able to read every payload through these routes. The one exception is `content_type`, which keys may see.
- **Hidden values:** headers whose names suggest a signature, token or key show `[redacted]`, in the dashboard too. The rule is the one the logs use (`is_sensitive_key`, extended by `hmac`, `x-auth`, `access-key`, `apikey`, `credential`, `jwt` and `passwd`), plus names with the part `key`, `mac`, `sig` or `passcode`, and two providers' signature headers whose names say nothing. `Idempotency-Key` stays visible.
- **Body:** the first 64 KiB, as text if that is valid UTF-8, otherwise as base64, with the full size and a `truncated` flag.
- **Pages:** 50 rows by default, 100 at most. A cursor holds the last row's position (`received_at` and ID, or generation and attempt number), so new events never shift a page. An event that is still being received while a client reads can appear behind the client's position: clients that poll by time should overlap their ranges and ignore known IDs. Cursors are not signed: they only pick a starting point within the caller's own rows. There is no total count, which would read the whole history.
- **Order:** events newest first; attempts oldest first, across all generations. Attempts have pages too, because replays are not limited in number.
- **Filters:** status, endpoint, `received_from` (included) and `received_to` (not included). Times need a time zone. Unknown parameters are refused, so a mistyped filter cannot return everything.
- **Deleted endpoints:** their events stay visible.
- **Index** (migration `0013`, approved by the product owner on 2026-12-26): `ix_webhook_events_user_id_status_received_at (user_id, status, received_at)`. Without it, listing a status that few events have (`dead`, `cancelled`) read the whole table: about 70 ms with 200,000 events, growing with the table. With it, every list took 0.3 ms or less. It takes about 6 MB per 100,000 events. The dispatcher's claim now uses it too and is no slower (median 134 ms with it, 173 ms without, 600,000 records).

**Limits:**
- An API key could still reach payloads in two steps: list the event IDs, then point the endpoint at another server and replay (ADR-031). Closed by ADR-033: changing a destination needs a session.
- Hiding headers by name can never be complete: a customer's own `x-partner-id: <secret>` is shown.
- Values in the query string and the body are not redacted, even if they are secrets. Closed by ADR-038, by field name.

**Rejected:** `GET /attempts/{id}` (the attempts list already has the same data); page numbers, which skip or repeat events while new ones arrive.

**Reason:** FR-15, FR-21, ADR-016, ADR-017, ADR-020.

### ADR-033: Rate limits, limit per destination host, and changing destinations
**Decision (product owner approved the design and its values, and later the host limit of 2 instead of 1, 2026-12-26):**
- **Limits at the edge** (Nginx), per client address or capture URL:

  | Route | Limit |
  |---|---|
  | `POST /auth/login` | 10 a minute per address, burst 10 |
  | `POST /auth/register` | 1 a minute per address, burst 5 |
  | Captures, per URL | 20 a second, burst 200, 20 connections |
  | Captures, per address | 100 a second, burst 500, 50 connections |
  | Everything else | 50 a second per address, burst 100 |

  - Nginx keeps these counters in a fixed amount of memory. In Redis, made-up addresses and tokens could fill the 64 MB that the delivery queue shares.
  - Capture limits are generous because GitHub does not send a refused event again; Stripe and Shopify do.
- **Limits per customer** (`app/common/rate_limits.py`, Redis), for sessions and API keys together:

  | Requests | Limit |
  |---|---|
  | Replays | 60 a minute and 2,000 a day |
  | Event list, details and attempts | 300 a minute |
  | Changes to endpoints and API keys | 30 a minute and 300 a day |

  - Fixed windows: a burst across the end of one can reach twice the limit. Days end at 00:00 UTC. A request refused for the minute does not count for the day. A Redis restart resets the counters.
  - Revoking an API key has no limit. Otherwise a stolen key could use up the changes and so keep its owner from revoking it (found in the reviews).
  - **If Redis fails or takes longer than 250 ms, requests are allowed** and `rate_limit_unavailable` is logged at ERROR. Nothing is counted for the next 5 s, so that waiting requests do not use up the database connections that captures need. Our outage must not lock customers out, and the delivery limits do not need Redis. Captures never use it.
  - The API's Redis user may only count (`INCRBY`, `EXPIRE` in a transaction) under `wg:ratelimit:*`.
- **Paths with control characters** get `400` from Nginx. FastAPI's router ignores a newline at the end of a path, so `/auth/login%0A` would have avoided the login limit.
- **When a limit is reached:** `429 RATE_LIMITED` with `Retry-After`, in the usual format, also from Nginx. Nothing is stored or changed.
- **Destination hosts:** at most `DESTINATION_HOST_LIMIT` (default 2) deliveries in progress per host name, over all customers and ports. This protects destinations from many accounts at once.
  - The worker checks it when it claims, under an advisory lock per host, taken after the customer's (ADR-029).
  - If the host is busy, the event becomes `retry_scheduled`, due in 5 to 15 s, and the sweeper queues it again. No attempt is used, and the customer's other events go on. The state machine therefore allows `pending` and `retry_scheduled` to `retry_scheduled`.
- **Changing a destination needs a session:** a `PATCH` with an API key that would really change `destination_url` gets `403 SESSION_REQUIRED`, and nothing in it is saved. Repeating the current URL is allowed, so clients may send the whole object. API keys may still replay and create endpoints; a new endpoint has no old events. This closes the way to payloads named in ADR-031 and ADR-032.
- **No schema change** and no new dependency.

**Limits:**
- Accounts with slow destinations on different hosts can still occupy all workers together. More workers help; a limit per host cannot.
- There is no quota for events or storage per day (added in ADR-056).
- **Customers whose destinations share a host are not served in turn** (found in both reviews). When a delivery ends, the same customer's next event starts within a second, while other customers' events come back only after 5 to 20 s. With a limit of 1, one customer with a backlog for a slow path on a shared host could therefore hold up the others there for as long as the backlog lasts. So the default is 2, above `TENANT_DELIVERY_LIMIT`: one customer alone cannot fill a host, but two accounts together can. With the default 2 workers the limit has no effect; it matters once there are more. Serving customers in turn needs a design of its own (T048).
- While a host is busy, a long backlog for it costs a short transaction and an `outbox` row per event, again and again (at most 40 a second, the sweeper's rate) until T065 purges them.
- A stolen API key can still use up the changes of the day, so that its owner cannot pause or delete endpoints until the key is revoked and the day ends.
- A destination changed during a delivery counts under its new host for the rest of it. One changed in the instant of the claim is used at once, without a check of the new host.
- Host names are compared, not addresses: several names for one server count apart.
- Guessing passwords from many addresses is only slowed down.
- Behind a load balancer Nginx must learn the real client address (`real_ip`, T064); until then all visitors would share one limit.
- Counters are per Nginx instance.

**Rejected:**
- holding events for busy hosts back in the dispatcher: it needs a host column, more rights and a new claim query, too much for the present size;
- `uvicorn --limit-concurrency`: it would refuse health checks too;
- audit records for logins in this task: a failed login for an unknown email has no customer to belong to (T046).

**Reason:** FR-06, FR-21, ADR-016, ADR-023, ADR-029, ADR-031, ADR-032, docs/security.md.

### ADR-034: Signed deliveries and encrypted secrets
**Decision (product owner approved the table, the `cryptography` dependency, the routes, the header names, the session rule and the 24-hour overlap, 2026-12-26):**
- **Scope of T042:** signing what we send, and encrypting the secrets for it. Verifying what providers send stays in T041.
- **Opt-in per endpoint.** An endpoint signs once it has a secret. The others are delivered as before.
- **Format:** Standard Webhooks 1.0, symmetric. HMAC-SHA256 over `{event id}.{timestamp}.{body}`, written `v1,<base64>`. The secret is `whsec_` plus 32 random bytes in base64; the key is the decoded bytes. The timestamp is new for each attempt.
- **Own header names:** `X-WebhookGuard-Timestamp` and `X-WebhookGuard-Signature`, with the existing `X-WebhookGuard-Event-Id` as the message ID. Some providers send `webhook-*` headers themselves, and we forward those. Captured `X-WebhookGuard-*` headers are dropped (ADR-028), so a provider cannot forge ours, on unsigned endpoints either.
- **Routes:** `POST /endpoints/{id}/signing-secret` creates or replaces the secret and shows it once. `DELETE` stops signing at once and is idempotent.
  - A replaced secret keeps signing for 24 hours, so requests carry two signatures and receivers can change over.
  - Another rotation within that time gets `409 ROTATION_IN_PROGRESS`. Otherwise a second click would end the secret that the receiver still uses. `expire_old_now` ends all older secrets at once, for a leaked one.
  - Both routes need a dashboard session. With a new secret, a leaked API key could forge requests to the receiver.
  - They count as changes for the rate limits (ADR-033), and are audited without the secret.
- **Encryption:** AES-256-GCM (`app/common/encryption.py`), a random nonce per value. Owner, endpoint and row ID are authenticated with it, so a stored secret copied to another row does not decrypt.
- **`ENCRYPTION_KEYS`** holds `id:base64-key` pairs. The first encrypts, all decrypt; each row names its key. Only the API and the worker get it, and both need it in staging and production. Changing keys: `docs/deployment.md`.
- **Schema:** `endpoint_signing_secrets` (migration `0014`). A partial unique index allows one current secret per endpoint. The worker may read what it needs; the dispatcher and the sweeper have no access. Deleting an endpoint deletes its secrets.
- **If a secret cannot be decrypted,** the event is never sent unsigned. The attempt is refunded, the event waits 5 minutes, and `delivery_not_sent` with `signing_unavailable` is logged at ERROR, as for an outage of our own proxy (ADR-028).

**Limits:**
- The signature covers the event ID, the timestamp and the body. It does not cover the query string, the generation and attempt headers, or the forwarded headers.
- A signature proves that WebhookGuard sent the request, not that the provider did. Whoever has the capture URL can have a body of their own signed and delivered. An API key can no longer get the capture URL of an existing endpoint (ADR-035). Endpoints that check the provider's signature (ADR-036) refuse such requests; for the others, receivers must check it (security review).
- Receivers that use a Standard Webhooks library must pass it our three headers under the standard names.
- Whoever has both the database and `ENCRYPTION_KEYS` can read the secrets. The API can decrypt too, although it only needs to encrypt.
- If the keys are lost, every customer needs a new secret.
- A secret whose overlap has ended stays in the table, encrypted, until the next rotation or removal.
- API keys cannot automate signing.

**Rejected:**
- the standard `webhook-*` names: they would overwrite a provider's own signature;
- a cloud key service: no hosting provider is chosen yet, and the key ID in each row makes a later move easier;
- signing with the encryption key or `SECRET_KEY`: a secret must belong to one endpoint, and be replaceable alone.

**Reason:** FR-20, FR-22, ADR-017, ADR-019, ADR-021, ADR-028, ADR-033, docs/security.md.

### ADR-035: A new capture token needs a dashboard session
**Decision (product owner, 2026-12-26):** `POST /endpoints/{id}/rotate-token` accepts a dashboard session only. An API key gets `403 SESSION_REQUIRED`, and the current token keeps working. This narrows ADR-016 and ADR-018, like ADR-033 for destinations and ADR-034 for signing secrets.

- With a new capture URL, a leaked API key could send its own events to an endpoint, and WebhookGuard would sign and deliver them to the customer's receiver. It would also cut off the provider, which still uses the old URL.
- API keys may still create endpoints and see their capture URL then. A new endpoint has no signing secret and no history.

**Limits:**
- Rotation cannot be automated with an API key.
- Someone who learns the capture URL itself can still send events to it. Checking providers' signatures (ADR-036) closes that for providers that sign.

**Reason:** the T042 security review, ADR-033, ADR-034.

### ADR-036: Checking providers' signatures at capture
**Decision (product owner approved the design, 2026-12-26):**
- **Opt-in per endpoint:** the owner chooses `stripe`, `github` or `shopify` and enters that provider's secret. Other endpoints accept every request as before.
- **Reject, do not store:** a missing, wrong or expired signature gets `401 SIGNATURE_INVALID`. Nothing is stored or delivered. The answer does not say what was wrong.
- **Order:** URL, pause, signature, duplicates (ADR-022). A forged request never gets `duplicate` or an event ID.
- **If it cannot be checked** (missing encryption key, unknown provider): `503 VERIFICATION_UNAVAILABLE`, and `verification_unavailable` at ERROR. With several secrets, a request is accepted if a readable one verifies it.
- **What the owner sees:** the time and reason of the last rejection, on the current secret's row, written at most once a minute. If writing it fails, the request is still rejected.
- **Duplicates:** verified events have keys of their own (`verified:github:…`). An unchecked event stored earlier, maybe a forgery, cannot make a genuine one a duplicate.
- **Routes:** `PUT` and `DELETE /endpoints/{id}/signature-verification`, dashboard session only. A leaked API key could otherwise turn the check off.
  - A replaced secret is accepted for 24 hours more. Another replacement in that time gets `409 ROTATION_IN_PROGRESS`; `expire_old_now` ends older secrets at once. So does changing the provider, or replacing a secret that can no longer be decrypted.
  - Repeating the current provider and secret changes nothing.
  - Secrets are 16–255 printable ASCII characters, so a secret with other characters has to be replaced at the provider. Stripe's must start with `whsec_`, which catches a pasted API key.
  - Changes are audited without the secret, and count towards the change limits (ADR-033).
- **Changes and captures take turns:** a capture locks the endpoint (ADR-018) and reads the secrets after that, so it follows every change that committed first.
- **Schema (migration `0015`):** table `endpoint_verification_secrets`, encrypted as in ADR-034, for the API's role only; column `signature_verified` on events, `false` for earlier ones. The re-encrypt command covers both tables with secrets.

**Limits:**
- With a wrong secret, genuine events are refused. Stripe and Shopify send them again, GitHub does not.
- GitHub and Shopify sign neither the time nor the delivery ID. Whoever has a genuine request and the capture URL can send it again under a new ID (ADR-021).
- An event sent both before and after the check was turned on or off may be stored twice.
- Other providers cannot be checked yet.
- An API from before T041 accepts everything unchecked (`docs/deployment.md`).

**Rejected:** storing rejected requests with a mark. Anyone with the capture URL could fill the disk (there were no quotas yet, T047), and they could never be delivered: we would sign a forgery with the customer's secret.

**Reason:** FR-19, ADR-021, ADR-022, ADR-034, docs/security.md.

### ADR-037: Tests against hostile DNS answers
**Decision (product owner approved the design, 2026-12-26):** the defences of ADR-026 stay as they are. Permanent tests now run the deployed proxy image and policy against a hostile DNS server (`backend/tests/integration/test_hostile_dns.py`). Run them on every update of the image or policy.

- **The trap:** an internal server that the proxy can reach but must never contact. After every test, the check visits the trap itself from the proxy's network position. This shows that the trap was reachable and that its report is complete.
- **Measured with Smokescreen v1.0.1:**

| DNS answer | Result |
|---|---|
| Internal only: IPv4, IPv6 loopback, IPv4 inside IPv6, or through an alias | refused (`407`, event ends as `blocked`) |
| Public and internal together, in either order | connects to the public address only: the proxy skips refused addresses |
| Unreachable public address and an internal one | connection fails (`502`), no fallback to the internal one |
| Changes with every question | each request is checked against its own single lookup |
| The same, 200 requests from 20 clients at once | the internal server is never contacted |

- **Whole deliveries:** a name that turns internal between two attempts ends the event as `blocked`. The internal address, which the proxy's refusal names, reaches neither the database nor our logs. A redirect to an internal address is recorded as `http_302` and not followed.
- **New refused address:** `168.63.129.16`, Azure's platform services. It is a public address, but internal to the virtual machine. Only the proxy refuses it: an endpoint with it can be saved, and its deliveries are `blocked`.
- **Test network:** the attacker's server needs an address that counts as public, so the tests create a temporary Docker network with `11.99.99.0/24`. While they run, the machine cannot reach the real addresses in that range.

**Limits:**
- If the proxy's DNS resolver knows private names, a customer can find out whether one exists: `blocked` if it does, `connection` if not. Give the proxy resolvers that know public names only (T064).
- The limits of ADR-026 remain until T064: any port at the proxy, and the host's own public address counts as public.

**Reason:** ADR-008, ADR-026, NFR-04, docs/PRD.md (SSRF acceptance criteria), and the T040 security review.

### ADR-038: Hiding secrets in queries, bodies and answers
**Decision (made by Claude under the product owner's instruction of 2026-12-26 to work through the night without approval; approved on 2026-12-27):** the events API also hides secrets in the captured query string, the captured body and the destination's stored answer, by field name, in the dashboard too. This extends ADR-032, which hid only header values.
- **Only what is shown changes.** Stored bytes, deliveries, replays and signature checks are untouched, so a field that is hidden wrongly costs nothing but its view.
- **Which names:** one rule for logs, headers, queries and bodies (`is_sensitive_key`). It now also understands `camelCase` and other separators, and covers private, signing and encryption keys and passphrases. Added whole names: `auth`, `cvc`, `cvv`, `otp`, `pin`, `pwd`, `sig`.
- **`key` and `code`** are hidden in a query string (`?key=`, `?code=`) but shown in a body, where they are usually identifiers (Jira, S3).
- **JSON:** the whole value is hidden, objects and lists included. `true`, `false` and `null` stay visible. JSON is recognised whatever content type is declared. Everything else looks exactly as received, because the text is scanned and never parsed and written again. That also covers previews that are cut inside a secret.
- **Forms** (`application/x-www-form-urlencoded`), nested names (`card[cvc]`) and JSON in a form field (Slack) included, and the addresses in `Location`, `Content-Location` and `Referer`, a user name and password in them included, are covered too.
- **Bodies shown as base64** are treated the same way, so one invalid byte does not reveal the secrets around it.
- **`size`** is still the size of the real body.
- **Cost:** tens of milliseconds for a 64 KiB body made to be slow (up to 72 ms measured on a busy machine), normally far less. The work grows only with the size.

**Limits:**
- Names can never be complete: `{"partner_ref": "<secret>"}` is shown. Customers can add their own (ADR-057).
- Shown: secrets in JSON inside a JSON string (such as the `Message` of AWS SNS), in name/value pairs (`{"name": "token", "value": "…"}`), in XML, multipart and UTF-16 bodies, in free text, and in a URL inside a body.
- A whole object is hidden if its name matches, even if most of it is harmless (GitHub's `secret_scanning_alert`). Some harmless fields are hidden as well, such as Stripe's `authorization_code` and `tokenization_method`.
- The database keeps the original values (retention and encryption: T065).

**Rejected:** removing secrets at capture (deliveries, replays and signatures need the exact bytes); parsing and writing the JSON again (it fails on cut previews, and changes numbers, spacing and repeated names); guessing from values.

**Reason:** FR-21, docs/security.md, ADR-020, ADR-032.

### ADR-039: Request IDs and the access log
**Decision (made by Claude under the product owner's instruction of 2026-12-26 to work through the night without approval; approved on 2026-12-27):**
- **One ID per request.** Nginx creates it and overwrites what a client sends (`X-WG-Request-ID`). The API uses it if it looks like one of Nginx's, and otherwise creates its own. It is on every log line of the request (`correlation_id`), and the answer returns it as `X-Request-ID`, so a customer can quote it to support.
- **Access log:** `http_request` with method, route template, status, duration and `completed` (`false` if the answer broke off or the client left while we were reading its request; a client that leaves later is not noticed). Never the path, query string, headers, client address or account: paths hold capture tokens. Successful health checks are left out.
- **From request to delivery:** `event_captured` has the request's ID and the event's ID. The dispatcher, worker and sweeper already log the event's ID, so no ID has to travel through the outbox or Redis.
- **Exception messages** stay out of the logs in staging and production, as before (ADR-012).

**Not included:** an external store for audit records (T064), and dispatcher metrics (T060).

**Limits:** answers that Nginx gives itself (such as its `429` and `413`) have no `X-Request-ID`; its access log has the ID. `duration_ms` includes the time a client takes to send its body and read the answer.

**Reason:** FR-24, ADR-011, ADR-013.

### ADR-040: Recording logins
**Decision (made by Claude under the product owner's instruction of 2026-12-26 to work through the night without approval; approved on 2026-12-27):**
- **Logins and logouts** are audit records, `session.created` and `session.revoked`, with the session's ID, written in the same transaction as the change. A login that replaces another session records both. If that session belonged to another account, the record goes to that account. Ending a session twice is recorded once. Ending one that had already expired is recorded, because it was never revoked.
- **Failed logins** are log lines only: `login_failed` with the reason (`wrong_password`, `unknown_email`, `inactive`) and the account's ID if there is one. The answer to the client stays the same for all of them.
- **The email address typed is never logged:** people type passwords into that field.
- **No schema change.**

**Rejected:** audit records for failed logins. Anyone can cause them, so the append-only table could be filled at will. A write that only happens for accounts that exist would also show in the response time.

**Limits:**
- A customer cannot see failed logins to their account. That needs a bounded store (for example a count per account and day) and a decision about what to show.
- A session that only expires is not recorded.
- Client addresses are not recorded, as decided in ADR-019.

**Reason:** FR-23, ADR-015, ADR-019.

### ADR-041: The dashboard
**Decision (made by Claude under the product owner's instruction of 2026-12-26 to work through the night without approval; approved on 2026-12-27):**
- **Next.js serves pages only.** Its server holds no secrets, reads no session and calls nothing. The browser calls the API on the same origin, so the session cookie, `Origin` check and tenant rules of ADR-015 stay the only access control. Nginx removes `Cookie` and `Authorization` before a request reaches the dashboard, and the container is on a network of its own. It reaches neither the database nor the internet, and the API only as any visitor does, through Nginx.
- **Routing:** `/api/`, `/webhooks/`, `/health` and, outside production, `/docs` and `/openapi.json` go to the API. Everything else goes to the dashboard.
- **Signed-out visitors** are sent to `/login` by the page itself, after `GET /auth/me` answers `401`. That is convenience, not protection: the pages contain no customer data. After signing in, only addresses of the dashboard's own pages are followed. When the account changes, in another tab too, everything the browser held of the earlier one is dropped.
- **Content security policy** with a new nonce per request and no `unsafe-inline` or `unsafe-eval`. Pages are therefore rendered per request and cannot be cached.
- **npm** with a lockfile. Install scripts do not run (`frontend/.npmrc`).
- **Pages are only read:** Nginx refuses other methods, so a form sent before its script has loaded never delivers a password to the dashboard. Mistyped capture addresses are refused by Nginx as well, and their tokens are not logged.
- **Captures do not depend on the dashboard:** Nginx looks it up while running, and starts without it.
- **Components** follow shadcn/ui's approach (own source, Tailwind) but are written by hand. A component library is added when a part needs one.
- **Look:** neutral placeholders and system fonts, no brand (docs/design.md). Colour is reserved for delivery states, which always have text too.

**Rejected:** reading the session in Next.js (a second place that handles credentials, and a new path to the API); a static export (no nonce per request, so a weaker policy); tokens in browser storage (ADR-015).

**Limits:** outside production, `/docs` loads its scripts from a public CDN, on the same origin as the dashboard. Since ADR-045 the page exists in development only.

**Reason:** FR-01, ADR-013, ADR-015, docs/design.md, docs/security.md.

### ADR-042: Metrics and alerts
**Decision (design approved by the product owner on 2026-12-27):**
- **A monitor process** (`app/workers/monitor.py`) reads the state of deliveries from PostgreSQL every 15 seconds: events due, scheduled, in progress and dead, expired leases, the outbox, and the attempts of the last 5 minutes with their duration. PostgreSQL is the authority (ADR-002), so nothing is lost when a process crashes. It has its own database role, which reads states and times only: no payloads, destinations or email addresses. Nothing depends on the monitor.
- **Counters in the processes** only for what PostgreSQL does not know: requests, answer times and pool use of the API; publish failures and lost claims of the dispatcher; events queued again by the sweeper.
- **Heartbeats:** every background process exposes the age of its health-check file. A process that runs but does no work is therefore noticed. For the worker, a fresh file means that it is connected to Redis (ADR-023).
- **A port of its own (9100)**, not published and never forwarded to by Nginx. Prometheus reaches it over the internal `monitoring` network, and Grafana reaches Prometheus over another one (`dashboards`), so Grafana and the application cannot reach each other.
- **Limited reading:** pending events of held endpoints are never read, and counting stops at 10,000 pending events per endpoint and 100,000 outbox records, so that one customer's backlog of captures does not make the monitor too slow. Overdue retries of held endpoints are still read. If the monitor does get too slow, `DeliveryStateUnknown` says so.
- **Prometheus and Grafana are optional:** the Compose profile `monitoring`. Prometheus keeps 15 days, up to 1 GB. Grafana needs a password, listens on this computer only, refuses the placeholder password and keeps nothing: its dashboard comes from the repository.
- **Labels** never name an event, customer, endpoint, path or address (NFR-08).
- **Alerts** (`infrastructure/prometheus/alerts.yml`) have starting values, because the product has no targets yet. They have tests of their own. A single customer's broken destination does not raise the alerts on backlog or our own failures: customers wait in turn by design (ADR-029).
- **New dependency:** `prometheus-client`. Migration `0016` adds two partial indexes.

**Rejected:** counters alone (a crash loses them, and they cannot show what is stuck); ready-made exporters for PostgreSQL and Redis (wide rights, and no idea of a stuck delivery); the number of messages in Redis (one more credential, and the queue is not the authority).

**Limits:**
- **Alerts are only visible in Grafana. Nobody gets a message.** Sending them needs an email or chat provider, and noticing that the whole server is down needs a check from outside (T064).
- Replaying dead events lowers their number, which can hide new ones. One customer whose destination stays broken can raise `DeadEvents`: those events are lost unless someone acts.
- A replayed event counts as waiting since it was first received.
- The age of the outbox is measured from `created_at`, not from `available_at` as planned in T060: every failed try moves `available_at` into the future.
- The API's counters are per process. With several server processes in one container, `prometheus-client` needs its multiprocess mode.
- Port 9100 has no password and listens on every network of its container, so a neighbour such as Nginx or the egress proxy could read the numbers if it were taken over. They name no customer.
- Grafana's port needs a network that is not internal. **Grafana can reach the internet:** address translation is off on that network, which makes it harder on some servers, but under WSL it had no effect. A firewall belongs to T064. Its update checks, news, statistics and plugin installation are off too.

**Reason:** FR-24, NFR-08, ADR-002, ADR-024, ADR-029.

### ADR-043: Load tests
**Decision (2026-12-27, T062):**
- **k6 in a container**, pinned by digest, against a Compose stack of its own. It is a tool for tests: nothing of it is in the product.
- **Not a gate on speed.** Shared runners vary too much. A lost webhook, a stored but refused one, a failed delivery or an unexpected answer fails the run. It runs by hand and when the test itself changes.
- **Straight to the API**, because Nginx limits each address (ADR-033) and the test has only one. That limit is tested separately.
- **Deliveries take the real path** through the egress proxy, to a receiver with a public-looking address on a network without internet. The worker trusts a throwaway certificate there; the product has no setting to weaken TLS.
- **No free database connection within `DB_POOL_TIMEOUT`: `503 SERVICE_BUSY`** with `Retry-After: 5`, on every route, logged as one line without a traceback. It was a `500`. Endpoint changes read everything they need for the answer before they commit, so that this error always means that nothing was changed.

**Limits:** see `docs/load-baseline.md`. Dependabot does not see the k6 image (`tests/load/compose.load.yml`): update it by hand.

**Reason:** NFR-06, `docs/testing.md`.

### ADR-044: Publishing images
**Decision (2026-12-27, T063):**
- **Build once.** CI builds both images, scans them and runs the smoke test on them. On `main`, the `publish` job pushes those same files to `ghcr.io`. Their checksums travel apart from the files, as an output of the job that scanned them.
- **Only `publish` can write** (packages, attestations). It runs on pushes to `main` only and executes nothing from the repository. Pull requests never get such a token.
- **Attestations** signed by GitHub state which workflow and commit an image comes from, and what it contains (SBOM, SPDX). They are public, as the repository is.
- **Grype and Syft** run as containers pinned by digest, on a file, without access to Docker. The scan fails on high and critical vulnerabilities that have a fix; one without a fix leaves nothing to do but wait.
- **Both images install the distribution's security updates** while they are built, and contain no package managers of Node or Python. The first scan found OpenSSL, the C library, BusyBox and npm's `tar`, partly without a fixed base image. Two builds of one commit can therefore differ, which is one more reason to build once and deploy by digest.
- **The previous version's tests run on the new schema** when the migrations change, and a test upgrades a database that has a row in every table.

**Rejected:** building again in `publish` (it would publish something nobody tested); a tag such as `latest` (a deployment would not know what it gets); scanner actions (more third-party code with access to the runner).

**Limits:**
- The tag of a commit moves if its CI run is repeated. Deploy by digest.
- ~~Lost rights of database roles are not noticed.~~ Since ADR-048 they are.
- Published images are not scanned again later (T064).
- Dependabot does not see the versions in `scripts/scan-images.sh`.
- Smoke tests on a staging server wait for the choice of hosting (T064).

**Reason:** ADR-014, `docs/security.md`.

### ADR-045: Deployed environments refuse to start half configured
**Decision (2026-12-27, first part of T064):**
- **Migrations need all five database roles** (`MIGRATION_APP_ROLE`, `…_DISPATCHER_ROLE`, `…_WORKER_ROLE`, `…_SWEEPER_ROLE`, `…_MONITOR_ROLE`) if `APP_ENV` is `staging` or `production`. They stop before changing anything, and they cannot be exported with `--sql`, which would leave the rights out. Without them, the application could change its audit log, and nothing would say so.
- **An unknown `APP_ENV` is refused.** If it is missing, the roles stay optional: the migrations cannot tell a developer's database from a deployed one. `docker-compose.yml` always passes it.
- **`/docs` and `/openapi.json` exist in development and tests only**, no longer in staging (changes ADR-011). The page loads scripts from a public CDN on the dashboard's origin, where they could act as whoever is signed in.

**Reason:** ADR-019, ADR-041.

### ADR-046: One server with Docker Compose
**Decision (2026-12-27, T064; hosting confirmed by the product owner):**
- **One Linux server, Docker Compose.** `docker-compose.production.yml` changes only what differs from development, so both run the same services, networks and limits. Provider, region, domain and alert address are still open.
- **Nginx ends TLS** (1.2 and 1.3, HTTP/2, HSTS for a year without subdomains). Plain HTTP serves certificate checks and redirects `GET` and `HEAD`; everything else gets `403`, because a redirect would hide that a webhook travelled unencrypted. Requests for unknown names get no answer, or `421` if only the `Host` header is wrong.
- **Certbot** gets and renews the certificate from Let's Encrypt over port 80. It never touches Docker or Nginx: it puts the files into a volume, and Nginx's container notices them and reloads.
- **IPv4 only**, because Docker can hide the caller's address over IPv6, and all callers would share one rate limit.
- **`scripts/deploy.sh` runs on the server** and accepts only images, by digest, that CI built on `main` from the commit that is checked out. GitHub has no access to the server.
- **Migrations run before anything is replaced**, then the background processes are replaced, the API and Nginx, and last the dashboard (`scripts/rollout.sh`). `docker compose up` alone removes the old containers first, so a failed migration would take the site down.
- **Going back does not touch the database.** An earlier version would stop at migrations it does not know, so `--rollback` skips them.
- **Nginx looks names up while running** (extends ADR-041 to the API), because a deployment can move a container to another address.

**Rejected:** Kubernetes or several servers (more to operate than the first customers justify); a managed platform (the egress proxy and separate networks are hard to keep there); Caddy or Traefik (Nginx already holds the limits, the token redaction and the trusted client address); deploying from GitHub (it would hold a key to the server).

**Limits:**
- The server is a single point of failure, and a deployment interrupts captures for seconds. Senders that do not retry lose webhooks then.
- `.env` holds all secrets in one file, readable by its owner only. Whoever controls Docker on the server can read everything.
- Getting a certificate from Let's Encrypt is not tested in CI, which has no public name. Everything after that is (`scripts/production-smoke.sh`).

**Reason:** ADR-013, ADR-044, ADR-045.

### ADR-047: Outgoing connections and daily scans
**Decision (2026-12-27, T064):**
- **A firewall on the server** (`scripts/firewall.sh`, `iptables`, installed as a systemd service that runs before Docker). The egress proxy reaches TCP 443 and 8443 on public addresses, and DNS on two servers. Grafana opens no connections. Neither reaches the server itself. This closes the port limit of ADR-026 and the open point of ADR-042, and is a second barrier if the proxy's own check of addresses ever fails.
- **`scripts/deploy.sh` refuses to deploy without it.** It compares the installed script with its own, and two small containers, in the places of the proxy and of Grafana, try what must work and what must not.
- **Public DNS servers for the proxy:** 1.1.1.1 (Cloudflare) and 9.9.9.9 (Quad9). They know no private names, so customers cannot find out which exist (ADR-037). They do see the host names of customers' destinations.
- **Daily scan** of the newest published images (`.github/workflows/scan.yml`).

**Rejected:** the provider's firewall alone (it cannot tell the proxy from the rest of the server); a container with rights over the server's network (more dangerous than a script that root installs once).

**Limits:**
- The rules cover IPv4. Docker gives these networks no IPv6 unless that is turned on.
- Other containers (Nginx, certbot) are not limited.
- A customer cannot deliver to an address on this same server, for example a WebhookGuard capture address.
- GitHub does not know which version is deployed: the scan takes the newest.

**Reason:** ADR-026, ADR-037, ADR-042, ADR-044.

### ADR-048: Rights of database roles, secrets and API processes on one server
**Decision (2026-12-27, T064):**
- **A lost right fails CI.** Each migration run takes a role's rights away and grants the current list, while the previous version may still need an old one. `scripts/check-role-rights.py` migrates a scratch database with the previous version, then with the new one, and compares. A right goes away in two releases, like a column: first stop using it, then list it in `GIVEN_UP` and remove it.
- **Pull requests are compared with `main`.** Until now, a second push to a pull request was compared with the first, so a failed check could turn green.
- **Before deploying several changes at once,** run `scripts/check-old-app.sh <deployed commit>`: CI compares with the commit before only.
- **Secrets stay in `.env` and in the containers' environment,** not in separate files. On one server, whoever controls Docker reads both. Compose also refuses to put secrets from `.env` into containers with a read-only filesystem, which ours have. Look at this again with a secrets manager or a second server.
- **One API process.** It stores 130 to 200 webhooks a second (`docs/load-baseline.md`), far more than the first customers send. More of them need the multiprocess mode of `prometheus-client` (ADR-042) or several containers.

**Reason:** ADR-019, ADR-024, ADR-044, ADR-046.

### ADR-049: Backups
**Decision (2026-12-27, first part of T065; interval and number of copies are starting values):**
- **`pg_dump` into `restic`,** every hour, into S3-compatible storage at another provider. `restic` encrypts before anything leaves the server, stores only what changed, and keeps nothing of a dump that failed.
- **Restoring is tested, not assumed.** The service restores the newest backup into a scratch database every week. In CI, `scripts/production-smoke.sh` deletes the database, restores it with owners and rights, and signs in with an account from before.
- **A role that can only read** (`webhookguard_backup`, `pg_read_all_data`). The service reaches the database and the internet, as no other does. Nothing can connect to it, and it can change no data. It can read the stored verifiers of the database passwords; these are long random values.
- **`scripts/deploy.sh` refuses to deploy without working storage** outside the server, on staging too.
- **The image is built on the server** from two images pinned by digest, and downloads nothing else. Publishing a third image of our own would add more than it protects.

**Rejected:** continuous archiving with pgBackRest or WAL-G (minutes instead of an hour can be lost, but it changes the database's image and is harder to operate; look at it again when an hour is too much); the provider's snapshots alone (same provider, not tested, not readable elsewhere).

**Limits:**
- About an hour is lost, and events delivered after the backup are sent again.
- Each dump reads the whole database: with a large one, raise the interval.
- The key on the server can delete backups, because old ones are removed from there. Only versioning or object lock at the provider protects against that.
- The backup service's connections are not limited by the firewall (ADR-047).

**Reason:** FR-25, `docs/PRD.md` ("Backup restoration is exercised"), ADR-046.

### ADR-050: Webhooks are deleted after 30 days
**Decision (30 days confirmed by the product owner, 2026-12-27; second part of T065):**
- **An event is deleted 30 days after it was received,** with its delivery attempts and outbox records (`EVENT_RETENTION_DAYS`, one value for all customers).
- **Whatever its state:** also dead ones, and ones that still wait because their endpoint is paused or the account is deactivated. Only an event that is being sent right now waits until the attempt is over.
- **The sweeper does it,** the oldest first, in transactions of 200 and for up to 3 seconds every 5 seconds, so that captures and due retries go on. Its database role may now delete events, and nothing else. An index on `received_at` (migration `0017`) finds them.
- **What ends with the event:** it can no longer be viewed or replayed, and its deduplication key is free again (ADR-022): a provider that repeats a webhook after 30 days creates a new event.

**Limits:**
- Backups keep deleted events for about five more weeks (ADR-049).
- A replay does not extend the period: an event replayed on its last day may be deleted before all its retries are over.
- A failed deletion is tried again after a minute and never holds up retries (alert `OldDataNotDeleted`). `DeadEvents` counts deleted dead events, so that they do not hide new ones.
- PostgreSQL reuses the space for new events, but does not give it back to the disk.
- Audit records are kept for one year (ADR-051).
- The dashboard does not mention the period yet.

**Rejected:** a table partition per day, which is faster to delete but makes foreign keys and deduplication harder (look at it again if deleting cannot keep up); a separate process and role (one more to operate for one statement).

**Reason:** NFR-10, FR-22, ADR-022, ADR-024, ADR-027.

### ADR-051: Audit records and revoked API keys are deleted after one year, ended sessions after a day
**Decision (both periods of one year decided by the product owner, 2026-12-27; T015):**
- **An audit record is deleted one year after it was written.**
- **A session is deleted one day after its absolute lifetime ended,** also if it was revoked before. It has been useless since then, and the audit log keeps the login.
- **An API key is deleted one year after it was revoked.** One that only expired stays, because its owner still sees it in the list.
- **The sweeper calls three database functions** (`delete_old_audit_logs`, `delete_ended_sessions`, `delete_revoked_keys`, migrations `0018` and `0019`), which run with the schema owner's rights and contain the periods. Its role has no rights on these tables. A compromised process can therefore neither erase recent audit records nor end sessions in use, and the audit log stays append-only for every service (ADR-019).
- **The functions fix the time zone.** PostgreSQL accepts invented ones, and with one of those "1 day ago" lay 13 days in the future.
- **The application may no longer delete users.** It never did, and their audit records would have gone with them. Account deletion will need a way of its own.
- **The periods are not settings.** Changing one takes a migration, so that nobody shortens the audit log by editing a file on the server.

**Limits:**
- Backups keep deleted records for about five more weeks (ADR-049).
- Logging out with a session that was already deleted is not recorded.

**Rejected:** `DELETE` on the tables for the sweeper (simpler, but it could erase its own traces).

**Reason:** FR-23, NFR-10, ADR-015, ADR-019, ADR-050.

### ADR-052: Figures of the overview page
**Decision (formulas and periods approved by the product owner, 2026-12-27; T051):**
- **Which webhooks count:** those received in the last 24 hours, 7 days or 30 days, by their state now. Webhooks are not kept longer (ADR-050).
- **Success rate:** delivered / (delivered + given up). Waiting webhooks are shown separately, cancelled ones are left out. The dashboard rounds down, so that one failure never shows as 100%.
- **Delivery time:** from receipt to successful delivery, retries included: the median, and the time within which 95% arrived. An average would be distorted by a few slow ones.
- **Replayed webhooks count for the rate but not for the time** (added while implementing): someone may replay one days later, which says nothing about the destination.
- **Counted when asked,** in one query over the customer's own events, with the limit of the other event routes (`EVENT_READS`). It took about 0.3 s with 200,000 webhooks on a development machine.
- **Counting must not hold up captures,** which use the same few database connections. One count per customer and three in all run at once, each for 5 seconds at most. Others are refused, not kept waiting, because a waiting request holds a connection too. The dashboard tries again by itself.
- **The overview is the first page after signing in.**

**Limits:**
- The time grows with the number of webhooks. A customer with a few million in 30 days gets no figures for that period, only for shorter ones, until figures are counted in advance (T056). (Eased by ADR-053.)
- With `EVENT_RETENTION_DAYS` below 30, "Last 30 days" covers only what is still there.

**Reason:** PRD section 5, ADR-017, ADR-032.

### ADR-053: Analytics page, counted from an index
**Decision (2026-12-27; T056; asked for by the product owner, details decided by Claude):**
- **One index holds everything the figures are counted from:** `ix_webhook_events_figures (user_id, received_at) INCLUDE (endpoint_id, status, delivered_at, current_generation, attempt_count)`, in place of the index on the same two columns (migration `0020`). PostgreSQL then does not read the webhooks themselves, which are large.
- **No figures counted in advance.** Webhooks change after they arrive (retries, replays, deletion), so stored sums would have to be corrected each time, and could be wrong without anyone noticing.
- **One request for the whole page,** `GET /analytics/report`, instead of the three routes once planned: all charts and the comparison of endpoints come from a single read and always agree. It shares ADR-052's formulas, places and 5-second limit with the overview.
- **Parts of equal length, counted back from now:** 24 of an hour, 28 of six hours, or 30 of a day. So the last part is complete, the sums equal the overview's, and no time zone has to be chosen.
- **"Needed a retry":** more than one attempt since the last replay, or waiting for the second one. Webhooks that WebhookGuard itself held back before any attempt (ADR-033) do not count.
- **Charts are our own small SVG components,** not Recharts as planned: two simple forms need no further dependency, and they work with the strict Content Security Policy. Each can be read with the keyboard and a screen reader, and all values are in a table too.
- **Charts have their own colours.** The colours of status texts are too alike for people with colour blindness when used as areas; the new ones were checked for every pair.

**Measured** with a million webhooks of one customer in 30 days, on a busy development machine:

| | Index before | Index now |
|---|---|---|
| Overview | 9 to 15 s | 0.6 s |
| Analytics | 12 to 16 s | 2 s |
| Analytics, one of 20 endpoints | 2 to 11 s | 0.3 s |

**Limits:**
- The first count after a pause can take several times as long (4.4 s once), until PostgreSQL has the index in memory.
- A customer with more than roughly two million webhooks in the period can still get `PERIOD_TOO_LARGE`; one endpoint or a shorter period may work.
- The index takes about 90 MB per million webhooks instead of 39 MB. Changing a webhook's status costs little more than before, because `status` was in an index already.
- Webhooks received since PostgreSQL's last automatic vacuum are read one by one, which makes counting them slower.

**Reason:** docs/design.md "Analytics", ADR-032, ADR-052.

### ADR-054: Ending the other sessions of an account
**Decision (2026-12-27; rest of T015, decided by Claude, to be reviewed):**
- **The account page lists the open sessions and can end all but the current one.** Each ended session is recorded in the audit log, like a logout.
- **All others at once, not one by one.** They can only be told apart by their times, because neither the address nor the browser of a login is stored. Storing them is a question of privacy that the product owner would have to decide.
- **One request at a time for each user.** If two sessions end each other at the same moment, the first one wins and the other gets `401`.
- **Dashboard sessions only, and without a limit per account:** a leaked API key must not sign its owner out, and whoever stole a session must not be able to use a limit up to protect it.
- **Signing in can end all other sessions too** (a checkbox on the sign-in form). A thief can call this operation as well and sign the owner out again and again, for as long as the stolen session lives (up to 7 days). Only the owner knows the password, so signing in with this option ends it: the old sessions end in the transaction that creates the new one, and the thief has no moment to act.
- **Waiting for another request of the same account ends after 2 seconds** with `503`, because a waiting request holds a database connection that captures need.
- **Sessions that were idle for too long are revoked too,** but not counted: a request at the same moment could still prolong one.
- **API keys keep working,** because programs depend on them. The page says so.
- **No limit on sessions per user.** They end after 30 minutes without use, logins are rate limited, and the list is cut at 100.
- **Nothing to do on deactivation:** no part of the product deactivates accounts yet, and requests of an inactive account are refused anyway. Whoever builds deactivation should end the sessions too, or a very recent one would work again after a quick reactivation.

**Limits:** whoever knows the password can sign in again, until it is changed (ADR-055). The button on the account page does not end a stolen copy of the current browser's own cookie; signing in with the option, or changing the password, does.

**Reason:** ADR-015, ADR-016, ADR-040.

### ADR-055: Changing the password
**Decision (2026-12-27; T070, details decided by Claude, to be reviewed):**
- **The current password is needed.** A stolen session alone must not be enough to take an account over.
- **All sessions end, also the one that asks.** Its browser gets a new one with the answer. A thief may have copied the cookie of this very browser, which "sign out everywhere else" on the account page (ADR-054) does not end.
- **API keys keep working,** because programs depend on them. The page says so.
- **5 attempts in 15 minutes for each account,** right or wrong, which slows down guessing with a stolen session (at most 480 a day). While Redis is down, only the limit for each address in Nginx remains (10 a minute, shared with signing in). No limit for the day, because a thief could use it up to stop the owner. The owner gets rid of the thief by signing in with "sign out everywhere else", and waits 15 minutes at most.
- **The new password must differ from the current one.** Otherwise somebody whose password has leaked could be told that it was changed.
- **A wrong password is `403 WRONG_PASSWORD`, not `401`:** the session is still valid.
- **Every login locks the user row for a moment and looks at the password again.** Otherwise a login with the old password that was checked just before the change could start its session just after it.
- **Recorded in the audit log** as `user.password_changed`. Refused attempts are only logged, like failed logins (ADR-040).

**Limit:** a forgotten password cannot be reset, because the product sends no email (ADR-015).

**Reason:** ADR-015, ADR-033, ADR-054.

### ADR-056: Daily limits per customer
**Decided by the product owner (2026-12-27):** 10,000 webhooks and 50 MB a day for each customer, starting again at midnight UTC. New webhooks are refused at 100%; the dashboard warns from 80%. Limits can be raised for single customers.

**Details (Claude, to be reviewed):**
- **Headers and query strings count towards the 50 MB too,** because they take up the same disk. Without them, 10,000 webhooks with 32 KB of headers each would add 400 MB a day.
- **Counted in PostgreSQL, in the transaction that stores the webhook** (table `daily_usage`), so the count is exact and is not lost with Redis.
- **Every customer has up to 32 counters**, and what they sent is the sum. A database connection always uses the same counter, so captures hardly ever wait for each other. Measured: 100 senders to one customer got 168 webhooks a second stored, and to 20 customers 169 (load test, run 52146610690). The first version had one counter: the captures of a customer then ran one after another, and during a flood nobody could replace a leaked capture address any more (six of six attempts took over 5 s; found by an existing test).
- **The price is that the limit can be passed a little.** Captures at the same moment do not see each other, so at most one webhook for each database connection of the API is accepted beyond the limit (10 with one process and the default pool). The next one is refused.
- **A counter starts again when its day is over,** so the table does not grow: up to 32 small rows for each customer. How much was sent on earlier days is not kept.
- **Fair queue for endpoint changes:** captures and changes of an endpoint wait in an advisory lock (`queue_keys`) before the row lock. Row locks of captures overlap, and new captures could overtake a waiting change for as long as a flood lasted. That was so before this task too, only less often. Now a capture that comes after the change waits for it, for at most 2 s (`503 ENDPOINT_BUSY`).
- **The owner sees refusals below 100% too.** A webhook is refused if it does not fit into what is left, so the size limit is hardly ever reached exactly. `last_refused_at` (written once a minute at most, after the capture's transaction) makes the dashboard say so.
- **`429 DAILY_LIMIT_REACHED`** with the time until midnight in `Retry-After`. Senders that do not try again lose the webhook. A refused webhook is not stored.
- **Duplicates do not count and are not refused:** the event is stored already. One exception: a repetition that arrives before the original has committed, just as the limit is reached, gets `429`. Nothing is lost.
- **Limits of single customers** are two columns of `users` that the operator sets (`docs/deployment.md`). Empty means the default, so that a new default reaches everybody else.
- **Not counted:** delivery attempts and replays. They have limits of their own (ADR-031, ADR-033).

**Rejected:** counting in Redis (lost on a restart, and customers would get a second day); counting stored events on every capture (slower with every webhook); one counter per customer (see above).

**Limits:**
- A customer at 100% every day still takes about 3 GB, an estimate. Watch the disk when many customers do.
- **One capture address can use up the whole account's day.** Whoever knows an address without signature checks can send about 50 requests of 1 MB, and then all endpoints of the account refuse webhooks until midnight UTC, also those that check signatures. Replacing the address does not give the amount back; the operator can raise the limit for that customer (`docs/deployment.md`). Whether unsigned webhooks should get only a part of the day's limit is a question for the product owner (`docs/assumptions-and-open-questions.md`).

### ADR-057: Fields to hide, chosen by customers
**Decision (Claude, to be reviewed):** every endpoint has a list `hidden_fields`. Fields with these names are hidden when its requests and the destination's answers are shown, in addition to the built-in names (ADR-038).
- **For each endpoint,** because field names depend on the provider. The list also applies to events from before the change and to those of deleted endpoints.
- **Whole names, whatever the case and separators:** `tax_id` also hides `taxId` and `Tax-ID`, but not `tax_id_type`. A part of a name would hide too much. A name with a comma is refused, because it is probably a list. In forms, everything inside a chosen field (`phone[0]`, `customer[name]`) is hidden, as in JSON.
- **In headers, query strings, JSON and form bodies.** Unlike with the built-in names, `true`, `false` and `null` are hidden too: for a field someone chose, they can be the secret.
- **Only the view changes** (ADR-038). Deliveries, replays and the database keep the values. The limits of ADR-038 apply, such as XML and JSON inside a JSON string.
- **At most 50 names of 100 characters.** Changes are in the audit log, with the names.

**Rejected:** patterns and paths such as `customer.*.id` (easy to get wrong, and a mistake shows data); one list for the whole account (can be added later); removing the fields before storing (would change what is delivered).

### ADR-058: The customer's journey in a real browser, in CI
**Decision (Claude, to be reviewed):** `scripts/journey.sh` starts the whole stack with the tested images and goes through the dashboard in Chrome: account, endpoint, delivery, replay, pause, signature check, API key, usage, deletion, signing out and in. It runs in CI after the smoke tests, so images are published only if it passes.
- **New development dependency: `playwright-core`.** It has no dependencies of its own and downloads nothing: it uses the Chrome that GitHub's runners have. It is not part of the image. The component tests cannot replace it: they have no real browser, content security policy, Nginx or API.
- **One journey and no more.** It proves that the parts fit together. Details belong in the component and integration tests, which are faster.
- **The destination** is the load test's stand-in, on a network without internet access. The script checks that it got the original webhook twice: delivered and replayed.
- **Any error in the browser's console fails it,** such as something the content security policy blocks. So does any failed request of a page, except the one that finds out that nobody is signed in.

**Rejected:** `@playwright/test` with its own browsers (a large download in every run, for one journey); running it by hand only, as before (nobody notices when it breaks).

### ADR-059: The dashboard on Cloudflare, everything else on an AWS server
**Decision (2026-12-28, T064; hosting chosen by the product owner, the details by Claude):** Vercel was chosen first, and replaced by Cloudflare on the same day, before anything was deployed.
- **The dashboard runs on Cloudflare Workers** as `app.<domain>`, **everything else on one EC2 server** (`ap-southeast-2`) as `api.<domain>`. This replaces the dashboard's part of ADR-046; the rest of it stays. Development still serves both from one address.
- **The browser calls the API directly.** Cloudflare gets neither passwords nor the session cookie, which belongs to the API's host only. The limits per address keep seeing the visitor's own address.
- **Both names are under one domain.** The cookie stays `SameSite=Lax`, which browsers send only within one site. `scripts/deploy.sh` checks it, but only the last two parts of the names.
- **Nginx lets the dashboard's exact origin read answers under `/api/`** (CORS), also errors that it gives itself. It answers the browser's questions before the limits, so they use up no attempt to sign in. `Authorization` is never allowed: API keys stay unusable from pages (ADR-016). Capture addresses are not included.
- **`DASHBOARD_ORIGIN`** is the only origin that may write with a session. `PUBLIC_BASE_URL` is the API's address, and that of the capture addresses.
- **`NEXT_PUBLIC_API_ORIGIN`** is part of the dashboard's build and of its content security policy. `scripts/deploy-dashboard.sh` sets it.
- **Pages refuse everything but `GET` and `HEAD`** in the dashboard itself, as Nginx does in development. The content security policy forbids the browser to submit forms by itself (`form-action 'none'`): one sent before its script has loaded would carry a password to Cloudflare.
- **New development dependencies:** `@opennextjs/cloudflare`, which turns the build of Next.js into a Worker, and `wrangler`, which deploys it. Its support for `proxy.ts` is marked experimental: it was checked in Cloudflare's runtime with a browser, and CI builds it.
- **DNS stays where it is** (the product owner's wish). A Worker needs a domain whose DNS is at Cloudflare; Pages takes a name below it through a `CNAME`. So the dashboard's name points to a front on Pages (`frontend/front/`) that hands every request to the Worker, and answers `404` under `pages.dev`.
- **Webhooks go straight to the server,** not through Cloudflare. The CDN serves the dashboard's files; there is nothing to cache on the API.
- **Backups go to Cloudflare R2,** another provider than the server's, as ADR-049 asks.
- **The Worker keeps no logs,** has no address on `workers.dev`, and tells Cloudflare not to change its pages (`no-transform`).

**Rejected:** Cloudflare's proxy in front of the API (passwords, cookies and payloads would pass through it, a firewall rule could refuse genuine webhooks, and Nginx would need `real_ip` for its limits); vinext, which Cloudflare recommends (a beta that rebuilds Next.js); `SameSite=None` (weaker, and browsers block such cookies more and more).

**Limits:**
- The server's address is public, so Cloudflare does not protect it against floods.
- R2 has no versioning: whoever takes over the server can delete the backups with its key.
- Two parts are deployed separately. A change of the API that the dashboard needs goes to the server first.
- Somebody who takes over the Cloudflare account can change the dashboard's scripts, and so act as every customer, and delete the backups. So can, for the scripts, whoever takes over the DNS account.
- Another page under the same domain is not trusted: the `Origin` check refuses its writes.
- Somebody who types a capture address with the dashboard's host sends the webhook, and the address's token, to Cloudflare. The Worker does not log it. The dashboard shows the right address. If it happens, replace the capture address.

**Reason:** ADR-013, ADR-015, ADR-016, ADR-041, ADR-046.

### ADR-060: Emails about alerts through Healthchecks.io
**Decision (2026-12-28, T064; approved by the product owner):** a small service on the server (`report`, `infrastructure/alerts/report.py`) tells Healthchecks.io once a minute whether all is well. That service sends the emails: when a problem is reported, when none comes any more, and when all is well again.
- **It also notices when the whole server is gone,** which nothing on the server can report.
- **It reports** every alert of Prometheus that fires, and what Prometheus does not see: the public address over HTTPS, a certificate that ends within 14 days, the age of the last backup, and the disk. Its own checks count after three failures in a row. Until then it reports neither good nor bad news, so that a restart cannot end an alert too early.
- **Only names of problems leave the server,** no numbers, customers or texts. Healthchecks.io also sees the server's address and the email address that the product owner entered there.
- **`WG_ALERT_PING_URL` is a secret:** whoever has it can report that all is well. It is never logged. `scripts/deploy.sh` checks that it works.
- **Its own network.** It can reach Prometheus, Grafana and the internet; nothing listens in it. It uses Python's standard library in the image of certbot, which is on the server anyway.

**Rejected:** sending email from Grafana (a mailbox password on the server, Grafana would need a way to the internet that ADR-047 closed, and silence when the server is down); a check of the address from outside only (does not see that deliveries have stopped).

**Limits:** One email when things go wrong. A second problem while the first lasts sends none: look at Grafana. A deployment can cause an alert, because a worker may take two minutes to finish.

**Reason:** ADR-042, ADR-047, ADR-049.

## Decisions requiring confirmation
- Cancellation semantics.
- Payload encryption.
- Numeric SLOs and pricing.
- Secrets manager. Whether losing up to an hour is acceptable (ADR-049).
