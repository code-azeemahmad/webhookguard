# Project Progress

## Current state
- Milestone 0 complete: repository inspected; baseline was documentation-only (see `docs/reconnaissance.md`).
- Milestone 1 started: backend skeleton (T002) implemented with tests.

## Current milestone
**Milestone 1 — Backend foundation** (T001–T005 done; milestone complete pending first green CI run on GitHub). Next: T006, then Milestone 2 (T010) once the session/JWT decision is made.

## Session log
| Date | Work | Verification |
|---|---|---|
| 2026-12-08 | Generated project specification and Claude Code guidance from provided plan | Documentation package created; application runtime not available |
| 2026-12-08 | **T001** reconnaissance: inventory, gap matrix, 7 spec inconsistencies, blockers → `docs/reconnaissance.md`; ADR-009 (uv, Py 3.12), ADR-010 (async API / sync worker) | Docs only |
| 2026-12-08 | **T002** backend skeleton: `backend/pyproject.toml` + `uv.lock`; `app/main.py` factory; `app/common/{config,logging,errors,envelope}.py`; `GET /health`; empty `/api/v1` router; root `.gitignore`. No migrations or API contract changes beyond `/health`. | `uv run ruff format --check .`, `ruff check .`, `mypy` (strict) clean; `pytest --cov`: 38 passed, 98% coverage; uvicorn smoke test `/health` → 200 envelope |
| 2026-12-08 | **T002 review fixes** (code-reviewer: 3 HIGH, 6 MEDIUM, 6 LOW). Fixed: settings errors leaked raw env values (`hide_input_in_errors`); redaction missed Starlette `Headers`, raw ASGI header pairs, pydantic models and secret-like keys (now substring match on normalized keys); 500 path re-raised to uvicorn → duplicate unredacted traceback (now `UnhandledErrorMiddleware`); uvicorn loggers bypassed JSON formatter and access log would record capture tokens (rerouted / disabled); 500 log used concrete path (now route template); `create_app` replaced root handlers (moved to `app/asgi.py`); `APP_ENV` defaulted to dev (now required); blank secrets accepted; error codes depended on `HTTPStatus` names; log extras could spoof core fields; non-standard status crashed handler. Deferred with tracking: exception-message redaction (T003/T061), correlation middleware ordering (T061). ADR-011 added. | ruff/format/mypy clean; `pytest --cov`: 69 passed, 95% coverage; `uvicorn app.asgi:app --no-access-log` smoke: `/health` 200, uvicorn logs emitted as JSON; startup without `APP_ENV` fails; production startup with partial secrets fails without printing values |

| 2026-12-08 | **T003** database foundation: `app/db/{base,engine,session,health}.py`, `app/models/` registry, lifespan-managed async engine, `GET /health/ready` (DB check, 503 `NOT_READY`), Alembic (`alembic.ini`, `migrations/env.py`, `migrations/locking.py`, empty baseline `0001`). Found during implementation: PostgreSQL echoes rejected values in error text despite `hide_parameters` → log formatter now withholds exception messages outside dev/test. | ruff/mypy clean; 97 tests pass against real PostgreSQL 16 (testcontainers) |
| 2026-12-08 | **T003 review fixes** (code-reviewer: 2 HIGH, 5 MEDIUM, 8 LOW). Fixed: tests read ambient env (autouse isolation + `get_settings.cache_clear`); migration tests downgraded the shared DB (now throwaway per-test DB; `TEST_DATABASE_URL` must be a `*_test` DB); transaction convention conflicted with autobegin (documented commit-explicitly rule + test); no migration lock (advisory lock + `lock_timeout`); `sslmode` broke asyncpg (translated to `ssl`); missing connect/statement/idle-in-transaction timeouts; migrations required all app secrets (`MIGRATION_DATABASE_URL`, no secret validation); offline mode received the password; dead ini logging; readiness 500 without lifespan; async error-log coverage. Deferred: readiness ingress restriction (T004), schema-at-head fixture and server-default comparison (T010). | ruff/mypy clean; `pytest --cov`: 117 passed, 97% coverage; suite also passes with `DATABASE_URL`/`APP_ENV=production` exported; `pytest -m "not integration"`: 103 passed without Docker; `alembic upgrade head --sql` emits JSON logs and no credentials |

| 2026-12-08 | **T004** local stack: `backend/Dockerfile` (multi-stage uv, non-root), `docker-compose.yml` (postgres, redis, migrate, api, nginx), `infrastructure/nginx/{nginx.conf,proxy_headers.conf,templates/}`, `infrastructure/postgres/init/01-roles.sh`, `.env.example`, `scripts/compose-smoke.sh`; Redis client + readiness (`app/common/{redis_client,checks}.py`); `migrations/privileges.py`. | 126 tests pass; smoke test 12/12 |
| 2026-12-08 | **T004 security review fixes** (security-reviewer: 2 HIGH, 5 MEDIUM, 9 LOW). Fixed: client IP spoofable via `X-Forwarded-For` with `--forwarded-allow-ips '*'` (Nginx overwrites XFF; API trusts only Nginx's fixed IP); Nginx error_log leaked capture tokens on buffered bodies/413/5xx and spilled bodies to disk (in-memory buffers, `crit` on capture path, `error` globally); API had internet egress (network split public/proxy/backend); Host-header poisoning (default 444 server, stripped forwarding headers); body limit duplicated (templated from `MAX_REQUEST_SIZE`); role privileges (no TEMP, no other DBs, no default EXECUTE, `alembic_version` writes revoked); Redis password on argv (tmpfs config, `noeviction`); placeholder secrets accepted in production; container hardening (read-only, cap_drop, no-new-privileges, unprivileged Nginx 1.28); underscore headers dropped; smoke-script SIGPIPE/argv/image-tag issues; unguarded `TEST_REDIS_URL`; `.dockerignore` gaps. Deferred with tracking: rate limits (T044), Redis ACL user (T024), egress proxy (T031), file secrets/digests/internal readiness port (T064). ADR-013. | ruff/mypy clean; `pytest --cov`: 132 passed, 97% coverage; `scripts/compose-smoke.sh`: 16/16 checks pass (incl. no API egress, no token in Nginx error log on 413/5xx, read-only rootfs, role privilege matrix); clean teardown verified |

| 2026-12-08 | **T005** CI baseline: `.github/workflows/ci.yml` (lint, test with PostgreSQL/Redis services, security, smoke), `.github/dependabot.yml`, root `Makefile`. Review (security-reviewer: 0 HIGH, 3 MEDIUM, 6 LOW) fixed: all images digest-pinned with literal Dockerfile `FROM`s and uv pinned to CI's version; Dependabot cooldowns, majors separate, Compose ecosystem added; pip-audit + zizmor job; uv cache saved only on push; no double unit-test run; workflow security invariants documented. Deferred: image publish/scan/attestation and migration-compat checks (T063), environments (T064), branch protection (T067), Python patch pin (T068). ADR-014. | actionlint clean; zizmor (pedantic) no findings; pip-audit: no known vulnerabilities; action SHAs verified against peeled tags; CI test job reproduced locally with service containers (116 unit + 16 integration, combined coverage 97%); coverage gate proven to fail at 100%; `make check` and `make smoke` (16/16) pass. Not yet run on GitHub-hosted runners. |

### T002 notes
- Security: secrets (`DATABASE_URL`, `REDIS_URL`, `SECRET_KEY`) are `SecretStr`; staging/production fail fast if missing or `SECRET_KEY` < 32 chars; validation errors never echo input; 500s return a generic message; OpenAPI/docs disabled in production; log formatter redacts Authorization/Cookie/Set-Cookie/X-API-Key/Proxy-Authorization.
- Provisional default: `DEFAULT_RETRY_LIMIT=8` (no value specified in docs; revisit in T013/T033).
- Run locally: `cd backend && APP_ENV=dev uv run uvicorn app.asgi:app --no-access-log`.
- Next: T004 (Compose with PostgreSQL/Redis, Nginx, `.env.example`). Done — see T004 rows.

### T003 notes
- Integration tests: `cd backend && uv run pytest` (needs Docker or `TEST_DATABASE_URL` naming a `*_test` DB); unit only: `uv run pytest -m "not integration"`.
- Migrations: `MIGRATION_DATABASE_URL=... uv run alembic upgrade head`.

## Update protocol
For each completed task, record:
- Task ID and summary.
- Files/modules changed.
- Migration/API changes.
- Tests and commands run, including results.
- Security/reliability implications.
- Remaining risks and next task.

Do not mark work complete based solely on code generation; require tests and review.
