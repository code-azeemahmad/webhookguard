# Claude Code Project Instructions — WebhookGuard

## Mission
Build WebhookGuard as a secure, multi-tenant webhook reliability SaaS. The product's core promise is durable ingestion, recoverable asynchronous delivery, transparent attempt history, and safe outbound networking.

## Required context
Before changing code:
1. Read `docs/PRD.md`, `docs/requirements.md`, `docs/architecture.md`, `docs/decisions.md`, and `docs/roadmap.md`.
2. Read the relevant detailed document for the task: `database.md`, `api.md`, `security.md`, `design.md`, `testing.md`, or `deployment.md`.
3. Inspect the existing implementation and tests. The code and migrations are the source of truth for implemented behavior; documentation is the intended specification.
4. Check `project-management/tasks.md` and `progress.md`.

## Non-negotiable engineering rules
- Use a modular monolith. Keep API, worker, scheduler/sweeper, and dispatcher as separate processes where operationally useful, not separate microservices.
- PostgreSQL is authoritative for event state, attempts, schedules, leases, and outbox records. Redis is transport/cache only.
- Never acknowledge ingestion until the event and outbox record have committed in one database transaction.
- Use at-least-once delivery semantics. Never promise exactly-once network delivery.
- Claim work atomically in PostgreSQL. Use leases, unique attempt numbers, and idempotent task handling.
- Preserve exact raw request bytes. Do not parse and reserialize before storing or signature verification.
- Every tenant-owned resource query and mutation must enforce ownership in the service/repository layer.
- Enforce SSRF controls at the outbound connection boundary, not only when a URL is saved. Validate DNS results, prevent rebinding, disallow unsafe redirects, and apply network egress restrictions.
- Do not log credentials, signing secrets, full authorization headers, or unrestricted payloads.
- Do not add dependencies or change architecture without a clear need and documented decision.

## Workflow
- Work in small, reviewable tasks; do not implement the whole product in one pass.
- Inspect existing code before editing; preserve unrelated behavior.
- Add/update tests with every behavior change. Prefer real PostgreSQL and Redis for critical integration tests.
- Run relevant format, lint, type-check, unit, integration, and security tests.
- Update `project-management/tasks.md`, `progress.md`, and `changelog.md` as appropriate.
- Update the relevant docs and `docs/decisions.md` when behavior or architecture changes.
- If a requirement is ambiguous or security-sensitive, stop and record the question rather than silently inventing behavior.

## Definition of done
A task is done only when acceptance criteria are met, tests pass, security implications are reviewed, and documentation/status are synchronized. The overall product is not done until `docs/PRD.md`'s end-to-end acceptance criteria are demonstrated, including failure injection and crash recovery.

## Documentation index
- Product: `docs/PRD.md`, `docs/requirements.md`
- Design: `docs/architecture.md`, `docs/tech-stack.md`, `docs/database.md`, `docs/api.md`
- Safety/quality: `docs/security.md`, `docs/testing.md`, `docs/coding-standards.md`
- Delivery: `docs/roadmap.md`, `docs/implementation-plan.md`, `docs/deployment.md`
- Decisions/open items: `docs/decisions.md`, `docs/assumptions-and-open-questions.md`
- Project status: `project-management/tasks.md`, `progress.md`, `changelog.md`

## Skills and agents
Use project skills in `.claude/skills/` when applicable. Delegate focused reviews to `.claude/agents/` when supported by the active Claude Code environment. These files are project resources; they do not install external plugins or configure MCP servers by themselves.
