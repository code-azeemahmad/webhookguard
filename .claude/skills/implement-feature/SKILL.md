---
name: implement-feature
description: Implement one scoped WebhookGuard feature consistently with its requirements, architecture, security invariants, and tests.
---

# Implement a WebhookGuard feature

1. Read `CLAUDE.md` and the relevant `docs/` files.
2. Inspect the current code, tests, migrations, and conventions before editing.
3. Identify affected API contracts, data models, services, workers, UI, and docs.
4. State assumptions and blockers. Ask before changing an unresolved security or product decision.
5. Implement the smallest vertical slice; keep route handlers thin and business rules in services.
6. Add unit and integration tests, including failure paths and tenant checks where applicable.
7. Run relevant format, lint, type-check, and test commands.
8. Review diff for regressions, secret leakage, unsafe network behavior, and migration compatibility.
9. Update `project-management/tasks.md`, `progress.md`, `changelog.md`, and relevant docs.
10. Summarize changed files, tests/results, and remaining risks.
