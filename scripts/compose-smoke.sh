#!/usr/bin/env bash
# End-to-end smoke test of the Docker Compose stack (T004).
# Starts an isolated project (own image tag, subnet, port, random secrets), verifies
# security properties, and always tears everything down.
# Usage: scripts/compose-smoke.sh   (requires Docker with Compose v2)
# With SMOKE_IMAGE_TAG it tests the existing images with that tag, and keeps them (T063).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PROJECT="wg-smoke-$$"
PORT="${SMOKE_HTTP_PORT:-18080}"
GRAFANA_PORT="${SMOKE_GRAFANA_PORT:-13001}"
OCTET=$(( (RANDOM % 200) + 20 ))
SUBNET="10.243.${OCTET}.0/24"
NGINX_IP="10.243.${OCTET}.10"
IMAGE_TAG="${SMOKE_IMAGE_TAG:-smoke-$$}"
BUILD=(--build)
[ -z "${SMOKE_IMAGE_TAG:-}" ] || BUILD=(--no-build)
WORK="$(mktemp -d)"
ENV_FILE="$WORK/.env"
BASE="http://127.0.0.1:${PORT}"

rand() { python3 -c "import secrets; print(secrets.token_urlsafe(32))"; }

sed -e "s|^SECRET_KEY=.*|SECRET_KEY=$(rand)|" \
    -e "s|^ENCRYPTION_KEYS=.*|ENCRYPTION_KEYS=smoke:$(openssl rand -base64 32)|" \
    -e "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$(rand)|" \
    -e "s|^WG_OWNER_DB_PASSWORD=.*|WG_OWNER_DB_PASSWORD=$(rand)|" \
    -e "s|^WG_APP_DB_PASSWORD=.*|WG_APP_DB_PASSWORD=$(rand)|" \
    -e "s|^WG_DISPATCHER_DB_PASSWORD=.*|WG_DISPATCHER_DB_PASSWORD=$(rand)|" \
    -e "s|^WG_WORKER_DB_PASSWORD=.*|WG_WORKER_DB_PASSWORD=$(rand)|" \
    -e "s|^WG_SWEEPER_DB_PASSWORD=.*|WG_SWEEPER_DB_PASSWORD=$(rand)|" \
    -e "s|^WG_MONITOR_DB_PASSWORD=.*|WG_MONITOR_DB_PASSWORD=$(rand)|" \
    -e "s|^WG_GRAFANA_ADMIN_PASSWORD=.*|WG_GRAFANA_ADMIN_PASSWORD=$(rand)|" \
    -e "s|^GRAFANA_PORT=.*|GRAFANA_PORT=${GRAFANA_PORT}|" \
    -e "s|^WG_REDIS_API_PASSWORD=.*|WG_REDIS_API_PASSWORD=$(rand)|" \
    -e "s|^WG_REDIS_WORKER_PASSWORD=.*|WG_REDIS_WORKER_PASSWORD=$(rand)|" \
    -e "s|^WG_REDIS_DISPATCHER_PASSWORD=.*|WG_REDIS_DISPATCHER_PASSWORD=$(rand)|" \
    -e "s|^NGINX_HTTP_PORT=.*|NGINX_HTTP_PORT=${PORT}|" \
    -e "s|^PUBLIC_BASE_URL=.*|PUBLIC_BASE_URL=http://localhost:${PORT}|" \
    -e "s|^WG_PROXY_SUBNET=.*|WG_PROXY_SUBNET=${SUBNET}|" \
    -e "s|^WG_NGINX_PROXY_IP=.*|WG_NGINX_PROXY_IP=${NGINX_IP}|" \
    -e "s|^BACKEND_IMAGE_TAG=.*|BACKEND_IMAGE_TAG=${IMAGE_TAG}|" \
    -e "s|^FRONTEND_IMAGE_TAG=.*|FRONTEND_IMAGE_TAG=${IMAGE_TAG}|" \
    "$ROOT/.env.example" > "$ENV_FILE"

env_value() { grep "^$1=" "$ENV_FILE" | cut -d= -f2-; }
DB_NAME="$(env_value POSTGRES_DB)"
APP_USER="$(env_value WG_APP_DB_USER)"
REDIS_API_PASSWORD="$(env_value WG_REDIS_API_PASSWORD)"
REDIS_WORKER_PASSWORD="$(env_value WG_REDIS_WORKER_PASSWORD)"
REDIS_DISPATCHER_PASSWORD="$(env_value WG_REDIS_DISPATCHER_PASSWORD)"

dc() { docker compose --project-name "$PROJECT" --env-file "$ENV_FILE" -f "$ROOT/docker-compose.yml" "$@"; }

cleanup() {
  status=$?
  if [ "$status" -ne 0 ]; then
    echo "--- smoke test failed; recent logs:" >&2
    dc logs --no-color --tail 40 >&2 || true
  fi
  dc down --volumes --remove-orphans >/dev/null 2>&1 || true
  [ -n "${SMOKE_IMAGE_TAG:-}" ] \
    || docker image rm "webhookguard-backend:${IMAGE_TAG}" "webhookguard-frontend:${IMAGE_TAG}" >/dev/null 2>&1 || true
  rm -rf "$WORK"
  exit "$status"
}
trap cleanup EXIT

pass() { echo "PASS  $1"; }
fail() { echo "FAIL  $1" >&2; exit 1; }
http_status() { curl -s -o /dev/null -w '%{http_code}' "$@" || true; }
# Here-strings, not pipes: avoids SIGPIPE turning a match into a failure under pipefail.
contains() { grep -qF -- "$2" <<<"$1"; }

echo "Starting stack (project $PROJECT, port $PORT, subnet $SUBNET)..."
dc up "${BUILD[@]}" --detach --wait --wait-timeout 180 >/dev/null

# --- HTTP edge -------------------------------------------------------------------------
body="$(curl -sf "$BASE/health")" || fail "GET /health via nginx"
[ "$body" = '{"success":true,"data":{"status":"ok"}}' ] || fail "liveness body: $body"
pass "liveness through nginx"

[ "$(http_status "$BASE/health/ready")" = "403" ] || fail "/health/ready must be 403 via nginx"
pass "readiness denied at nginx"

[ "$(http_status -H 'Host: evil.example' "$BASE/health")" = "000" ] \
  || fail "unknown Host header must be dropped"
pass "unknown Host header dropped (444)"

ready="$(dc exec -T api python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/health/ready').read().decode())")"
[ "$ready" = '{"success":true,"data":{"status":"ready","checks":{"database":"ok","redis":"ok"}}}' ] \
  || fail "internal readiness: $ready"
pass "internal readiness: database and redis ok"

# --- Dashboard (ADR-041) ----------------------------------------------------------------
login_page="$(curl -s -D - "$BASE/login")"
contains "$login_page" "Sign in" || fail "the dashboard's sign-in page is not served"
nonce="$(grep -io "script-src 'nonce-[^']*'" <<<"$login_page" | head -1 | cut -d"'" -f2)"
[ -n "$nonce" ] || fail "no content security policy on the dashboard"
unsafe="$(grep -i '^content-security-policy:' <<<"$login_page" | grep -c 'unsafe' || true)"
[ "$unsafe" = "0" ] || fail "the dashboard's policy must not allow unsafe sources"
[ "$(grep -o '<script[^>]*>' <<<"$login_page" | grep -vcF "nonce=\"${nonce#nonce-}\"" || true)" = "0" ] \
  || fail "a script of the dashboard lacks the nonce, so browsers would block it"
[ "$(curl -s -D - -o /dev/null "$BASE/login" | grep -ic "$nonce" || true)" = "0" ] || fail "the nonce must change"
contains "$login_page" "X-Powered-By" && fail "the dashboard names its framework"
[ "$(dc exec -T frontend id -u)" = "10002" ] || fail "frontend must run as uid 10002"
if dc exec -T frontend sh -c 'touch /smoke-write-test' >/dev/null 2>&1; then
  fail "frontend root filesystem must be read-only"
fi
dc exec -T frontend node -e "fetch('http://api:8000/health').then(() => process.exit(0), () => process.exit(1))" \
  >/dev/null 2>&1 && fail "frontend must not reach the API"
dc exec -T frontend node -e "require('net').connect({host: '1.1.1.1', port: 443, timeout: 3000}).on('connect', () => process.exit(0)).on('error', () => process.exit(1)).on('timeout', () => process.exit(1))" \
  >/dev/null 2>&1 && fail "frontend must not have internet egress"
[ "$(http_status -X POST "$BASE/login" -d 'password=typed-too-early')" = "403" ] || fail "pages must not accept POST"
rendered="$(dc exec -T nginx cat /etc/nginx/wg_locations.conf)"
for header in Cookie Authorization; do
  contains "$rendered" "proxy_set_header $header \"\";" || fail "nginx must not send $header to the dashboard"
done
[ "$(http_status -X POST "$BASE/Webhooks/in/wgc_mistyped-token" -d '{}')" = "404" ] || fail "a mistyped capture address must be refused"
contains "$(dc logs --no-color nginx frontend 2>&1)" "mistyped-token" && fail "a mistyped capture address was logged"
pass "dashboard: strict policy, read-only pages, non-root, no internet and no direct route to the API"

# --- Auth round trip (app role can write new tables; cookie + CSRF behave via nginx) -------
ORIGIN="http://localhost:${PORT}"
JAR="$WORK/cookies"
creds='{"email":"smoke@example.com","password":"smoke-test-password-123"}'
[ "$(http_status -X POST "$BASE/api/v1/auth/register" -H "Origin: $ORIGIN" \
     -H 'Content-Type: application/json' -d "$creds")" = "201" ] || fail "register via nginx"
[ "$(http_status -X POST "$BASE/api/v1/auth/login" -H 'Origin: https://evil.example' \
     -H 'Content-Type: application/json' -d "$creds")" = "403" ] || fail "cross-site login must be 403"
login_headers="$(curl -s -o /dev/null -D - -c "$JAR" -X POST "$BASE/api/v1/auth/login" \
  -H "Origin: $ORIGIN" -H 'Content-Type: application/json' -d "$creds")"
contains "$login_headers" "HttpOnly" || fail "session cookie must be HttpOnly"
contains "$login_headers" "no-store" || fail "login response must be no-store"
[ "$(http_status -b "$JAR" "$BASE/api/v1/auth/me")" = "200" ] || fail "/auth/me with session"
api_key="$(curl -sf -b "$JAR" -X POST "$BASE/api/v1/api-keys" -H "Origin: $ORIGIN" \
  -H 'Content-Type: application/json' -d '{"name":"smoke"}' \
  | python3 -c 'import json, sys; print(json.load(sys.stdin)["data"]["key"])')" \
  || fail "create API key via nginx"
key_status="$(curl -s -o /dev/null -w '%{http_code}' -K - "$BASE/api/v1/auth/me" \
  <<<"header = \"Authorization: Bearer ${api_key}\"" || true)"  # key never on argv
[ "$key_status" = "200" ] || fail "Bearer API key via nginx returned $key_status"
[ "$(http_status -b "$JAR" -X POST "$BASE/api/v1/auth/logout" -H "Origin: $ORIGIN")" = "200" ] \
  || fail "logout"
[ "$(http_status -b "$JAR" "$BASE/api/v1/auth/me")" = "401" ] || fail "session must be revoked"
pass "auth: register, CSRF rejection, login cookie, me, API key via Bearer, server-side logout"

# --- Endpoints via API key (T014): created, no-store, token only in the response ----------
dest_secret="smoke-dest-secret-$(rand)"
endpoint_body="{\"name\":\"smoke\",\"destination_url\":\"https://receiver.example.com/h?k=${dest_secret}\"}"
endpoint_response="$(curl -s -D "$WORK/endpoint_headers" -K - -X POST "$BASE/api/v1/endpoints" \
  -H 'Content-Type: application/json' -d "$endpoint_body" \
  <<<"header = \"Authorization: Bearer ${api_key}\"" || true)"
grep -q '^HTTP/[0-9.]* 201' "$WORK/endpoint_headers" || fail "create endpoint via nginx"
grep -qi '^cache-control: no-store' "$WORK/endpoint_headers" || fail "endpoint response must be no-store"
capture_token="$(python3 -c 'import json, sys; print(json.load(sys.stdin)["data"]["capture_token"])' \
  <<<"$endpoint_response")" || fail "endpoint response has no capture token"
case "$capture_token" in wgc_*) ;; *) fail "unexpected capture token format" ;; esac
pass "endpoint created with an API key via nginx; response is no-store"

# --- Signing (T042, ADR-034): the endpoint signs from here on, so the deliveries below also
# show that the worker's role and key can read the secret; otherwise nothing would be sent.
endpoint_id="$(python3 -c 'import json, sys; print(json.load(sys.stdin)["data"]["id"])' <<<"$endpoint_response")"
key_status="$(curl -s -o /dev/null -w '%{http_code}' -K - -X POST "$BASE/api/v1/endpoints/$endpoint_id/signing-secret" \
  <<<"header = \"Authorization: Bearer ${api_key}\"" || true)"
[ "$key_status" = "403" ] || fail "an API key must not create a signing secret: $key_status"
[ "$(http_status -c "$JAR" -X POST "$BASE/api/v1/auth/login" -H "Origin: $ORIGIN" \
     -H 'Content-Type: application/json' -d "$creds")" = "200" ] || fail "second login"
signing_secret="$(curl -sf -b "$JAR" -X POST "$BASE/api/v1/endpoints/$endpoint_id/signing-secret" -H "Origin: $ORIGIN" \
  | python3 -c 'import json, sys; print(json.load(sys.stdin)["data"]["signing_secret"])')" \
  || fail "create a signing secret via nginx"
case "$signing_secret" in whsec_*) ;; *) fail "unexpected signing secret format" ;; esac

# --- Checking signatures (T041, ADR-036): on for this step only, so that the captures below are
# accepted unsigned.
provider_secret="smoke-provider-secret-$(rand)"
verification_url="$BASE/api/v1/endpoints/$endpoint_id/signature-verification"
[ "$(http_status -b "$JAR" -X PUT "$verification_url" -H "Origin: $ORIGIN" -H 'Content-Type: application/json' \
     -d "{\"provider\":\"github\",\"secret\":\"${provider_secret}\"}")" = "200" ] || fail "turn signature checks on"
forged="$(curl -s -X POST "$BASE/webhooks/in/$capture_token" -d '{}' \
  -H "X-Hub-Signature-256: sha256=$(printf '0%.0s' {1..64})")"
contains "$forged" '"SIGNATURE_INVALID"' || fail "a forged capture must be refused: $forged"
contains "$(curl -sf -b "$JAR" "$BASE/api/v1/endpoints/$endpoint_id")" '"last_rejection_reason":"invalid"' \
  || fail "the owner must see the rejection"
dc exec -T api python -m app.modules.signing.reencrypt >/dev/null || fail "re-encryption command"
[ "$(http_status -b "$JAR" -X DELETE "$verification_url" -H "Origin: $ORIGIN")" = "200" ] \
  || fail "turn signature checks off"
pass "forged capture refused and shown to the owner"

[ "$(http_status -b "$JAR" -X POST "$BASE/api/v1/auth/logout" -H "Origin: $ORIGIN")" = "200" ] || fail "second logout"
pass "signing secret created with a session only"

# --- Proxy trust (client IP spoofing) ---------------------------------------------------
rendered="$(dc exec -T nginx cat /etc/nginx/wg_proxy_headers.conf)"
contains "$rendered" 'proxy_set_header X-Forwarded-For $remote_addr;' \
  || fail "nginx must overwrite X-Forwarded-For"
trusted="$(dc exec -T api printenv FORWARDED_ALLOW_IPS)"
[ "$trusted" = "$NGINX_IP" ] || fail "api must trust only nginx ($NGINX_IP), got '$trusted'"
pass "forwarding headers trusted only from nginx; XFF overwritten"

# --- Network boundaries ------------------------------------------------------------------
published="$(dc ps --format json | python3 -c '
import json, sys
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    rows = json.loads(line)
    for row in rows if isinstance(rows, list) else [rows]:
        for pub in row.get("Publishers") or []:
            if pub.get("PublishedPort"):
                print(row["Service"])
' | sort -u | tr '\n' ' ')"
[ "$published" = "nginx " ] || fail "only nginx may publish ports; published: '$published'"
pass "only nginx publishes ports"

for svc in api worker dispatcher sweeper; do
  if dc exec -T "$svc" python -c "import socket; socket.create_connection(('1.1.1.1', 443), timeout=3)" >/dev/null 2>&1; then
    fail "$svc must not have internet egress"
  fi
done
pass "api, worker, dispatcher and sweeper have no internet egress"

networks_of() {
  docker inspect --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' "$(dc ps -q "$1")"
}
[ "$(networks_of frontend)" = "${PROJECT}_web " ] || fail "frontend networks: '$(networks_of frontend)'"
[ "$(networks_of worker)" = "${PROJECT}_backend ${PROJECT}_delivery ${PROJECT}_monitoring " ] \
  || fail "worker networks: '$(networks_of worker)'"
[ "$(networks_of dispatcher)" = "${PROJECT}_backend ${PROJECT}_monitoring " ] \
  || fail "dispatcher networks: '$(networks_of dispatcher)'"
[ "$(networks_of egress-proxy)" = "${PROJECT}_delivery ${PROJECT}_egress " ] \
  || fail "egress-proxy networks: '$(networks_of egress-proxy)'"
[ "$(networks_of sweeper)" = "${PROJECT}_backend ${PROJECT}_monitoring " ] \
  || fail "sweeper networks: '$(networks_of sweeper)'"
dc exec -T sweeper printenv REDIS_URL >/dev/null 2>&1 && fail "sweeper must not be given REDIS_URL"
for svc in worker dispatcher sweeper; do
  unused_settings="FORWARDED_ALLOW_IPS SECRET_KEY"
  [ "$svc" = worker ] || unused_settings="$unused_settings ENCRYPTION_KEYS"
  for unused in $unused_settings; do
    dc exec -T "$svc" printenv "$unused" >/dev/null 2>&1 && fail "$svc must not be given $unused"
  done
done
pass "worker reaches only backend and the egress proxy; no SECRET_KEY or forwarded-header trust"

# --- Egress proxy (T031, ADR-026) ----------------------------------------------------------
# Prints the status code, or the failure kind, of a request sent with the real transport.
outbound() {
  dc exec -T worker python -c '
import sys
from app.common.config import WorkerSettings
from app.modules.delivery.transport import OutboundError, create_outbound_transport
try:
    print(create_outbound_transport(WorkerSettings()).send(sys.argv[1], [], b"{}", 20).status_code)
except OutboundError as error:
    print(error.kind.value)
' "$1"
}
# Status the proxy itself gives a CONNECT, without the transport's own URL checks.
proxy_connect() {
  dc exec -T worker python -c '
import socket, sys
with socket.create_connection(("egress-proxy", 4750), 10) as conn:
    conn.sendall(f"CONNECT {sys.argv[1]} HTTP/1.1\r\nHost: {sys.argv[1]}\r\n\r\n".encode())
    print(conn.recv(4096).split()[1].decode())
' "$1"
}
postgres_ip="$(docker inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$(dc ps -q postgres)")"
for target in "$postgres_ip:5432" "$NGINX_IP:8080" 127.0.0.11:53 169.254.169.254:80 egress-proxy:4750; do
  [ "$(proxy_connect "$target")" = "407" ] || fail "egress proxy must refuse $target"
done
public_answer="$(outbound https://1.1.1.1/)"
case "$public_answer" in
  [1-5][0-9][0-9]) ;;
  *) fail "worker cannot reach a public HTTPS destination through the egress proxy: $public_answer" ;;
esac
[ "$(outbound https://1.1.1.1:9443/)" = "blocked" ] || fail "transport must refuse other ports"
[ "$(docker inspect --format '{{.Config.User}} {{.HostConfig.ReadonlyRootfs}} {{.HostConfig.CapDrop}}' \
  "$(dc ps -q egress-proxy)")" = "65532:65532 true [ALL]" ] || fail "egress-proxy hardening"
pass "worker reaches a public HTTPS destination through the egress proxy; internal addresses refused"

# --- Database roles ----------------------------------------------------------------------
[ "$(dc ps --all --format '{{.Service}} {{.ExitCode}}' | awk '$1=="migrate"{print $2}')" = "0" ] \
  || fail "migrate job exit code"
pass "migration job completed"

export PGPASSWORD
PGPASSWORD="$(env_value WG_APP_DB_PASSWORD)"
app_psql() {
  # -e NAME without a value inherits it: the password never appears in a command line.
  dc exec -T -e PGPASSWORD postgres \
    psql -h 127.0.0.1 -U "$APP_USER" -d "${2:-$DB_NAME}" -v ON_ERROR_STOP=1 -tAc "$1"
}
[ -n "$(app_psql 'SELECT version_num FROM alembic_version')" ] || fail "app role cannot read tables"
pass "app role can read migrated tables"
for denied in 'CREATE TABLE smoke_should_fail (i int)' \
              'CREATE TEMP TABLE smoke_should_fail (i int)' \
              "UPDATE alembic_version SET version_num = 'x'"; do
  if app_psql "$denied" >/dev/null 2>&1; then fail "app role must not be able to: $denied"; fi
done
if app_psql 'SELECT 1' postgres >/dev/null 2>&1; then fail "app role must not connect to 'postgres'"; fi
pass "app role cannot create tables/temp tables, rewrite alembic_version, or reach other DBs"
# The auth round trip created an API key, so there is at least one audit record (ADR-019).
[ "$(app_psql "SELECT count(*) FROM audit_logs WHERE action IN ('api_key.created', 'endpoint.created')")" = "2" ] \
  || fail "API key and endpoint creation were not both audited"
app_psql 'SELECT details::text FROM audit_logs' | grep -q "$dest_secret" \
  && fail "destination URL written to the audit log"
for denied in "UPDATE audit_logs SET action = 'x'" 'DELETE FROM audit_logs' 'TRUNCATE audit_logs' \
              'DELETE FROM users'; do
  if app_psql "$denied" >/dev/null 2>&1; then fail "app role must not be able to: $denied"; fi
done
pass "audit log is written and append-only for the app role"

# --- Durable ingestion ------------------------------------------------------------------
payload_secret="payload-secret-$(rand)"
capture_status="$(http_status -X POST "$BASE/webhooks/in/$capture_token?src=smoke" \
  -H 'Content-Type: application/json' -H 'Authorization: Basic c21va2U6c21va2U=' \
  -H 'X-Forwarded-For: 198.51.100.7' -H 'X-Provider-Signature: v1=abc' -H 'X-Request-Id: provider-req-1' \
  -d "{\"secret\":\"$payload_secret\"}")"
[ "$capture_status" = "202" ] || fail "capture via nginx returned $capture_status, expected 202"
[ "$(app_psql 'SELECT count(*) FROM webhook_events') $(app_psql 'SELECT count(*) FROM outbox')" = "1 1" ] \
  || fail "capture must commit exactly one event and one outbox record"
[ "$(app_psql "SELECT convert_from(body, 'UTF8') FROM webhook_events")" = "{\"secret\":\"$payload_secret\"}" ] \
  || fail "captured body differs from the bytes sent"
[ "$(app_psql 'SELECT query_string FROM webhook_events')" = "src=smoke" ] || fail "query string not preserved"
stored_headers="$(app_psql "SELECT string_agg(h->>0, ',') FROM webhook_events, jsonb_array_elements(headers) h")"
contains "$stored_headers" "x-provider-signature" || fail "provider header not stored: $stored_headers"
[ "$(app_psql "SELECT h->>1 FROM webhook_events, jsonb_array_elements(headers) h WHERE h->>0 = 'x-request-id'")" = "provider-req-1" ] \
  || fail "provider X-Request-Id must reach the app unchanged"
for dropped in authorization x-forwarded-for x-real-ip host x-wg-request-id; do
  contains ",$stored_headers," ",$dropped," && fail "header '$dropped' must not be stored"
done
pass "capture through nginx: 202 after event + outbox commit; body, query, headers preserved/filtered"

# --- Deduplication (T022): a redelivery gets 200 and the original event -------------------
endpoint_id="$(python3 -c 'import json, sys; print(json.load(sys.stdin)["data"]["id"])' \
  <<<"$endpoint_response")" || fail "endpoint response has no id"
patch_status="$(curl -s -o /dev/null -w '%{http_code}' -K - -X PATCH "$BASE/api/v1/endpoints/$endpoint_id" \
  -H 'Content-Type: application/json' -d '{"dedupe_strategy":"github"}' \
  <<<"header = \"Authorization: Bearer ${api_key}\"" || true)"
[ "$patch_status" = "200" ] || fail "enable GitHub dedupe returned $patch_status"
first_delivery="$(curl -s -w ' %{http_code}' -X POST "$BASE/webhooks/in/$capture_token" \
  -H 'X-GitHub-Delivery: smoke-delivery-1' -d '{"n":1}')"
redelivery="$(curl -s -w ' %{http_code}' -X POST "$BASE/webhooks/in/$capture_token" \
  -H 'X-GitHub-Delivery: smoke-delivery-1' -d '{"n":1}')"
[ "${first_delivery##* }" = "202" ] || fail "first delivery returned ${first_delivery##* }"
[ "${redelivery##* }" = "200" ] || fail "redelivery returned ${redelivery##* }, expected 200"
contains "$redelivery" '"duplicate":true' || fail "redelivery not reported as duplicate"
event_of() { python3 -c 'import json, sys; print(json.loads(sys.stdin.read().rsplit(" ", 1)[0])["data"]["event_id"])'; }
[ "$(event_of <<<"$first_delivery")" = "$(event_of <<<"$redelivery")" ] \
  || fail "redelivery must return the original event_id"
[ "$(app_psql "SELECT count(*) FROM webhook_events WHERE dedupe_key = 'github:smoke-delivery-1'") $(app_psql "SELECT count(*) FROM outbox o JOIN webhook_events e ON e.id = o.event_id WHERE e.dedupe_key = 'github:smoke-delivery-1'")" = "1 1" ] \
  || fail "redelivery must not store a second event or outbox record"
pass "dedupe through nginx: redelivery answered 200 with the original event, nothing stored"

# --- Process hardening -------------------------------------------------------------------
[ "$(dc exec -T api id -u)" = "10001" ] || fail "api must run as uid 10001"
[ "$(dc exec -T nginx id -u)" = "101" ] || fail "nginx must run as uid 101"
[ "$(dc exec -T worker id -u)" = "10001" ] || fail "worker must run as uid 10001"
[ "$(dc exec -T dispatcher id -u)" = "10001" ] || fail "dispatcher must run as uid 10001"
[ "$(dc exec -T sweeper id -u)" = "10001" ] || fail "sweeper must run as uid 10001"
pass "api, worker, dispatcher, sweeper and nginx run as non-root"

for svc in api worker dispatcher sweeper nginx; do
  if dc exec -T "$svc" sh -c 'touch /smoke-write-test' >/dev/null 2>&1; then
    fail "$svc root filesystem must be read-only"
  fi
done
pass "api, worker, dispatcher, sweeper and nginx root filesystems are read-only"

# --- Redis ACL users (ADR-023) ----------------------------------------------------------
noauth="$(dc exec -T redis redis-cli ping 2>&1 || true)"
contains "$noauth" "NOAUTH" || fail "redis accepted unauthenticated command: $noauth"
acl_file="$(dc exec -T redis cat /tmp/users.acl)"
[ "$(head -n 1 <<<"$acl_file")" = "user default off resetpass resetkeys resetchannels -@all" ] \
  || fail "redis default user must be disabled"
for pw in "$REDIS_API_PASSWORD" "$REDIS_WORKER_PASSWORD" "$REDIS_DISPATCHER_PASSWORD"; do
  contains "$acl_file" "$pw" && fail "redis ACL file must hold password hashes only"
  for svc in redis api worker dispatcher; do
    cmdline="$(dc exec -T "$svc" sh -c 'tr "\0" " " < /proc/1/cmdline')"
    contains "$cmdline" "$pw" && fail "redis password visible in $svc process command line"
  done
  contains "$(docker inspect --format '{{json .Config.Cmd}} {{json .Config.Entrypoint}}' \
    "$(dc ps -q redis)")" "$pw" && fail "redis password in container command"
done
# Password via stdin, never argv: rcli <user> <password> <command...>
rcli() {
  local user="$1" pw="$2"
  shift 2
  dc exec -T redis sh -c 'REDISCLI_AUTH="$(cat)" redis-cli --no-auth-warning --user "$0" "$@" 2>&1' \
    "$user" "$@" <<<"$pw" || true
}
[ "$(rcli wg_api "$REDIS_API_PASSWORD" ping)" = "PONG" ] || fail "wg_api must be able to PING"
set -f  # the commands below are word-split on purpose; "KEYS *" must not glob host files
for cmd in "GET wg:celery:deliveries" "LPUSH wg:celery:deliveries x" "INCRBY wg:celery:x 1" \
           "GET wg:ratelimit:x" "DEL wg:ratelimit:x" "KEYS *" "INFO"; do
  # shellcheck disable=SC2086  # word splitting intended
  contains "$(rcli wg_api "$REDIS_API_PASSWORD" $cmd)" "NOPERM" || fail "wg_api allowed: $cmd"
done
for cmd in "FLUSHALL" "CONFIG GET *" "KEYS *" "INFO" "EVAL return 1 0" "SCRIPT FLUSH" \
           "ACL LIST" "SET other:key v" "PUBLISH chan m" "SCAN 0" "SELECT 1"; do
  # shellcheck disable=SC2086
  contains "$(rcli wg_worker "$REDIS_WORKER_PASSWORD" $cmd)" "NOPERM" || fail "wg_worker allowed: $cmd"
done
# wg_dispatcher (ADR-024) may only PING and LPUSH to the delivery queue.
[ "$(rcli wg_dispatcher "$REDIS_DISPATCHER_PASSWORD" ping)" = "PONG" ] || fail "wg_dispatcher must be able to PING"
for cmd in "RPOP wg:celery:deliveries" "BRPOP wg:celery:deliveries 1" "LRANGE wg:celery:deliveries 0 -1" \
           "LLEN wg:celery:deliveries" "DEL wg:celery:deliveries" "LPUSH wg:celery:other x" "SET wg:celery:x v" \
           "SMEMBERS wg:celery:_kombu.binding.deliveries" "SADD wg:celery:_kombu.binding.deliveries x" "MULTI" \
           "EVALSHA 0000000000000000000000000000000000000000 0" "KEYS *" "SCAN 0" "INFO" \
           "FLUSHALL" "CONFIG GET *" "PUBLISH chan m"; do
  # shellcheck disable=SC2086
  contains "$(rcli wg_dispatcher "$REDIS_DISPATCHER_PASSWORD" $cmd)" "NOPERM" || fail "wg_dispatcher allowed: $cmd"
done
set +f
contains "$(rcli wg_worker wrong-password ping)" "WRONGPASS" || fail "wrong redis password accepted"
[ "$(dc exec -T redis id -u)" = "999" ] || fail "redis must run as uid 999"
[ "$(dc exec -T redis awk '/^CapEff/ {print $2}' /proc/1/status)" = "0000000000000000" ] \
  || fail "redis must run with no capabilities"
contains "$(dc exec -T redis cat /tmp/redis.conf)" "maxmemory 64mb" || fail "redis maxmemory not set"
pass "redis: default disabled, per-service ACL users (api, worker, dispatcher) enforced, hashed passwords, none on argv, non-root, no capabilities, memory cap"

# --- Worker round trip (T024): ID-only message published and consumed ------------------
event_id="$(python3 -c 'import uuid; print(uuid.uuid4())')"
dc exec -T worker python -c '
import sys, uuid
from app.workers.main import celery_app
from app.workers.publisher import enqueue_delivery
enqueue_delivery(celery_app, uuid.UUID(sys.argv[1]))
' "$event_id" >/dev/null || fail "publish deliver_event from the worker container"
received=""
for _ in $(seq 1 30); do
  if dc logs --no-color --no-log-prefix worker | grep -F '"delivery_task_received"' | grep -qF "$event_id"; then
    received=1
    break
  fi
  sleep 1
done
[ -n "$received" ] || fail "worker did not log delivery_task_received for $event_id"
[ "$(dc ps --format '{{.Health}}' worker)" = "healthy" ] || fail "worker must be healthy"
pass "worker consumed an ID-only task over the ACL user; heartbeat health check healthy"

# --- Outbox dispatch (T025): captured events reach the worker via the dispatcher -----------
captured_event="$(app_psql "SELECT id FROM webhook_events WHERE query_string = 'src=smoke'")"
[ -n "$captured_event" ] || fail "captured event not found"
dispatched=""
for _ in $(seq 1 30); do
  if [ "$(app_psql 'SELECT count(*) FROM outbox WHERE published_at IS NULL OR claim_token IS NOT NULL')" = "0" ] \
    && dc logs --no-color --no-log-prefix worker | grep -F '"delivery_task_received"' | grep -qF "$captured_event"; then
    dispatched=1
    break
  fi
  sleep 1
done
[ -n "$dispatched" ] || fail "captured event $captured_event was not published to the worker by the dispatcher"
[ "$(app_psql 'SELECT count(*) FROM outbox WHERE publish_attempts <> 0')" = "0" ] \
  || fail "dispatcher recorded publish failures against a healthy broker"
[ "$(dc ps --format '{{.Health}}' dispatcher)" = "healthy" ] || fail "dispatcher must be healthy"
pass "dispatcher published every outbox record; worker received the captured event; healthy"

# --- Delivery (T030-T032, ADR-028) ----------------------------------------------------------
# The destination is a reserved name that never resolves: the attempt fails at the proxy.
attempted=""
for _ in $(seq 1 60); do
  if [ "$(app_psql "SELECT count(*) FROM webhook_events WHERE status = 'retry_scheduled'")" = "2" ]; then
    attempted=1
    break
  fi
  sleep 1
done
[ -n "$attempted" ] || fail "worker did not attempt both captured events"
# The ID published by hand above matches no event: a message is only a hint.
dc logs --no-color --no-log-prefix worker | grep -F '"delivery_not_claimed"' | grep -F "$event_id" \
  | grep -qF '"unavailable"' || fail "an unknown event ID must be refused"
# The first attempt only: a retry waits a random time, which can be almost none (ADR-030).
attempt="$(app_psql "SELECT attempt_number, status, error_type, http_status_code IS NULL
                     FROM delivery_attempts WHERE event_id = '$captured_event' AND attempt_number = 1")"
case "$attempt" in
  "1|failed|connection|t" | "1|failed|timeout|t") ;;
  *) fail "unexpected attempt record: $attempt" ;;
esac
pass "worker attempted the captured event through the proxy and recorded the failure; unknown event ID refused"

worker_psql() {
  (PGPASSWORD="$(env_value WG_WORKER_DB_PASSWORD)"
   dc exec -T -e PGPASSWORD postgres psql -h 127.0.0.1 -U "$(env_value WG_WORKER_DB_USER)" \
     -d "$DB_NAME" -v ON_ERROR_STOP=1 -tAc "$1")
}
[ "$(worker_psql "SELECT count(*) FROM webhook_events WHERE attempt_count > 0")" = "2" ] \
  || fail "worker role must read event state"
for denied in 'SELECT capture_token_hash FROM webhook_endpoints' 'SELECT dedupe_key FROM webhook_events' \
              'SELECT email FROM users' 'SELECT id FROM outbox' 'DELETE FROM webhook_events' \
              'DELETE FROM delivery_attempts' 'SELECT response_body_excerpt FROM delivery_attempts' \
              'DELETE FROM endpoint_signing_secrets' 'SELECT id FROM endpoint_verification_secrets' \
              'UPDATE webhook_endpoints SET paused_at = NULL' 'CREATE TABLE smoke_should_fail (i int)'; do
  if worker_psql "$denied" >/dev/null 2>&1; then fail "worker role must not be able to: $denied"; fi
done
contains "$(dc exec -T worker printenv DATABASE_URL)" "postgresql://$(env_value WG_WORKER_DB_USER):" \
  || fail "worker must connect as its own database role"
pass "worker role: what a delivery needs; no tokens, accounts, stored responses, deletes or DDL"

# The dispatcher's database role sees outbox columns and event state only (ADR-024, ADR-029).
dispatcher_psql() {
  # A subshell: PGPASSWORD changes only for this call and is passed by name, never on argv.
  (PGPASSWORD="$(env_value WG_DISPATCHER_DB_PASSWORD)"
   dc exec -T -e PGPASSWORD postgres psql -h 127.0.0.1 -U "$(env_value WG_DISPATCHER_DB_USER)" \
     -d "$DB_NAME" -v ON_ERROR_STOP=1 -tAc "$1")
}
[ "$(dispatcher_psql 'SELECT count(DISTINCT event_id) FROM outbox WHERE published_at IS NOT NULL')" = "2" ] \
  || fail "dispatcher role must read outbox claim columns"
for denied in 'SELECT body FROM webhook_events' 'SELECT id FROM endpoint_signing_secrets' \
              'SELECT id FROM endpoint_verification_secrets' 'SELECT destination_url FROM webhook_endpoints' \
              'SELECT email FROM users' "UPDATE webhook_events SET status = 'dead'" 'DELETE FROM outbox' \
              'UPDATE outbox SET event_id = id' 'CREATE TABLE smoke_should_fail (i int)'; do
  if dispatcher_psql "$denied" >/dev/null 2>&1; then fail "dispatcher role must not be able to: $denied"; fi
done
contains "$(dc exec -T dispatcher printenv DATABASE_URL)" "postgresql://$(env_value WG_DISPATCHER_DB_USER):" \
  || fail "dispatcher must connect as its own database role"
pass "dispatcher role: outbox columns and event state only; no payloads, destinations, emails, deletes or DDL"

# --- Sweeper (T035, ADR-027): a due retry reaches a worker again ----------------------------
receipts() {
  dc logs --no-color --no-log-prefix worker | grep -F '"delivery_task_received"' | grep -cF "$captured_event" || true
}
before="$(receipts)"
resent=""
for _ in $(seq 1 30); do
  # In the loop: an attempt that was already due may be running at first.
  app_psql "UPDATE webhook_events SET next_attempt_at = now() WHERE id = '$captured_event'
            AND status = 'retry_scheduled' AND next_attempt_at > now()" >/dev/null
  if [ "$(receipts)" -gt "$before" ]; then resent=1; break; fi
  sleep 1
done
[ -n "$resent" ] || fail "sweeper did not queue $captured_event again"
[ "$(dc ps --format '{{.Health}}' sweeper)" = "healthy" ] || fail "sweeper must be healthy"
sweeper_psql() {
  (PGPASSWORD="$(env_value WG_SWEEPER_DB_PASSWORD)"
   dc exec -T -e PGPASSWORD postgres psql -h 127.0.0.1 -U "$(env_value WG_SWEEPER_DB_USER)" \
     -d "$DB_NAME" -v ON_ERROR_STOP=1 -tAc "$1")
}
[ "$(sweeper_psql "SELECT count(*) FROM webhook_events WHERE status <> 'pending'")" = "2" ] \
  || fail "sweeper role must read event state"
for denied in 'SELECT body FROM webhook_events' 'SELECT id FROM endpoint_signing_secrets' \
              'SELECT id FROM endpoint_verification_secrets' "UPDATE webhook_events SET status = 'pending'" \
              'SELECT destination_url FROM webhook_endpoints' 'SELECT email FROM users' \
              'UPDATE outbox SET published_at = NULL' 'DELETE FROM outbox' \
              'CREATE TABLE smoke_should_fail (i int)'; do
  if sweeper_psql "$denied" >/dev/null 2>&1; then fail "sweeper role must not be able to: $denied"; fi
done
contains "$(dc exec -T sweeper printenv DATABASE_URL)" "postgresql://$(env_value WG_SWEEPER_DB_USER):" \
  || fail "sweeper must connect as its own database role"
pass "sweeper queued a due retry again; its role reads state and adds outbox records only"

# --- Replay (T034, ADR-031): a dead event is delivered again as its next generation ---------
replay_status() {
  curl -s -o /dev/null -w '%{http_code}' -K - -X POST "$BASE/api/v1/events/$captured_event/replay" \
    <<<"header = \"Authorization: Bearer ${api_key}\"" || true
}
given_up=""
for _ in $(seq 1 60); do
  # In the loop: a retry may be running at first.
  app_psql "UPDATE webhook_events SET status = 'dead', next_attempt_at = NULL
            WHERE id = '$captured_event' AND status = 'retry_scheduled'" >/dev/null
  if [ "$(app_psql "SELECT status FROM webhook_events WHERE id = '$captured_event'")" = "dead" ]; then
    given_up=1
    break
  fi
  sleep 1
done
[ -n "$given_up" ] || fail "captured event did not reach the dead state"
code="$(replay_status)"
[ "$code" = "202" ] || fail "replay of a dead event returned $code"
replayed=""
for _ in $(seq 1 60); do
  if [ "$(app_psql "SELECT count(*) FROM delivery_attempts WHERE event_id = '$captured_event'
                    AND generation = 2 AND attempt_number = 1 AND status = 'failed'")" = "1" ]; then
    replayed=1
    break
  fi
  sleep 1
done
[ -n "$replayed" ] || fail "worker did not attempt the replayed event"
[ "$(app_psql "SELECT count(*) > 0 FROM delivery_attempts
               WHERE event_id = '$captured_event' AND generation = 1")" = "t" ] \
  || fail "replay must keep the attempts of the first generation"
pass "replay: a dead event was queued and attempted again; earlier attempts kept"

# --- Events API (ADR-032): an API key sees the state and attempts, never payloads -----------
event_view="$(curl -s -K - "$BASE/api/v1/events/$captured_event" \
  <<<"header = \"Authorization: Bearer ${api_key}\"" || true)"
attempts_view="$(curl -s -K - "$BASE/api/v1/events/$captured_event/attempts" \
  <<<"header = \"Authorization: Bearer ${api_key}\"" || true)"
python3 -c 'import json, sys
event = json.loads(sys.argv[1])["data"]
attempts = json.loads(sys.argv[2])["data"]
assert event["generation"] == 2 and event["request"] is None
assert {a["generation"] for a in attempts} == {1, 2}
assert all(a["response"] is None for a in attempts)' "$event_view" "$attempts_view" \
  || fail "events API must show state and attempts without payloads to an API key"
pass "events API: state and attempts of both generations shown; no payloads for an API key"

# --- Rate limits (T044, ADR-033) ----------------------------------------------------------
# Every request forges another client address: the limit must follow the real one.
statuses_of() {  # <count> <curl arguments...>
  local count="$1" n
  shift
  for n in $(seq 1 "$count"); do http_status -H "X-Forwarded-For: 198.51.100.$n" "$@"; echo; done
}
# Cross-site, so the API refuses them (403) without hashing a password.
register_statuses="$(statuses_of 12 -X POST "$BASE/api/v1/auth/register" -H 'Origin: https://evil.example')"
contains "$register_statuses" 403 || fail "registration limit is too strict: $register_statuses"
contains "$register_statuses" 429 || fail "registration must be limited per real client address"
login_statuses="$(statuses_of 25 -X POST "$BASE/api/v1/auth/login" -H 'Origin: https://evil.example')"
contains "$login_statuses" 403 || fail "login limit is too strict: $login_statuses"
contains "$login_statuses" 429 || fail "login must be limited per real client address"
# Shares the limit that the logins have just used up. The general one would let these through.
password_statuses="$(statuses_of 5 -X POST "$BASE/api/v1/auth/password" -H 'Origin: https://evil.example')"
contains "$password_statuses" 429 || fail "password changes must be limited like logins: $password_statuses"
refused="$(curl -s -D - -X POST "$BASE/api/v1/auth/register" -H 'Origin: https://evil.example' || true)"
contains "$refused" '"code":"RATE_LIMITED"' || fail "nginx must answer 429 in the API's format: $refused"
grep -qi '^retry-after: 60' <<<"$refused" || fail "429 must carry Retry-After"

# The API's router ignores a newline at the end of a path; nginx's exact locations do not.
for path in /api/v1/auth/login%0A /api/v1/auth/register%0A /api/v1/auth/password%0A /health/ready%0A; do
  [ "$(http_status -X POST "$BASE$path")" = "400" ] || fail "nginx must refuse $path"
done

# Well-formed but unknown tokens: 404 until the limit of that URL is reached.
flooded_token="wgc_$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")"
other_token="wgc_$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")"
flood="$(curl -s -Z --parallel-max 10 -o /dev/null -w '%{http_code}\n' -X POST -d '{}' \
  "$BASE/webhooks/in/$flooded_token?n=[1-400]" 2>/dev/null | sort | uniq -c || true)"
contains "$flood" 404 || fail "capture limit is too strict: $flood"
contains "$flood" 429 || fail "captures must be limited per URL: $flood"
[ "$(http_status -X POST "$BASE/webhooks/in/$other_token" -d '{}')" = "404" ] \
  || fail "a flood on one capture URL must not block another"
contains "$(dc logs --no-color --no-log-prefix nginx)" "$flooded_token" && fail "capture token leaked by the limit"
# If Redis refused the API's counters, requests would still be allowed: only the log tells.
contains "$(dc logs --no-color --no-log-prefix api)" "rate_limit_unavailable" \
  && fail "the API cannot count requests in Redis"
pass "rate limits: login, registration and captures limited per real address or URL; JSON 429"

# --- Request limits and log redaction --------------------------------------------------
token="smoke-capture-token-$(rand)"
http_status -X POST "$BASE/webhooks/in/$token?sig=query-secret" -d '{}' >/dev/null
# 32 KiB: exceeds nginx's default body buffer, which would otherwise log at warn + spill to disk.
http_status -X POST "$BASE/webhooks/in/$token?sig=query-secret" \
  -H 'Content-Type: application/octet-stream' --data-binary @<(head -c 32768 /dev/zero) >/dev/null
big="$(http_status -X POST "$BASE/webhooks/in/$token?sig=query-secret" \
  -H 'Content-Type: application/octet-stream' --data-binary @<(head -c 1100000 /dev/zero))"
[ "$big" = "413" ] || fail "oversized body returned $big, expected 413"
pass "oversized body rejected (413)"

api_logs="$(dc logs --no-color --no-log-prefix api)"
contains "$api_logs" "$token" && fail "token leaked to api logs"
contains "$api_logs" "smoke-test-password-123" && fail "password leaked to api logs"
contains "$api_logs" "$api_key" && fail "API key leaked to api logs"
contains "$api_logs" "$capture_token" && fail "issued capture token leaked to api logs"
contains "$api_logs" "$dest_secret" && fail "destination URL leaked to api logs"
contains "$api_logs" "$payload_secret" && fail "webhook payload leaked to api logs"
contains "$api_logs" "$signing_secret" && fail "signing secret leaked to api logs"
contains "$api_logs" "$provider_secret" && fail "provider secret leaked to api logs"
python3 -c '
import json, sys
for n, line in enumerate(sys.stdin, 1):
    if line.strip():
        json.loads(line)
' <<<"$api_logs" || fail "api logs contain non-JSON lines"
pass "api logs are all JSON and contain no capture token"

traced_id="$(curl -s -o /dev/null -D - -H 'X-WG-Request-ID: 00000000000000000000000000000000' "$BASE/api/v1/auth/me" \
  | tr -d '\r' | awk 'tolower($1) == "x-request-id:" {print $2}')"
[[ "$traced_id" =~ ^[0-9a-f]{32}$ ]] || fail "no X-Request-ID in the answer: $traced_id"
[ "$traced_id" != 00000000000000000000000000000000 ] || fail "a client must not choose the request ID"
for svc in nginx api; do
  contains "$(dc logs --no-color --no-log-prefix "$svc")" "$traced_id" || fail "$svc did not log the request ID"
done
pass "nginx, the API and the answer share one request ID"

for svc in worker dispatcher sweeper; do
  svc_logs="$(dc logs --no-color --no-log-prefix "$svc")"
  for pw in "$REDIS_API_PASSWORD" "$REDIS_WORKER_PASSWORD" "$REDIS_DISPATCHER_PASSWORD" "$(env_value WG_DISPATCHER_DB_PASSWORD)" "$(env_value WG_WORKER_DB_PASSWORD)" "$(env_value WG_SWEEPER_DB_PASSWORD)"; do
    contains "$svc_logs" "$pw" && fail "password leaked to $svc logs"
  done
  contains "$svc_logs" "$payload_secret" && fail "payload leaked to $svc logs"
  contains "$svc_logs" "$signing_secret" && fail "signing secret leaked to $svc logs"
  contains "$svc_logs" "$provider_secret" && fail "provider secret leaked to $svc logs"
  contains "$svc_logs" "$dest_secret" && fail "destination URL leaked to $svc logs"
  python3 -c '
import json, sys
for n, line in enumerate(sys.stdin, 1):
    if line.strip():
        json.loads(line)
' <<<"$svc_logs" || fail "$svc logs contain non-JSON lines"
done
pass "worker, dispatcher and sweeper logs are all JSON and contain no passwords or payload"

# --- Metrics and alerts (T060, ADR-042) -----------------------------------------------------
# From here on every dc call, the cleanup included, also covers the monitoring services.
export COMPOSE_PROFILES=monitoring
dc up --detach --wait --wait-timeout 180 >/dev/null || fail "the monitoring services do not start"
prom() { dc exec -T prometheus promtool query instant http://127.0.0.1:9090 "$1" 2>/dev/null || true; }
reporting=""
for _ in $(seq 1 60); do
  if contains "$(prom 'count(up == 1)')" "=> 5 @" && contains "$(prom 'wg_events_due')" 'state="pending"'; then
    reporting=1
    break
  fi
  sleep 1
done
[ -n "$reporting" ] || fail "not every process reports to Prometheus: $(prom up)"
contains "$(prom 'sum(wg_http_requests_total{route="/webhooks/in/{token}",status="202"}) > 0')" "=>" \
  || fail "captures are not counted"
contains "$(prom 'sum(wg_outbox_published_total) > 0')" "=>" || fail "published records are not counted"
pass "metrics: API, worker, dispatcher, sweeper and monitor report to Prometheus"

for svc in api worker dispatcher sweeper monitor; do
  metrics="$(dc exec -T "$svc" python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:9100/metrics', timeout=5).read().decode())")"
  contains "$metrics" "wg_" || fail "$svc serves no metrics"
  for secret in "$capture_token" "$flooded_token" "$token" "$api_key" "$dest_secret" "$payload_secret" \
                "$captured_event" "$endpoint_id" "smoke@example.com" "receiver.example.com"; do
    contains "$metrics" "$secret" && fail "the metrics of $svc name a customer, an event or a secret"
  done
done
contains "$(curl -s "$BASE/metrics")" "wg_" && fail "nginx must not serve metrics"
pass "metrics name no customer, event or secret, and are not reachable through nginx"

[ "$(networks_of monitor)" = "${PROJECT}_backend ${PROJECT}_monitoring " ] || fail "monitor networks: '$(networks_of monitor)'"
[ "$(networks_of prometheus)" = "${PROJECT}_dashboards ${PROJECT}_monitoring " ] || fail "prometheus networks: '$(networks_of prometheus)'"
[ "$(networks_of grafana)" = "${PROJECT}_dashboards ${PROJECT}_operators " ] || fail "grafana networks: '$(networks_of grafana)'"
[ "$(docker port "$(dc ps -q grafana)")" = "3000/tcp -> 127.0.0.1:${GRAFANA_PORT}" ] \
  || fail "grafana must listen on this computer only: $(docker port "$(dc ps -q grafana)")"
for unused in REDIS_URL SECRET_KEY ENCRYPTION_KEYS; do
  dc exec -T monitor printenv "$unused" >/dev/null 2>&1 && fail "monitor must not be given $unused"
done
for svc in monitor prometheus grafana; do
  [ "$(docker inspect --format '{{.HostConfig.ReadonlyRootfs}} {{.HostConfig.CapDrop}}' "$(dc ps -q "$svc")")" = "true [ALL]" ] \
    || fail "$svc hardening"
  [ "$(dc exec -T "$svc" id -u)" != "0" ] || fail "$svc must not run as root"
done
monitor_psql() {
  (PGPASSWORD="$(env_value WG_MONITOR_DB_PASSWORD)"
   dc exec -T -e PGPASSWORD postgres psql -h 127.0.0.1 -U "$(env_value WG_MONITOR_DB_USER)" \
     -d "$DB_NAME" -v ON_ERROR_STOP=1 -tAc "$1")
}
[ "$(monitor_psql 'SELECT count(status) > 0 FROM delivery_attempts')" = "t" ] || fail "monitor role must read attempts"
for denied in 'SELECT body FROM webhook_events' 'SELECT destination_url FROM webhook_endpoints' \
              'SELECT email FROM users' 'SELECT response_body_excerpt FROM delivery_attempts' \
              'SELECT id FROM endpoint_signing_secrets' 'SELECT id FROM audit_logs' 'DELETE FROM outbox' \
              "UPDATE webhook_events SET status = 'dead'" 'CREATE TABLE smoke_should_fail (i int)'; do
  if monitor_psql "$denied" >/dev/null 2>&1; then fail "monitor role must not be able to: $denied"; fi
done
contains "$(dc exec -T monitor printenv DATABASE_URL)" "postgresql://$(env_value WG_MONITOR_DB_USER):" \
  || fail "monitor must connect as its own database role"
pass "monitoring services: own networks, no secrets, non-root, read-only; the monitor's role only counts"

GRAFANA="http://127.0.0.1:${GRAFANA_PORT}"
[ "$(http_status "$GRAFANA/api/search")" = "401" ] || fail "grafana must ask for a password"
grafana_get() {  # the password goes through stdin, never argv
  curl -s -K - "$GRAFANA$1" <<<"user = \"admin:$(env_value WG_GRAFANA_ADMIN_PASSWORD)\""
}
contains "$(grafana_get /api/dashboards/uid/webhookguard)" "WebhookGuard operations" || fail "grafana does not show the dashboard"
contains "$(grafana_get '/api/datasources/proxy/uid/prometheus/api/v1/query?query=up')" '"job":"monitor"' \
  || fail "grafana cannot query prometheus"
pass "grafana: password required, dashboard loaded, prometheus reachable"

dc stop worker >/dev/null
fired=""
for _ in $(seq 1 50); do
  if contains "$(prom 'ALERTS{alertname="NoWorkerConnected",alertstate="firing"}')" "=> 1 @"; then
    fired=1
    break
  fi
  sleep 5
done
[ -n "$fired" ] || fail "no alert after the worker stopped: $(prom ALERTS)"
contains "$(prom 'ALERTS{alertstate="firing",alertname=~"CapturesFailing|DatabasePoolFull|ProcessStuck|QueueUnreachable"}')" "=>" \
  && fail "alerts about healthy parts: $(prom ALERTS)"
pass "alert NoWorkerConnected fires after the worker stops"

# Captures must not depend on the dashboard, not even when Nginx starts (ADR-041).
dc stop frontend >/dev/null
dc restart nginx >/dev/null
for _ in $(seq 20); do
  [ "$(http_status "$BASE/health")" = "200" ] && break
  sleep 1
done
no_dashboard="$(http_status -X POST "$BASE/webhooks/in/$capture_token" -H 'X-GitHub-Delivery: smoke-no-dashboard' -d '{}')"
[ "$no_dashboard" = "202" ] || fail "capture without the dashboard returned $no_dashboard"
case "$(http_status "$BASE/login")" in 502|504) ;; *) fail "expected 502/504 without the dashboard" ;; esac
pass "captures work while the dashboard is down and Nginx restarts"

# Force an upstream failure (502) on the capture path, then inspect all nginx output.
dc stop api >/dev/null
# A stopped container's address may refuse (502) or time out (504); both log upstream errors.
upstream_status="$(http_status -X POST "$BASE/webhooks/in/$token?sig=query-secret" -d '{}')"
case "$upstream_status" in 502|504) ;; *) fail "expected 502/504 with api stopped, got $upstream_status" ;; esac
sleep 1
nginx_logs="$(dc logs --no-color nginx 2>&1)"
contains "$nginx_logs" '/webhooks/in/[REDACTED]' || fail "nginx did not log redacted path"
contains "$nginx_logs" "$token" && fail "capture token leaked to nginx logs"
contains "$nginx_logs" "query-secret" && fail "query string leaked to nginx logs"
contains "$nginx_logs" "$api_key" && fail "API key leaked to nginx logs"
contains "$nginx_logs" "$capture_token" && fail "issued capture token leaked to nginx logs"
contains "$nginx_logs" "$payload_secret" && fail "webhook payload leaked to nginx logs"
pass "capture token and query string absent from nginx access+error logs (incl. 413/5xx)"

# At WARNING it is only an interruption of PostgreSQL, which this test causes itself.
grep -q '"level": "ERROR".*"purge_failed"' <<<"$(dc logs --no-color sweeper 2>&1)" \
  && fail "the sweeper's role may not delete old data"
pass "the sweeper deletes old data with its own database role"

echo "All smoke checks passed."
