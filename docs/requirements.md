# Requirements — WebhookGuard

Priority labels: **P0** required for MVP correctness; **P1** production-readiness; **P2** later enhancement.

## Functional requirements
- FR-01 (P0): Users can register, log in, log out (server-side session revocation), and retrieve their current profile. Sessions extend on activity; no refresh endpoint (ADR-015). No email verification or password reset in the MVP.
- FR-02 (P0): Users can create and revoke API keys. Plaintext keys are shown only at creation; only hashes are stored. Keys have full API access except what only a session may do: key management, changing a destination (ADR-033), signing secrets (ADR-034) and new capture tokens (ADR-035). Keys have optional expiry up to 365 days, and manual rotation (ADR-016).
- FR-03 (P0): Users can create, list, retrieve, update, pause, resume, and delete owned endpoints.
- FR-04 (P0): Capture tokens are cryptographically random, high entropy, and stored only as hashes.
- FR-05 (P0): Public ingestion resolves the capture token and rejects missing, invalid, paused, or deleted endpoints.
- FR-06 (P0): Ingestion enforces configurable body/header limits and applicable rate limits.
- FR-07 (P0): Ingestion preserves raw body bytes, method, selected headers, query parameters, content type, and receipt time.
- FR-08 (P0): Deduplication uses a provider event ID when trustworthy; otherwise use an explicitly configured strategy. Identical payloads are not automatically duplicates.
- FR-09 (P0): Event and outbox records commit atomically before success acknowledgement.
- FR-10 (P0): Queue messages contain identifiers only; workers load authoritative data from PostgreSQL.
- FR-11 (P0): Delivery attempts are individually persisted with outcome, status code, duration, bounded response excerpt, and error classification.
- FR-12 (P0): Successful delivery defaults to HTTP 2xx; redirects follow an explicit non-following/validated policy.
- FR-13 (P0): Retry scheduling is persisted in PostgreSQL and uses exponential backoff with full jitter and configurable limits.
- FR-14 (P0): Exhausted events enter a dead-letter state without deleting original data or attempt history.
- FR-15 (P0): Users can list/filter events, inspect event details and attempts, and replay owned events.
- FR-16 (P0): Replay preserves prior history and is represented as a new delivery generation/execution.
- FR-17 (P1): Atomic claims and processing leases prevent concurrent execution and permit crash recovery.
- FR-18 (P1): A sweeper recovers due work, pending outbox records, and expired leases.
- FR-19 (P1): Provider-specific inbound signature verification uses exact raw bytes and constant-time comparison. Implemented (ADR-021, ADR-036).
- FR-20 (P1): Outbound requests can be signed with an endpoint-specific secret.
- FR-21 (P1): Sensitive headers and payload fields are redacted in UI/logs.
- FR-22 (P1): Sensitive secrets are encrypted at rest with rotation support.
- FR-23 (P1): Audit logs record security-relevant user actions.
- FR-24 (P1): Prometheus metrics, structured logs, dashboards, and alerts expose system health. Implemented in T060/T061 (ADR-039, ADR-042); alerts are sent by email (ADR-060).
- FR-25 (P1): Docker-based deployment and automated database backups are documented and tested.
- FR-26 (P2): Team workspaces and advanced analytics.

## Non-functional requirements
- NFR-01 Reliability: PostgreSQL is the source of truth; Redis is not the sole record of event state.
- NFR-02 Delivery semantics: At-least-once; receiving applications must be able to deduplicate using stable event identifiers.
- NFR-03 Security: Tenant ownership enforced on every authenticated resource operation.
- NFR-04 Network safety: SSRF protections enforced at the actual outbound connection boundary.
- NFR-05 Durability: A success acknowledgement is sent only after transaction commit.
- NFR-06 Performance: Ingestion does not wait for destination delivery. Numeric latency/throughput targets remain TBD.
- NFR-07 Scalability: API, worker, and scheduler processes can scale horizontally while sharing PostgreSQL.
- NFR-08 Observability: Metrics avoid unbounded labels such as event, user, or customer IDs.
- NFR-09 Maintainability: Feature-oriented modules, typed interfaces, migrations, and automated tests.
- NFR-10 Privacy: Payload/attempt retention and deletion policies must be configurable before production.
- NFR-11 Compatibility: Version REST routes under `/api/v1`; document webhook forwarding semantics.

## Acceptance criteria
See `PRD.md` Definition of Success and `testing.md` failure scenarios. No numeric SLOs are inferred from the load-test concurrency examples.
