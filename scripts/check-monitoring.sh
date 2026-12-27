#!/usr/bin/env bash
# Checks the Prometheus configuration and tests the alerts (ADR-042). Requires Docker.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
IMAGE="$(grep -oE 'prom/prometheus:[^[:space:]]+' "$ROOT/docker-compose.yml")"
promtool() {
  docker run --rm --network none --memory 256m -v "$ROOT/infrastructure/prometheus:/etc/prometheus:ro" \
    --workdir /etc/prometheus --entrypoint promtool "$IMAGE" "$@"
}
promtool check config prometheus.yml
promtool test rules alerts.test.yml
