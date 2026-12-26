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
- How does an owner release a dedupe key that was claimed by a forged or wrong request (purge the event, or release the key alone)? Until T041 verifies signatures, anyone holding the capture URL can claim a key first (ADR-022). Decide with retention/replay work (T034).
- What is the policy for unsigned providers? (Missing provider event IDs: stored as new, ADR-022.) Also: should a missing, invalid or expired signature reject the capture (`401`) or store it flagged? Decide in T041 (ADR-021).
- ~~Should HTTP destinations be prohibited, or allowed only by explicit opt-in?~~ Resolved: HTTPS only (ADR-018).
- What are payload, attempt, audit, and log retention periods?
- Are request payloads encrypted at rest beyond database/disk encryption?
- What are numeric availability, latency, throughput, and recovery objectives?
- What are per-tenant quotas and rate limits?
- ~~What is the authentication/session model and frontend token storage strategy?~~ Resolved: ADR-015 (server-side sessions, no refresh, no email recovery in MVP). Still open: final session idle/absolute lifetimes.
- Which cloud/VPS, secrets manager, email/notification provider, and domain will be used?
- ~~What are endpoint deletion, pause semantics?~~ Resolved: pause holds deliveries; delete is soft (ADR-018). Still open: event cancellation and replay semantics.
- Destination port policy: allow all ports 1–65535, only 443/8443, or a denylist (e.g. 22, 5432, 6379)? Enforced at connection time in T040 (ADR-018).
- Confirm provisional endpoint limits (100 per user; 1–20 attempts; 1–30 s timeout) and that destination URLs with credentials (userinfo) are rejected (ADR-018).
- What happens to undelivered events when an account is deactivated: hold them until reactivation, or cancel them? Capture is already refused (ADR-020), but claims do not check the account. Decide before T032 (ADR-025).
- Is billing part of the initial commercial MVP?
- Will any environment (e.g. staging) sit behind HTTP Basic or SSO at the edge? If so, the edge must strip `Authorization` before the API (ADR-016), or ADR-016's rule that any `Authorization` header is the credential must be revisited.
- Confirm the provisional limit of 25 unrevoked API keys per user (ADR-016).

## Claude Code instruction
Do not silently resolve these questions. For implementation blockers, propose a small set of options with trade-offs and ask for approval. For non-blocking defaults, document the assumption in `docs/decisions.md`.
