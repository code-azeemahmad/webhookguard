# Database Design

PostgreSQL is the source of truth. Use SQLAlchemy 2.x models, Alembic migrations, foreign keys, check constraints, and transaction boundaries.

## Entities

### users
`id UUID PK`, `email VARCHAR(320) UNIQUE NOT NULL`, `password_hash VARCHAR NOT NULL`, `is_active BOOLEAN NOT NULL DEFAULT true`, `daily_event_limit INTEGER NULL` and `daily_byte_limit BIGINT NULL` (CHECK `>= 0`; empty: the default, migration `0021`), `created_at TIMESTAMPTZ`, `updated_at TIMESTAMPTZ`. Emails are stored lowercased (check `email = lower(email)`), so the unique constraint is case-insensitive. `password_hash` is Argon2id (PHC string). Implemented in migration `0002` (T010).

### user_sessions
`id UUID PK`, `user_id UUID FK → users ON DELETE CASCADE` (indexed), `token_hash BYTEA UNIQUE NOT NULL` (SHA-256 of the cookie token; check `octet_length = 32`), `created_at`, `last_seen_at`, `expires_at TIMESTAMPTZ NOT NULL` (check `expires_at > created_at`), `revoked_at TIMESTAMPTZ NULL`. A session is valid only if not revoked, `now < expires_at` (absolute lifetime), and `now - last_seen_at < idle timeout`; `last_seen_at` is written at most once per minute. Plaintext tokens are never stored (ADR-015). Rows are deleted a day after `expires_at` (indexed), revoked or not (migration `0018`, ADR-051). `users.updated_at` is maintained by the ORM (`onupdate`, fetched eagerly); raw SQL updates must set it explicitly. UUID primary keys are generated application-side (no `server_default`), so raw-SQL inserts must supply `id`.

**Transaction note:** the `CurrentUser` dependency may commit a `last_seen_at` (session) or `last_used_at` (API key) update. Resolve it before any handler writes, so its commit never carries other pending changes.

### api_keys
`id UUID PK`, `user_id UUID FK → users ON DELETE CASCADE` (indexed), `name VARCHAR(100)` (non-empty), `key_prefix VARCHAR(16)` (non-secret display prefix, `wgk_` + 8 chars), `key_hash BYTEA UNIQUE` (SHA-256, check `octet_length = 32`), `created_at TIMESTAMPTZ`, `expires_at TIMESTAMPTZ NULL` (check `expires_at > created_at`), `last_used_at TIMESTAMPTZ NULL` (written at most once per minute), `revoked_at TIMESTAMPTZ NULL`. Never store plaintext keys. All user-facing queries filter by `user_id`; key creation locks the owner's `users` row (`FOR UPDATE`) so the 25-unrevoked-key limit cannot be raced. Implemented in migration `0003` (T011, ADR-016). Rows are deleted a year after `revoked_at` (partial index `ix_api_keys_revoked_at`, migration `0019`, ADR-051).

### webhook_endpoints
Implemented in T013 (migration `0004`, ADR-018). `id UUID PK`, `user_id UUID` (tenant, ADR-017), `name VARCHAR(100)`, `capture_token_hash BYTEA(32) UNIQUE` (SHA-256 of `wgc_…`), `capture_token_prefix VARCHAR(16)` (first 12 characters, for display), `destination_url VARCHAR(2048)` (`https://` only), `max_attempts INTEGER` (1–20), `timeout_seconds INTEGER` (1–30), `dedupe_strategy VARCHAR(16)` (`none`/`stripe`/`github`/`shopify`/`header`) and `dedupe_header VARCHAR(64) NULL` (set iff strategy is `header`; migration `0007`, ADR-022), `hidden_fields VARCHAR(100)[] NOT NULL DEFAULT '{}'` (at most 50; migration `0022`, ADR-057), `paused_at TIMESTAMPTZ NULL`, `deleted_at TIMESTAMPTZ NULL` (soft delete: the token stops resolving, history is kept), `created_at`, `updated_at`. `UNIQUE (id, user_id)` is the target for children's composite FKs. There is no `is_active` column: an endpoint is live while `deleted_at IS NULL` and delivering while `paused_at IS NULL`. The capture token is shown only at creation and on rotation, and only its hash is stored. The destination URL may itself contain credentials and must be treated as secret-bearing data (never logged).

### endpoint_signing_secrets
Implemented in T042 (migration `0014`, ADR-034). `id UUID PK`, `user_id UUID` (tenant, ADR-017), `endpoint_id UUID` (composite FK `(endpoint_id, user_id)` → `webhook_endpoints (id, user_id)`, cascade), `key_id VARCHAR(32)` (which of `ENCRYPTION_KEYS`), `ciphertext BYTEA` (nonce, 32 encrypted bytes and tag; CHECK 60 bytes), `created_at TIMESTAMPTZ`, `expires_at TIMESTAMPTZ NULL` (CHECK `> created_at`; `NULL` for the current secret, otherwise it was replaced and signs until then). Unique on `endpoint_id` where `expires_at IS NULL`. Changes lock the endpoint row first. Deleting an endpoint, soft deletes included, deletes its secrets.

### endpoint_verification_secrets
Implemented in T041 (migration `0015`, ADR-036). Providers' secrets, for checking captures. Same as `endpoint_signing_secrets` for `id`, `user_id`, `endpoint_id`, `key_id`, `created_at`, `expires_at` and the unique index on the current secret. `provider VARCHAR(16)` (`stripe`/`github`/`shopify`; CHECK pinned to `SignatureProvider`), `ciphertext BYTEA` (CHECK 44–283 bytes: secrets of 16–255), `last_rejected_at TIMESTAMPTZ NULL` and `last_rejection_reason VARCHAR(16) NULL` (`missing`/`invalid`/`expired`; both or neither). Rejections are noted here and not on the endpoint, because every capture locks the endpoint. Only the API's role has access. Deleting an endpoint, soft deletes included, deletes its secrets.

### webhook_events
Implemented in T020/T023 (migration `0006`, ADR-020). `id UUID PK`, `user_id UUID` (tenant, ADR-017), `endpoint_id UUID` (composite FK `(endpoint_id, user_id)` → `webhook_endpoints (id, user_id)`, cascade), `method VARCHAR(16)`, `query_string TEXT` (raw, percent-encoded), `headers JSONB` (array of `[name, value]` pairs, filtered per ADR-020; CHECK array), `body BYTEA` (exact bytes), `content_type TEXT NULL`, `dedupe_key TEXT NULL` (namespaced, ≤ 512 chars) and `dedupe_outcome VARCHAR(16)` (`disabled`/`keyed`/`missing`, key present iff keyed; migration `0007`, ADR-022), `signature_verified BOOLEAN NOT NULL DEFAULT false` (checked at capture; migration `0015`, ADR-036), `status VARCHAR(16)` (`pending`, `processing`, `retry_scheduled`, `delivered`, `dead`, `cancelled`; CHECK pinned to `EventStatus`), `received_at TIMESTAMPTZ`, `created_at TIMESTAMPTZ`. Partial unique index `(endpoint_id, dedupe_key) WHERE dedupe_key IS NOT NULL`. `UNIQUE (id, user_id)` is the target for children's composite FKs. Indexes: `ix_webhook_events_figures (user_id, received_at)`, which includes the columns that figures are counted from (T056, migration `0020`, ADR-053), `(endpoint_id, received_at)`, and three partial ones for the sweeper (T035, migration `0010`, ADR-027): `ix_webhook_events_pending (endpoint_id) WHERE status = 'pending'`, `ix_webhook_events_next_attempt_at (next_attempt_at) WHERE status = 'retry_scheduled'`, `ix_webhook_events_lease_expires_at (lease_expires_at) WHERE status = 'processing'`. The request path is not stored, because it holds the capture token. Delivery state (T030, migration `0009`, ADR-025): `current_generation INTEGER` (CHECK `>= 1`), `attempt_count INTEGER` (CHECK `>= 0`; claims in the current generation, crashed ones included), `next_attempt_at TIMESTAMPTZ NULL` (set iff `retry_scheduled`), `claim_token UUID NULL` and `lease_expires_at TIMESTAMPTZ NULL` (both set iff `processing`). The worker's role has column-level access: it updates state and outcome columns only, and reads those plus the body, headers and query string it sends. Outcome (T032, migration `0011`, ADR-028): `delivered_at TIMESTAMPTZ NULL` (set iff `delivered`) and `last_error VARCHAR(32) NULL` (a short code such as `http_503`, never details). Events are deleted 30 days after `received_at` (T065, migration `0017`, ADR-050). Payload encryption is still to be decided. The events list (dashboard) will need cursor-stable indexes with an `id` tie-breaker, e.g. `(user_id, received_at, id)`; add them with that task.

### delivery_attempts
Implemented in T032 (migration `0011`, ADR-028). `id UUID PK`, `user_id UUID` (tenant, ADR-017), `event_id UUID` (composite FK `(event_id, user_id)` → `webhook_events (id, user_id)`, cascade), `generation INTEGER`, `attempt_number INTEGER` (CHECK both `>= 1`), `status VARCHAR(16)` (`started`, `succeeded`, `failed`, `lost`, `not_sent`; CHECK pinned to `AttemptStatus`), `http_status_code INTEGER NULL`, `duration_ms INTEGER NULL`, `response_headers JSONB NULL` (array of `[name, value]` pairs, bounded, never cookies or credentials), `response_body_excerpt TEXT NULL` (first 4 KiB; CHECK `<= 4096` characters; untrusted), `error_type VARCHAR(32) NULL`, `started_at TIMESTAMPTZ`, `completed_at TIMESTAMPTZ NULL` (NULL iff `started`). Unique `(event_id, generation, attempt_number)`. Written in the same transactions as the event's state. The worker's role may insert and complete rows, not delete them or read stored responses.

### outbox
Implemented in T020/T023 (migration `0006`, ADR-020). `id UUID PK`, `user_id UUID` (tenant), `event_id UUID` (composite FK `(event_id, user_id)` → `webhook_events (id, user_id)`, cascade), `created_at TIMESTAMPTZ`, `published_at TIMESTAMPTZ NULL` (CHECK `published_at >= created_at`). `created_at` and `available_at` default to the database clock (migration `0011`). Written in the same transaction as its event. An index on `event_id`. Claim columns (T025, migration `0008`, ADR-024): `available_at TIMESTAMPTZ` (next time the record may be claimed; set from the database clock on insert, backfilled from `created_at`), `claim_token UUID NULL`, `publish_attempts INTEGER` (CHECK `>= 0`), `last_publish_error VARCHAR(100) NULL` (exception type only); CHECK `published_at IS NULL OR claim_token IS NULL`. Partial index `ix_outbox_unpublished_available_at` on `(available_at, id) WHERE published_at IS NULL` tells whether any record is due (it replaced `ix_outbox_unpublished_created_at`). `ix_outbox_waiting_by_tenant` on `(user_id, available_at, id) WHERE published_at IS NULL` and `ix_outbox_published_by_tenant` on `(user_id, published_at) WHERE published_at IS NOT NULL` serve the claim with its limit per tenant (migration `0012`, ADR-029). Published records are kept until retention (T065). The dispatcher's role has column-level SELECT/UPDATE on the claim columns and SELECT on `user_id`, and reads event, endpoint and account state (ADR-029). The sweeper's role may read `event_id` and `published_at` and insert records, nothing else. `event_id` is not unique: the sweeper adds records (ADR-027), and replay may too.

### daily_usage
Implemented in T047 (migration `0021`, ADR-056). What a customer sent today. `id UUID PK`, `user_id UUID` (tenant), `slot INTEGER` (0–31, from the database connection; unique with `user_id`), `day DATE` (UTC), `events INTEGER` and `bytes BIGINT` (CHECK `>= 0`), `refused_at TIMESTAMPTZ NULL` (last refusal of that day, to the minute). The usage of a day is the sum of the customer's rows with that `day`. A row starts again on a new day, so the table does not grow with time. Changed in the transaction that stores the webhook.

### audit_logs
Implemented in T014 (migration `0005`, ADR-019). `id UUID PK`, `user_id UUID` (tenant, cascades with the user), `action VARCHAR(64)` (`endpoint.created`, …, `api_key.revoked`, `event.replayed`, `session.created`, `session.revoked`), `resource_type VARCHAR(32)`, `resource_id UUID` (no FK: records outlive resources), `actor_type VARCHAR(16)` (`session` or `api_key`), `actor_api_key_id UUID NULL` and `actor_api_key_prefix VARCHAR(16) NULL` (set exactly when the actor is an API key), `details JSONB` (changed fields; never secrets or destination URL values), `created_at TIMESTAMPTZ`. Indexes `(user_id)` (from `TenantOwned`, as on every tenant table) `(user_id, created_at)` and `(created_at)`. Written in the same transaction as the change. Deleted after one year by the function `delete_old_audit_logs`, the only way for a service to remove records (migration `0018`, ADR-051). The application role has only `SELECT` and `INSERT` (append-only; `migrations/privileges.py`).

## Tenant ownership (ADR-017)
The tenant is the user. Every tenant-owned table, including children such as `webhook_events` and `delivery_attempts`, declares `id UUID PK` and `user_id UUID NOT NULL REFERENCES users ON DELETE CASCADE` (indexed) through the `TenantOwned` mixin (`app/db/tenancy.py`). Parents with tenant-owned children add `UNIQUE (id, user_id)`, and children reference them with composite FKs `(parent_id, user_id)`, so a child can never point at another tenant's parent. Lead indexes with `user_id` (e.g. `(user_id, endpoint_id, received_at DESC)`). Tables without an owner (`users`, `user_sessions`) are listed with a reason in the schema guard test. Per-tenant invariants serialize on `SELECT ... FOR NO KEY UPDATE` of the tenant's `users` row (`lock_tenant()`), which does not block FK inserts.

## Relationships
- User 1:N API keys and endpoints.
- Endpoint 1:N events.
- Event 1:N delivery attempts.
- Event 1:N outbox records (or a more explicit scheduling/outbox model).
- User 1:N audit logs.

## Constraints and indexes
- Unique `(endpoint_id, dedupe_key)` on events.
- Unique `(event_id, generation, attempt_number)` on attempts.
- Check constraints for allowed statuses, positive retry/timeout values, and nonnegative attempt counts.
- Index `(endpoint_id, received_at DESC)`.
- Index `(user_id, status, received_at)` for listing by status (migration `0013`, ADR-032).
- Index `(status, next_attempt_at)` for due work.
- Index `(status, lease_expires_at)` for lease recovery.
- Partial index on pending outbox records by availability time (`available_at, id`), and per tenant on pending and on published ones (ADR-029).
- Index attempts by `(event_id, generation, attempt_number)`.
- Partial indexes for the monitor (migration `0016`, ADR-042): attempts by `completed_at`, and dead events.

## Sessions and transactions (implemented, T003)
- API code gets a request-scoped `AsyncSession` from `app.db.session.get_db_session`. The session autobegins; dependencies (e.g. current user) may query it before the service runs.
- Services call `await session.commit()` explicitly before returning. Use `session.begin_nested()` for sub-units; never call `session.begin()` on the request session.
- Never commit in dependency teardown: it can run after the response is sent, which would acknowledge ingestion before commit. Teardown only closes the session (uncommitted work rolls back).
- Never hold a transaction open across outbound network calls (coding-standards.md).
- A future per-transaction tenant context (e.g. `SET LOCAL app.tenant_id` for RLS) belongs in a unit-of-work helper around this session; not yet implemented.
- Connections enforce `statement_timeout` and `idle_in_transaction_session_timeout` (configurable).

## Important design clarifications
- A replay raises `webhook_events.current_generation`, so it never overwrites history. It also deletes the event's old `outbox` records (ADR-031).
- Define how provider event IDs are scoped and normalized.
- Avoid storing raw headers as unfiltered JSON if they can contain secrets; preserve securely and expose only redacted views.
- Events are deleted 30 days after `received_at`, with their attempts and outbox records (ADR-050); index on `received_at` (migration `0017`).
- Ensure every tenant query joins through endpoint ownership or uses a verified tenant-scoped repository method.
- Use `SELECT ... FOR UPDATE SKIP LOCKED` or an equivalent atomic update/claim query; include status, due time, endpoint status, generation, and lease semantics.
