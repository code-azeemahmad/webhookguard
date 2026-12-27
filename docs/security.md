# Security Requirements and Threat Model

Security is a core delivery-engine requirement, not a final hardening task.

## Assets
Customer payloads, authorization headers, capture tokens, API keys, passwords, signing secrets, destination URLs, session tokens, database records, and infrastructure credentials.

## Threats and controls

### Authentication and credentials
- Hash passwords with Argon2id or a reviewed equivalent.
- Generate high-entropy API/capture keys; store only cryptographic hashes.
- Show API key/capture secret material only when created, where applicable.
- Use server-side sessions in `HttpOnly` cookies with idle and absolute expiry, stored only as hashes; CSRF defended by `SameSite=Lax` plus `Origin` verification (ADR-015).
- Rate-limit registration/login and revoke sessions/keys. Users can end all their other sessions (ADR-054); changing the password ends all sessions (ADR-055).

### Tenant isolation
- Scope every query and mutation by authenticated tenant.
- Never authorize based only on a client-supplied resource ID.
- Add cross-tenant integration tests for every resource family.
- Consider PostgreSQL row-level security as defense in depth only after design review.
- Implemented (T012, ADR-017): tenant = user; `TenantScopedRepository` adds the tenant predicate to every statement; other tenants' resource IDs get the same `404` as nonexistent IDs; a schema guard, a cross-tenant harness, and a route coverage guard enforce this in CI. RLS review is part of T045.

### SSRF and outbound networking
- Permit only explicitly supported URL schemes (normally HTTPS; HTTP only if explicitly enabled).
- Reject loopback, private, link-local, multicast, reserved, and metadata-service destinations for IPv4 and IPv6.
- Resolve and validate all DNS answers; prevent DNS rebinding by pinning validated addresses at connection time or using a hardened egress proxy.
- Revalidate on each new connection/delivery.
- Do not automatically follow redirects. If redirects are supported, validate every hop and cap redirect count.
- Enforce egress firewall rules, connection/read/write/pool timeouts, response-size limits, and connection-pool limits.
- Do not rely on URL validation at endpoint creation alone.
- Delivery workers must reach the internet only through a dedicated egress path, never while also attached to the private network that hosts PostgreSQL/Redis; the denylist must include container-network subnets and the Docker DNS resolver (`127.0.0.11`). See ADR-013.
- Implemented (T031, ADR-026): the worker sends only through the Smokescreen egress proxy, which checks and connects to the same resolved address; HTTPS on ports 443 and 8443 only; no redirects; one deadline per request; bounded, never decompressed responses. On a server, a firewall limits the proxy to those ports and DNS (ADR-047).
- Tested (T040, ADR-037): changing, mixed and alias DNS answers and redirects never reach an internal server through the deployed proxy image and policy. On a server, the proxy asks public DNS servers only, or customers could find out which internal names exist (ADR-047).

### Webhook signatures
- Verify signatures against exact raw bytes.
- Use constant-time comparisons.
- Validate timestamps and tolerance where provider scheme supports them.
- Implement provider-specific adapters; do not assume one header or algorithm works for every provider.
- Reject invalid signatures according to endpoint/provider configuration.
- Implemented (T021, T041, ADR-021, ADR-036): opt-in per endpoint, for Stripe, GitHub and Shopify. Requests without a valid signature get `401` and are not stored. If a signature cannot be checked, the request is refused, never accepted. Only a dashboard session can change the check. GitHub and Shopify sign no time or delivery ID, so a genuine request can be resent under a new ID.

### Secrets and sensitive data
- Encrypt endpoint signing secrets using authenticated encryption and a managed/rotatable key. Implemented in T042 (ADR-034): AES-256-GCM, bound to owner, endpoint and row; only the API and the worker hold `ENCRYPTION_KEYS`. Secrets are shown once, and only a dashboard session may create, replace or remove them. A delivery that cannot be signed is not sent.
- Redact `Authorization`, `Cookie`, `Set-Cookie`, `X-API-Key`, and configured sensitive fields in UI/logs. The events API hides the values of signature, token and key headers, and shows payloads to dashboard sessions only, never to API keys (ADR-032). Implemented in T043 (ADR-038): secrets in query strings, JSON and form bodies and stored answers are hidden by field name when shown. Customers can add field names for each endpoint (T049, ADR-057).
- Treat destination URLs as potentially secret-bearing.
- Preserve original request material securely only as required for replay; define retention and access policy.
- Never log full payloads by default.

### Abuse controls
Apply distributed rate limits and account quotas to login, registration, ingestion, endpoint creation, and manual replay. Enforce request body/header limits at both Nginx and application levels. Implemented in T044 (ADR-033), and daily limits per customer in T047 (ADR-056). Known risk: whoever learns one capture address without signature checks can use up the account's whole day, for all its endpoints. Remedy: replace the address, and raise that customer's limit for the day (`docs/deployment.md`).

### Operations
- Keep PostgreSQL and Redis private; expose only Nginx publicly.
- PostgreSQL roles: schema owner (migrations), DML-only app role, and a dispatcher role limited to `outbox` columns and read-only event, endpoint and account state (ADR-024, ADR-029): no payloads, headers, destinations or emails, no inserts, deletes or DDL. The sweeper role (ADR-027) reads event, endpoint and account state and inserts `outbox` records: no payloads, headers or destinations, no updates, deletes or DDL.
- Metrics (ADR-042) are served on a port that is not published and that Nginx does not forward to, and name no customer, event, endpoint or path. The monitor's role reads states and times only. Grafana needs a password, listens on this computer only and shares no network with the application.
- Redis (ADR-023): per-service ACL users with `default` disabled. `wg_api` may only `PING`. `wg_worker` is limited to `~wg:celery:*` with no channels, no `@dangerous`, no key enumeration or `SELECT`, and no scripting except `EVALSHA`/`SCRIPT LOAD` (an accepted risk, see ADR-023). `wg_dispatcher` (ADR-024) may only `PING` and `LPUSH` to the delivery queue key (write-only); it cannot read, count, consume or delete messages. Passwords are stored only as SHA-256 hashes and never appear on argv.
- Celery accepts JSON only (no pickle). Task messages carry event IDs only. Celery's own log records are sanitised, because task arguments and message bodies are attacker-influenced for anyone with broker write access.
- Store secrets in environment/secret manager, never source control.
- Encrypt backups; test restoration.
- Use least-privilege service accounts and container permissions. Use a separate schema-owner database role for migrations (`MIGRATION_DATABASE_URL`) and a DML-only role for the application.
- The dispatcher and the worker have their own database roles, limited to the columns their claims use (ADR-024, ADR-025). Task messages are hints: tenant and state always come from PostgreSQL.
- Restrict `/health/ready` to internal callers at the ingress (it uses a pooled DB connection).
- Audit endpoint changes, pause/resume, replay, and key revocation. Logins and logouts are audited too; failed logins are logged (ADR-040). Records are kept for one year; no service can delete younger ones (ADR-051).

## Security test matrix
See `testing.md`. SSRF tests must include DNS rebinding, IPv6, redirect chains, and metadata addresses. Review outbound transport implementation before production.
