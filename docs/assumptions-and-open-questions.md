# Assumptions and Open Questions

## Scope and evidence
This package is based on the supplied 2,325-line WebhookGuard implementation plan. No existing source-code repository, database, design files, API specification, or deployment environment was supplied. Therefore no codebase audit or implementation-state verification has been performed.

## Explicit assumptions
1. MVP is single-user-account per tenant; team workspaces are deferred because the plan lists them as a later feature.
2. PostgreSQL is the sole authoritative store for events and delivery state.
3. Delivery semantics are at-least-once.
4. HTTP 2xx is the default success condition.
5. Automatic redirects are disabled unless a future explicit safe policy is approved.
6. JSON serialization is used for Celery task messages; payloads are fetched from PostgreSQL by ID.
7. The initial dashboard is responsive and developer-focused; visual brand tokens are not specified.
8. Docker Compose is the initial deployment target; Kubernetes is out of scope.
9. The initial maximum body size example of 1 MB is a configurable starting value, not a fixed provider compatibility guarantee.
10. Time estimates and load scenarios in the source plan are planning inputs, not service-level commitments.

## Decisions needed before production
- ~~Are organizations/workspaces required from first release, or is one user the tenant?~~ Resolved: the user is the tenant for the MVP (ADR-017).
- How does an owner release a dedupe key that was claimed by a forged or wrong request (purge the event, or release the key alone)? On endpoints that do not check signatures, anyone holding the capture URL can claim a key first (ADR-022). Decide with retention/replay work (T034).
- What is the policy for unsigned providers? (Missing provider event IDs: stored as new, ADR-022.) ~~Should a missing, invalid or expired signature reject the capture or store it flagged?~~ Resolved: reject with `401` (ADR-036).
- ~~Should HTTP destinations be prohibited, or allowed only by explicit opt-in?~~ Resolved: HTTPS only (ADR-018).
- ~~How long are webhooks and attempts kept?~~ Resolved: 30 days (ADR-050); audit records one year (ADR-051).
- Are request payloads encrypted at rest beyond database/disk encryption?
- What are numeric availability, latency, throughput, and recovery objectives? Measured numbers to start from: `docs/load-baseline.md`.
- ~~What are per-tenant rate limits?~~ Resolved: ADR-033; daily limits: ADR-056.
- May webhooks to addresses without signature checks use up the whole daily limit of an account, or only a part of it, such as 80%? (ADR-056)
- ~~What is the authentication/session model and frontend token storage strategy?~~ Resolved: ADR-015 (server-side sessions, no refresh, no email recovery in MVP). Still open: final session idle/absolute lifetimes.
- ~~What will it run on?~~ Resolved: one Linux server with Docker Compose (ADR-046) on AWS, and the dashboard on Cloudflare (ADR-059). Domain: `webhookguard.azeemahmad.me`, with the API on `api.webhookguard.azeemahmad.me`. Alerts: by email through Healthchecks.io (ADR-060). Still open: secrets manager.
- ~~What are endpoint deletion, pause semantics?~~ Resolved: pause holds deliveries; delete is soft (ADR-018). Replay: ADR-031. Still open: event cancellation.
- ~~Destination port policy?~~ Resolved: only 443 and 8443 (ADR-026).
- Confirm provisional endpoint limits (100 per user; 1–20 attempts; 1–30 s timeout) and that destination URLs with credentials (userinfo) are rejected (ADR-018).
- ~~What happens to undelivered events when an account is deactivated?~~ Resolved: held until reactivation (ADR-026).
- Is billing part of the initial commercial MVP?
- Will any environment (e.g. staging) sit behind HTTP Basic or SSO at the edge? If so, the edge must strip `Authorization` before the API (ADR-016), or ADR-016's rule that any `Authorization` header is the credential must be revisited.
- Confirm the provisional limit of 25 unrevoked API keys per user (ADR-016).

## Claude Code instruction
Do not silently resolve these questions. For implementation blockers, propose a small set of options with trade-offs and ask for approval. For non-blocking defaults, document the assumption in `docs/decisions.md`.
