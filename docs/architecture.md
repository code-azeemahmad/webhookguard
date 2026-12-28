# Architecture — WebhookGuard

## Architectural style
Use a modular monolith with independently runnable processes: FastAPI API, Celery worker, scheduler/sweeper, and outbox dispatcher. They share PostgreSQL. Redis transports task notifications and may support rate limiting/cache, but is never authoritative for event state.

## Logical flow
```mermaid
flowchart TD
  P[Webhook provider] --> N[Nginx]
  N --> A[FastAPI ingestion]
  A --> V[Validate token, limits, signature, dedupe]
  V --> T[(PostgreSQL transaction)]
  T --> E[Event + Outbox]
  A -->|2xx after commit| P
  E --> D[Outbox dispatcher]
  D --> R[(Redis broker)]
  R --> W[Celery worker]
  W --> C[Atomic claim + lease]
  C --> S[Delivery service]
  S --> X[SSRF-safe outbound HTTP client]
  X --> U[Customer destination]
  S --> T
  Q[Sweeper / scheduler] --> T
```

## Process responsibilities
- API: authentication, tenant-scoped CRUD, ingestion, event queries, replay requests, health endpoints.
- Worker (implemented, ADR-025, ADR-026, ADR-028): claim the event, record the attempt and load the payload in one transaction; send through the egress proxy with no transaction open; record the outcome and the next state in another. Failures are retried with exponential backoff, full jitter and `Retry-After`, except `410` and blocked destinations (ADR-030).
- Dispatcher (implemented, ADR-024): claim due outbox records under a 120 s lease and claim token, with tenants taking turns and each limited to `TENANT_DELIVERY_LIMIT` deliveries in progress (ADR-029), publish event IDs outside any transaction, mark each published under the same token; failed publishes back off per record and process-wide (1 s doubling to 60 s, jittered) and are retried forever. Runs with its own database role (outbox columns and event state) and a push-only Redis user. Duplicate publication is possible after a crash and is tolerated.
- Sweeper (implemented, ADR-027): every 5 s, find pending events, due retries and expired leases that have no message on its way, and add an outbox record for each. Tenants take turns. It never changes an event: recovery goes through the dispatcher and the same atomic claim. Unpublished outbox records are the dispatcher's own to retry (ADR-024). Runs with its own database role and without Redis.
- Frontend (shell implemented, ADR-041): dashboard and management UI. Its server only serves pages; the browser calls the API, in production on another host (ADR-059), and the backend remains authoritative for permissions and filtering.

## Module boundaries
- `auth`: users, sessions/tokens, API keys.
- `endpoints`: endpoint lifecycle and capture token.
- `ingestion`: raw request capture, signature verification, dedupe, durable commit.
- `events`: event queries, status transitions, replay generations.
- `delivery`: claims, HTTP forwarding, outcome persistence.
- `retries`: retry classification and schedule calculation.
- `analytics`: aggregate queries.
- `security`: authentication, encryption, SSRF, redaction, signature adapters.
- `workers`: Celery app, tasks, outbox dispatcher, sweeper.

Business rules belong in services, data access in repositories, and transport concerns in routers/tasks.

## Reliability invariants
1. Event and outbox record are committed in one PostgreSQL transaction.
2. Queue messages contain IDs, not payloads.
3. Every delivery generation has atomic claim semantics and unique attempt numbering.
4. PostgreSQL owns next-attempt scheduling.
5. Delivery is at-least-once; a crash after remote success but before local commit can cause duplicate delivery.
6. The stable event ID is forwarded (`X-WebhookGuard-Event-Id`) to enable receiver-side idempotency.
7. Worker and sweeper use the same claim mechanism; neither may bypass it.

## Data flow and state
Event states (ADR-025): `pending`, `processing`, `retry_scheduled`, `delivered`, `dead`, `cancelled`, with explicit transition validation in `app/modules/events/states.py`. A replay (ADR-031) starts the next generation of a `delivered` or `dead` event and queues it; earlier attempts are kept. Pausing an endpoint holds its undelivered events; deleting it cancels them; an attempt already in flight finishes (ADR-018).

## Deployment topology
Nginx is the only internet-facing entry point. API and, in development, frontend are upstreams; in production the frontend runs on Cloudflare (ADR-059). PostgreSQL and Redis stay on private networks. The worker reaches destinations only through the egress proxy, on a separate internal network (ADR-026). API, worker, scheduler, dispatcher, Prometheus, and Grafana are separate Compose services as operationally required. The monitor reads the state of deliveries from PostgreSQL for Prometheus; nothing depends on it (ADR-042).

## Scaling
Scale API replicas independently from workers. Scale worker concurrency based on destination latency and database capacity. Use bounded DB pools, Celery prefetch limits (implemented: prefetch 1, late acks, JSON only, `wg:celery:` key prefix, no remote control; ADR-023), queue separation only when workload isolation justifies it. Do not introduce microservices or Kubernetes without measured need.
