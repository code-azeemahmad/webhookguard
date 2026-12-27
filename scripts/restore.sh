#!/usr/bin/env bash
# Puts the newest backup into the empty database of a new server (ADR-049). Afterwards run
# scripts/deploy.sh. Steps: docs/deployment.md, "Restoring after a loss".
# Usage: scripts/restore.sh
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck source=scripts/rollout.sh
. scripts/rollout.sh

dc() { docker compose -f docker-compose.yml -f docker-compose.production.yml "$@"; }

[ -f .env ] || { echo "FAIL  no .env" >&2; exit 1; }
dc build --quiet backup
restore_backup || { echo "FAIL  not restored" >&2; exit 1; }
echo "PASS  the newest backup is restored. Now run scripts/deploy.sh"
