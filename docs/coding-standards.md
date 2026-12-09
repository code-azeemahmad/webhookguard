# Coding Standards

## General
- Prefer explicit, typed, small modules and functions.
- Keep business logic out of FastAPI route handlers and Celery task wrappers.
- Avoid hidden side effects and global mutable state.
- Add dependencies only when justified and pinned.
- Use UTC-aware timestamps and UUID identifiers consistently.

## Backend
- Python type hints for public functions and service interfaces.
- SQLAlchemy 2.x typed mappings and explicit transaction boundaries.
- Pydantic v2 schemas at API boundaries; do not expose ORM objects directly.
- Repositories encapsulate persistence; services enforce business invariants.
- Tenant-owned models use the `TenantOwned` mixin and are reached only through `TenantScopedRepository` subclasses built from a `TenantContext` (`CurrentTenant`/`SessionTenant`). Never query a tenant-owned model directly from services or routers. Unscoped lookups (credential hash, capture token) go in a separately named class with a docstring saying why (ADR-017).
- A new resource family must register in `tests/integration/test_tenant_isolation.py` (`RESOURCE_FAMILIES`); the route guard fails until it does.
- Use domain-specific exceptions mapped to stable API error codes.
- Never hold a DB transaction open while making outbound network calls.
- Avoid unbounded response reads; cap body excerpts.
- Validator error messages must never include the rejected value (they are returned to clients).
- Log route templates, not concrete paths (capture tokens live in paths).
- Use async/sync execution consistently with the chosen FastAPI and Celery model.

## Frontend
- TypeScript strict mode.
- Reusable components with clear props and accessible semantics.
- Keep API response types centralized/generated where practical.
- TanStack Query owns server-state caching; avoid duplicative global state.
- Validate forms with Zod and show actionable errors.
- Never trust frontend authorization or hide-only controls.

## Database
- All schema changes via Alembic.
- Include constraints and indexes with migrations.
- Migrations should be backward-compatible for rolling deployments where feasible.
- Add indexes based on query patterns and verify with query plans.

## Quality
- Ruff format/lint; Mypy; Pytest.
- Test failure paths and concurrency, not only happy paths.
- Avoid flaky time-dependent tests; inject clocks/randomness where useful.
- Update docs and project status in the same change.
