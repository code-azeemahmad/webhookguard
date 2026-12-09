# Milestone 0 — Repository Reconnaissance (T001)

**Date:** 2026-12-08 · **Baseline commit:** `e9ca65c`

## Baseline inventory
| Area | Present | Notes |
|---|---|---|
| Specifications | `docs/*.md`, `project-management/*.md` | Complete planning package |
| Claude Code config | `.claude/settings.json`, agents, skills, hook/MCP/plugin READMEs | No hooks enabled |
| Backend | `backend/{app,migrations,tests/*}/.gitkeep` | Empty placeholders only |
| Frontend | `frontend/.gitkeep` | Empty |
| Infrastructure | `infrastructure/{nginx,prometheus,grafana}/.gitkeep` | Empty |
| Scripts | `scripts/.gitkeep` | Empty |
| Package manifests / lockfiles | — | None |
| CI/CD | — | No `.github/workflows` |
| Docker / Compose | — | None |
| Migrations | — | None |
| `.gitignore` / `.env.example` | — | None |

**Conclusion:** No application code exists. Nothing is overwritten by starting Milestone 1. The target layout in `folder-structure.md` is entirely unimplemented.

## Gap matrix
All functional requirements FR-01 through FR-26 and NFR-01 through NFR-11 are **not implemented**. All roadmap phases 1–12 are **not started**. Implementation begins at roadmap Phase 1 / Milestone 1 (T002).

## Specification inconsistencies
| # | Issue | Resolution |
|---|---|---|
| 1 | `webhook_events` lacks a `current_generation` column, yet `delivery_attempts.generation` and FR-16 require one | Resolve in T030 (generation model) |
| 2 | `folder-structure.md` lists both top-level `tests/` and `backend/tests/` | Backend tests live in `backend/tests/`; top-level `tests/` reserved for cross-service e2e and k6 |
| 3 | `POST /events/{id}/cancel` in `api.md` has no defined semantics | Open question; blocks cancel endpoint in T034 |
| 4 | `/health/ready` requires PostgreSQL/Redis | T002 ships `/health` (liveness); T003 adds `/health/ready` |
| 5 | `.claude/settings.json` allows `pytest *` etc. but not `uv run …` | T006 |
| 6 | No `.gitignore` | Added in T002 |
| 7 | README spells "Fastapi" | T006 |

## Blockers for later tasks (not resolved here)
See `assumptions-and-open-questions.md`.
- Session/JWT/cookie model and CSRF strategy — blocks **T010**.
- Endpoint pause/delete semantics for queued and in-flight work — blocks **T014**.
- Replay/cancel semantics — blocks **T034**.
- Dedupe policy when provider event ID is absent — resolved in ADR-022 (T022).
- HTTP destination policy (HTTPS-only vs opt-in) — blocks **T031/T040**.

## Decisions made during reconnaissance
ADR-009 (uv + Python 3.12) and ADR-010 (async API, sync worker) — see `decisions.md`.
