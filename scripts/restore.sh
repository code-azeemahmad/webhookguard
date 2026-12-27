#!/usr/bin/env bash
# Puts a backup into the empty database of a new server (ADR-049). Afterwards run
# scripts/deploy.sh. Steps: docs/deployment.md, "Restoring after a loss".
# Usage: scripts/restore.sh            lists the backups
#        scripts/restore.sh latest | ID
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck source=scripts/rollout.sh
. scripts/rollout.sh

dc() { docker compose -f docker-compose.yml -f docker-compose.production.yml "$@"; }

[ -f .env ] || { echo "FAIL  no .env" >&2; exit 1; }
dc build --quiet backup
if [ $# -ne 1 ]; then
  dc run --rm --no-deps -T --entrypoint restic backup snapshots --no-lock --compact
  echo "Choose one: scripts/restore.sh latest | ID"
  exit 0
fi
[[ "$1" =~ ^(latest|[0-9a-f]{8,64})$ ]] || { echo "FAIL  not the ID of a backup" >&2; exit 1; }
restore_backup "$1" || { echo "FAIL  not restored" >&2; exit 1; }
echo "PASS  backup $1 is restored. Now run scripts/deploy.sh"
