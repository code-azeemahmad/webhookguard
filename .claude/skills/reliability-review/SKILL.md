---
name: reliability-review
description: Evaluate WebhookGuard event durability, outbox processing, worker claims, retry scheduling, leases, replay, and crash recovery.
---

# Reliability review checklist

- Is the event committed with its outbox row in one PostgreSQL transaction?
- Does ingestion return success only after commit?
- Do broker messages contain identifiers only?
- Can duplicate publication safely occur?
- Is there one atomic claim path shared by workers and sweeper?
- Are attempt numbers unique within a delivery generation?
- Is retry scheduling authoritative in PostgreSQL?
- Are leases recoverable after worker termination?
- Does replay preserve prior attempts and create a new generation?
- Are ambiguous remote outcomes treated as at-least-once, not exactly-once?
- Are failure-injection tests present for broker outage, worker crash, duplicate tasks, and DB interruption?

Report gaps with file references and proposed tests. Do not change the delivery semantics without an ADR.
