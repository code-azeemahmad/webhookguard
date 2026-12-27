#!/usr/bin/env bash
# Load tests against an isolated Compose stack (T062). See docs/load-baseline.md.
# Usage: tests/load/run.sh [report file]   (Docker with Compose v2; about 8 minutes, 4 GB of memory)
# QUICK=1 only shows that the test itself works: its numbers mean nothing.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
REPORT="${1:-/dev/stdout}"
PROJECT="wg-load-$$"
CUSTOMERS=20
if [ -n "${QUICK:-}" ]; then
  SENDERS="5 5:one" DURATION=5s EVENTS=40
else
  SENDERS="100 100:one 500 1000" DURATION=30s EVENTS=2000
fi
WORK="$(mktemp -d)"
[ -d "$WORK" ] || exit 1
export LOAD_DIR="$WORK"
OCTET=$(( (RANDOM % 200) + 20 ))

rand() { openssl rand -hex 24; }
# Every placeholder gets a value of its own; the encryption key has a format.
while IFS= read -r line; do
  case "$line" in
    ENCRYPTION_KEYS=*) echo "ENCRYPTION_KEYS=load:$(openssl rand -base64 32)" ;;
    *=change-me*) echo "${line%%=*}=$(rand)" ;;
    NGINX_HTTP_PORT=*) echo "NGINX_HTTP_PORT=${LOAD_HTTP_PORT:-18090}" ;;
    WG_PROXY_SUBNET=*) echo "WG_PROXY_SUBNET=10.244.${OCTET}.0/24" ;;
    WG_NGINX_PROXY_IP=*) echo "WG_NGINX_PROXY_IP=10.244.${OCTET}.10" ;;
    BACKEND_IMAGE_TAG=*) echo "BACKEND_IMAGE_TAG=$PROJECT" ;;
    *) echo "$line" ;;
  esac
done < "$ROOT/.env.example" > "$WORK/.env"

dc() {
  docker compose --project-directory "$ROOT" --project-name "$PROJECT" --env-file "$WORK/.env" \
    -f "$ROOT/docker-compose.yml" -f "$ROOT/tests/load/compose.load.yml" "$@"
}
cleanup() {
  status=$?
  if [ "$status" -ne 0 ]; then dc logs --no-color --tail 30 >&2 || true; fi
  dc --profile load down --volumes --remove-orphans >/dev/null 2>&1 || true
  docker image rm "webhookguard-backend:$PROJECT" >/dev/null 2>&1 || true
  rm -f "${WORK:?}/.env" "${WORK:?}/cert.pem" "${WORK:?}/key.pem" "${WORK:?}/tokens.json" \
    "${WORK:?}/k6.log" "${WORK:?}/cpu" "${WORK:?}/report.md"
  rmdir "${WORK:?}" || true
  exit "$status"
}
trap cleanup EXIT

fail() { echo "FAIL  $1" >&2; exit 1; }
# The variables are the container's own.
# shellcheck disable=SC2016
sql() { dc exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -tAc "$0"' "$1"; }
field() { python3 -c 'import json, sys; print(json.loads(sys.argv[1])[sys.argv[2]])' "$1" "$2"; }
k6() {  # NAME=value...: prints one line of JSON
  local arguments=() pair
  for pair in "$@"; do arguments+=(-e "$pair"); done
  dc run --rm --no-deps -T k6 run --quiet --no-usage-report "${arguments[@]}" /capture.js 2>"$WORK/k6.log" \
    || { sed -E 's#/webhooks/in/[^" ]+#/webhooks/in/[REDACTED]#g' "$WORK/k6.log" >&2; fail "k6"; }
}
say() { echo "$1" >> "$WORK/report.md"; }

openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=load" -addext "subjectAltName=DNS:*.example.com" \
  -keyout "$WORK/key.pem" -out "$WORK/cert.pem" 2>/dev/null
chmod 644 "$WORK/key.pem"  # throwaway; the receiver runs as another user
echo '[]' > "$WORK/tokens.json"
# Not the dashboard: nothing here uses it.
dc up --build --detach --wait --wait-timeout 180 nginx worker dispatcher sweeper receiver >/dev/null
dc exec -T api python - "$CUSTOMERS" < "$ROOT/tests/load/seed.py" > "$WORK/tokens.json"

# --- 1. Captures ------------------------------------------------------------------------------
# Straight to the API: Nginx allows one address 100 a second (ADR-033), and we have only one.
# Without deliveries, which would compete for the database.
dc stop worker dispatcher sweeper >/dev/null 2>&1
say "### Captures (one API process, straight to the API, no deliveries)"
say ""
say "| Senders | Stored/s | Median | 95% | 99% | Slowest | Refused (503) | Processor: API / database |"
say "|---|---|---|---|---|---|---|---|"
total=0
for run in $SENDERS; do
  senders="${run%:one}" one="" name="${run%:one}"
  # Captures of one customer share its daily counters (ADR-056).
  [ "$run" = "$senders" ] || { one=1; name="$senders, all to one customer"; }
  echo "captures: $name senders" >&2
  # In the middle of the run. 100% is one processor.
  ( sleep $(( ${DURATION%s} / 2 ))
    docker stats --no-stream --format '{{.CPUPerc}}' "$PROJECT-api-1" "$PROJECT-postgres-1" | paste -sd/ ) > "$WORK/cpu" &
  sampler=$!
  result="$(k6 TARGET=http://api:8000 VUS="$senders" ONE="$one" DURATION=$DURATION)"
  wait "$sampler" || fail "docker stats"
  [ "$(field "$result" failed)" = "0" ] \
    || { grep -oE 'status [0-9]+, error code [0-9]+' "$WORK/k6.log" | sort | uniq -c >&2 || true; fail "an overloaded API must answer 503 and nothing else: $result"; }
  [ "$(field "$result" accepted)" -gt 0 ] || fail "no capture was accepted from $senders senders"
  total=$(( total + $(field "$result" accepted) ))
  say "| $name | $(field "$result" accepted_per_second) | $(field "$result" median_ms) ms | $(field "$result" p95_ms) ms | $(field "$result" p99_ms) ms | $(field "$result" max_ms) ms | $(field "$result" busy) | $(sed "s,/, / ," "$WORK/cpu") |"
done
stored="$(sql 'SELECT count(*) FROM webhook_events')"
queued="$(sql 'SELECT count(DISTINCT event_id) FROM outbox')"
# Not more either: a refused webhook must not be stored.
[ "$stored" = "$total" ] || fail "$total captures were accepted, but $stored are stored"
[ "$stored" = "$queued" ] || fail "$stored events, but $queued are queued for delivery"
say ""
say "All $total accepted webhooks were stored and queued, and no refused one. The times are those of accepted webhooks."

# --- 2. The limit per address -----------------------------------------------------------------
echo "limit in nginx" >&2
result="$(k6 TARGET=http://nginx:8080 RATE=300 DURATION=20s)"
[ "$(field "$result" failed)$(field "$result" busy)" = "00" ] || fail "beyond the limit, Nginx must answer 429 and nothing else: $result"
[ "$(field "$result" limited)" -gt 0 ] || fail "300 a second from one address must be limited: $result"
say ""
say "### Limit in Nginx"
say ""
say "Up to 300 a second from one address for 20 s, over fewer than 50 connections: $(field "$result" accepted) accepted, $(field "$result" limited) refused with 429, nothing else."

# --- 3. Deliveries, and 4. retries that are all due at once -------------------------------------
say ""
say "### Deliveries ($EVENTS events of $CUSTOMERS customers; destinations answer after 50 ms)"
say ""
say "| Worker processes | Work | Deliveries/s |"
say "|---|---|---|"
drained() {  # <since>: waits until everything is delivered, prints deliveries per second
  local left
  for _ in $(seq 1 300); do
    left="$(sql "SELECT count(*) FROM webhook_events WHERE status <> 'delivered'")"
    if [ "$left" = "0" ]; then
      sql "SELECT round(count(*) / extract(epoch FROM max(completed_at) - min(started_at)), 1)
           FROM delivery_attempts WHERE status = 'succeeded' AND started_at >= '$1'"
      return
    fi
    sleep 1
  done
  fail "$left events are still not delivered: $(sql 'SELECT status, error_type, count(*) FROM delivery_attempts GROUP BY 1, 2')"
}
for processes in 2 8; do
  export WORKER_CONCURRENCY=$processes DESTINATION_HOST_LIMIT=$processes
  echo "deliveries: $processes worker processes" >&2
  dc stop worker dispatcher sweeper >/dev/null 2>&1
  sql 'TRUNCATE webhook_events CASCADE' >/dev/null
  k6 TARGET=http://api:8000 COUNT=$EVENTS >/dev/null
  [ "$(sql 'SELECT count(*) FROM webhook_events')" = "$EVENTS" ] || fail "not all events were captured"
  since="$(sql 'SELECT now()')"
  dc up --detach --wait --no-deps worker dispatcher sweeper >/dev/null 2>&1
  speed="$(drained "$since")"
  say "| $processes | new events | $speed |"

  since="$(sql 'SELECT now()')"
  sql "UPDATE webhook_events SET status = 'retry_scheduled', next_attempt_at = now(), delivered_at = NULL" >/dev/null
  speed="$(drained "$since")"
  say "| $processes | overdue retries | $speed |"
  failures="$(sql "SELECT count(*) FROM delivery_attempts WHERE status <> 'succeeded'")"
  [ "$failures" = "0" ] || fail "$failures attempts failed against a healthy receiver"
done
say ""
say "Overdue retries cannot be much faster than 40 a second: the sweeper queues at most 200 every 5 s."

cat "$WORK/report.md" >> "$REPORT"
echo "Load test finished." >&2
