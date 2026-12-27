# Testing Strategy

## Test layers
- Unit: token generation/hash, signature verification, dedupe policy, retry schedule/jitter, header redaction, URL policy, outcome classification, state transitions.
- Integration: FastAPI/PostgreSQL, transactions, Alembic, Redis/Celery, outbox dispatcher, delivery persistence, retry scheduling.
- Security: auth, tenant isolation, invalid/expired keys, signature replay, SSRF, redirects, DNS rebinding, request limits, rate limits, secret redaction.
- End-to-end: user registration → endpoint creation → provider request → durable event → delivery → attempt inspection → replay. In a real browser: `scripts/journey.sh` (ADR-058).
- Load: k6 ingestion RPS/latency, concurrent delivery, worker throughput, DB pool, queue depth, retry backlog.

## Critical failure-injection scenarios
1. Destination unavailable.
2. Destination timeout.
3. Destination returns 500.
4. Redis unavailable after event/outbox commit.
5. Worker crashes after claim.
6. Worker crashes after remote server processes request but before success is recorded.
7. Duplicate Celery message.
8. Duplicate inbound provider event.
9. PostgreSQL interruption during transaction.
10. Sweeper recovers expired lease.
11. Two workers race to claim one generation.
12. Outbox dispatcher publishes then crashes before marking published.

Where each one is tested (`backend/tests/integration/`):

| Scenario | Tests |
|---|---|
| 1, 2 | `test_failure_injection.py`: the egress proxy reports a failed connection (502), and a timeout; then recovery |
| 3 | `test_delivery.py` |
| 4 | `test_outbox_dispatcher.py`: broker outage, then recovery |
| 5 | `test_delivery.py`, `test_sweeper.py` |
| 6 | `test_failure_injection.py`: a worker process is killed after the destination got the request |
| 7 | `test_failure_injection.py`: eight workers get the same message, one request is sent |
| 8 | `test_dedupe.py` |
| 9 | `test_failure_injection.py`: PostgreSQL ends the connection at the commit of a capture, of a claim, and of an outcome |
| 10 | `test_sweeper.py`, `test_failure_injection.py` |
| 11 | `test_delivery_claims.py` |
| 12 | `test_outbox_dispatcher.py` |

`test_failure_injection.py` also runs dispatchers, sweepers and workers together while messages get lost or doubled, destinations fail, workers stop before saving the outcome and connections drop. Every event must be delivered, and the attempt history must match the requests exactly.

## Required assertions
- No 2xx acknowledgement before durable commit.
- Duplicate inbound event does not create duplicate logical event under configured dedupe key.
- A worker crash after remote processing may cause repeat delivery; document at-least-once behavior.
- Every attempt number is unique within event generation.
- Event transitions are valid and atomic.
- Retry due time is stored in PostgreSQL.
- Expired leases become eligible through the same claim mechanism.
- No cross-tenant read, update, replay, or delete succeeds.
- No prohibited network destination is reachable through outbound delivery.
- Sensitive headers/secrets do not appear in logs or dashboard responses.

## Test infrastructure
Rate limits and the limit per destination host are covered by `tests/integration/test_rate_limits.py` and `test_destination_host_limit.py`; the Nginx limits by `scripts/compose-smoke.sh`.

Scenario 4 (broker outage, then recovery) and scenario 12 (publish, then crash before marking) are covered by `tests/integration/test_outbox_dispatcher.py`, along with racing dispatchers, stale claims and lease expiry. Use real PostgreSQL and Redis containers for critical integration tests. Worker tests run an embedded Celery worker against Redis carrying the deployed ACL rules (`tests/redis_acl.py` applies `infrastructure/redis/acl.rules` with `ACL SETUSER`; the `redis_acl_urls` fixture gives per-user URLs). SQLite and mocks may be used for isolated unit tests but are not substitutes for concurrency/transaction integration coverage.

Real sending (T032) is covered by `tests/integration/test_delivery.py`: real PostgreSQL, and a TLS receiver behind a small CONNECT proxy (`tests/tls_receiver.py`). It checks the exact request, each outcome, the attempt limit, proxy outages, lost workers (scenario 5) and stale workers.

**Security matrix (T045):** `tests/integration/test_tenant_isolation.py` tries every operation of the API as another customer, with a session and an API key, and with missing, forged, revoked and deactivated credentials. `tests/unit/auth/test_route_protection.py` tries every change from a foreign site. All take the operations from the OpenAPI schema, so a new one cannot be forgotten.

Reading events (ADR-032) is covered by `tests/integration/test_events_api.py` (pages, filters, what API keys must not see) and the unit tests of cursors and payloads in `tests/unit/events/`.

Hiding secrets (ADR-038) is covered by `tests/unit/security/test_redaction.py`: names, whole values, previews cut at every position, unchanged text elsewhere, and work that grows only with the size.

Replay (ADR-031) is covered by `tests/integration/test_replay.py`: state, history, queueing, refusals, simultaneous replays, and delivery over real TLS.

The retry schedule (ADR-030) is covered by `tests/unit/delivery/test_retries.py`; `tests/integration/test_delivery.py` covers its effect on events, exhaustion included.

The limit on each tenant's deliveries in progress (ADR-029) is covered by `tests/integration/test_tenant_delivery_limit.py`: racing dispatchers, crashes, lost messages, held events, fairness, and a check that the query reads neither backlogs nor history.

Scenario 10 (expired lease) is covered by `tests/integration/test_sweeper.py`: a worker crashes after its claim, Celery redelivers at once and is refused, and after the lease expires the sweeper and dispatcher bring the event back as attempt 2. It also covers lost messages, held and deleted endpoints, resend intervals, fairness between tenants, and parallel sweepers. The smoke test makes a retry due in the running stack and waits for the sweeper to bring it back to a worker.

Signing (ADR-034) is covered by `tests/integration/test_signing.py`: the routes, simultaneous rotations, signatures checked as a receiver would over real TLS, secrets that cannot be decrypted, and changing the encryption key. `tests/unit/signing` checks a signature against a value computed with `openssl`. The smoke test shows that the deployed worker's database role and key can read a secret; its destination does not resolve, so no signed request leaves the stack.

Checking signatures (ADR-036) is covered by `tests/integration/test_verification.py`: genuine, forged and old requests for each provider, requests that cannot be checked, duplicates, replacing secrets, and a capture that waits for a change of the settings. `tests/unit/verification` covers several secrets at once. The smoke test sends a forged capture through Nginx.

Metrics (ADR-042): `tests/integration/test_monitoring_state.py` checks what the monitor counts, `tests/unit/test_metrics.py` that every metric used in an alert or the dashboard exists. `scripts/check-monitoring.sh` tests the alerts with `promtool`. The smoke test stops the worker and waits for the alert.

Hostile DNS answers (ADR-037) are covered by `tests/integration/test_hostile_dns.py`: the deployed proxy image and policy, a DNS server whose answers change or mix public and internal addresses (`tests/hostile_world.py`), and an internal server that must never be contacted. The tests create a Docker network with the public range `11.99.99.0/24` and remove it afterwards. `tests/integration/test_egress_proxy.py` covers fixed addresses.

## Load scenarios
The source plan suggests 100, 500, and 1,000 concurrent request scenarios plus sustained traffic and failure injection. These are test scenarios, not guaranteed throughput. `tests/load/run.sh` runs them, and `docs/load-baseline.md` has the measured numbers and what they leave out. Numeric SLOs are still to be decided.
