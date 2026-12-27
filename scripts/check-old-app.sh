#!/usr/bin/env bash
# During a deployment the previous version of the application runs on the new database schema.
# Runs the integration tests of the previous version with the migrations of this one (T063).
# It does not see narrower rights of the database roles, because the tests connect as the owner.
# Usage: scripts/check-old-app.sh [previous commit] [pytest arguments]
# The previous commit is HEAD^1 by default: main, for a merge commit. Only committed changes
# count. Needs uv, and TEST_DATABASE_URL and TEST_REDIS_URL (or Docker). The database must be
# empty: after a run with other migrations, create it again.
set -euo pipefail

cd "$(dirname "$0")/.."
OLD="$(git rev-parse --verify "${1:-HEAD^1}^{commit}")"
NEW="$(git rev-parse HEAD)"
[ $# -eq 0 ] || shift

if git diff --quiet "$OLD" "$NEW" -- backend/migrations; then
  echo "No change to the migrations since $OLD: nothing to check."
  exit 0
fi

WORK="$(mktemp -d)"
cleanup() {
  status=$?
  git worktree remove --force "${WORK:?}/old" || true
  rmdir "${WORK:?}" || true
  exit "$status"
}
trap cleanup EXIT
git worktree add --quiet --detach "$WORK/old" "$OLD"
git -C "$WORK/old" checkout --quiet --no-overlay "$NEW" -- backend/migrations

cd "$WORK/old/backend"
unset VIRTUAL_ENV
uv sync --quiet
echo "Tests of $OLD with the migrations of $NEW:"
# Not the tests of the migrations themselves, which compare the schema with the models, nor those
# of the egress proxy, which use no database.
uv run pytest -m integration -q --ignore=tests/integration/test_migrations.py \
  --ignore=tests/integration/test_egress_proxy.py --ignore=tests/integration/test_hostile_dns.py "$@"
