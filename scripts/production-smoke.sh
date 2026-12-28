#!/usr/bin/env bash
# Runs the production stack (docker-compose.production.yml) with a certificate of its own and
# checks what differs from development (ADR-046). Isolated, and always removed afterwards.
# Usage: SMOKE_IMAGE_TAG=<tag of built images> scripts/production-smoke.sh
# SMOKE_FIREWALL=yes also changes the firewall of this computer: only where that does no harm (CI).
# Not covered: getting a certificate from Let's Encrypt, which needs a public name.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TAG="${SMOKE_IMAGE_TAG:?the tag of the images to test}"
PROJECT="wg-prod-smoke-$$"
DOMAIN=api.example.com
DASHBOARD=webhookguard-dashboard.a-rather-long-name.example.com  # long names need room in Nginx
HTTP="${SMOKE_HTTP_PORT:-18081}"
HTTPS="${SMOKE_HTTPS_PORT:-18443}"
BRIDGES="w$(( RANDOM % 1000 ))"
OCTET=$(( (RANDOM % 200) + 20 ))
WORK="$(mktemp -d)"
[ -d "$WORK" ] || exit 1

while IFS= read -r line; do
  case "$line" in
    APP_ENV=*) echo "APP_ENV=production" ;;
    ENCRYPTION_KEYS=*) echo "ENCRYPTION_KEYS=smoke:$(openssl rand -base64 32)" ;;
    *=change-me*) echo "${line%%=*}=$(openssl rand -hex 24)" ;;
    WG_PROXY_SUBNET=*) echo "WG_PROXY_SUBNET=10.246.${OCTET}.0/24" ;;
    WG_NGINX_PROXY_IP=*) echo "WG_NGINX_PROXY_IP=10.246.${OCTET}.10" ;;
    *) echo "$line" ;;
  esac
done < "$ROOT/.env.example" > "$WORK/.env"
cat >> "$WORK/.env" <<SETTINGS
WG_DOMAIN=$DOMAIN
WG_DASHBOARD_DOMAIN=$DASHBOARD
WG_ACME_EMAIL=ops@example.com
WG_BACKEND_IMAGE=webhookguard-backend:$TAG
WG_HTTP_PORT=$HTTP
WG_HTTPS_PORT=$HTTPS
WG_CERTIFICATE_CHECK_SECONDS=2
WG_BRIDGE_PREFIX=$BRIDGES
WG_BACKUP_REPOSITORY=/backups/smoke
WG_BACKUP_PASSWORD=$(openssl rand -hex 24)
WG_BACKUP_DB_PASSWORD=$(openssl rand -hex 24)
SETTINGS

dc() {
  docker compose --project-directory "$ROOT" --project-name "$PROJECT" --env-file "$WORK/.env" \
    -f "$ROOT/docker-compose.yml" -f "$ROOT/docker-compose.production.yml" "$@"
}
# shellcheck source=scripts/rollout.sh
. "$ROOT/scripts/rollout.sh"
cleanup() {
  status=$?
  if [ "$status" -ne 0 ]; then { dc ps --all; dc logs --no-color --tail 30; } >&2 || true; fi
  dc down --volumes --remove-orphans >/dev/null 2>&1 || true
  rm -f "${WORK:?}/.env" "${WORK:?}/privkey.pem" "${WORK:?}/fullchain.pem" "${WORK:?}/old.pem" \
    "${WORK:?}/headers"
  rmdir "${WORK:?}" || true
  exit "$status"
}
trap cleanup EXIT
pass() { echo "PASS  $1"; }
fail() { echo "FAIL  $1" >&2; exit 1; }
status_of() { curl -s -o /dev/null -w '%{http_code}' --max-time 10 "$@" || true; }
https() {
  curl -s --max-time 10 --cacert "$WORK/fullchain.pem" --resolve "$DOMAIN:$HTTPS:127.0.0.1" "$@"
}
# As after a renewal: certbot's hook hands the files over, with the rights of the real service.
hand_over_certificate() {
  openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=$DOMAIN" -addext "subjectAltName=DNS:$DOMAIN" \
    -keyout "$WORK/privkey.pem" -out "$WORK/fullchain.pem" 2>/dev/null
  dc run --rm --no-deps -T --entrypoint /bin/sh -e RENEWED_LINEAGE=/new \
    -v "$WORK/privkey.pem:/new/privkey.pem:ro" -v "$WORK/fullchain.pem:/new/fullchain.pem:ro" \
    certbot /copy-certificate.sh >/dev/null 2>&1 || fail "copy-certificate.sh"
}

dc build --quiet backup
hand_over_certificate
roll_out migrate >/dev/null 2>&1 || fail "the stack does not start"
pass "the stack starts with APP_ENV=production"

[ "$(https "https://$DOMAIN:$HTTPS/health")" = '{"success":true,"data":{"status":"ok"}}' ] || fail "GET /health over HTTPS"
[ -z "$(dc ps --all --quiet frontend)" ] || fail "the dashboard must not run here"
https -D "$WORK/headers" -o /dev/null "https://$DOMAIN:$HTTPS/login"
grep -qi '^strict-transport-security: max-age=31536000' "$WORK/headers" || fail "no HSTS header"
grep -q '^HTTP/2 404' "$WORK/headers" || fail "there must be no pages here: $(head -1 "$WORK/headers")"
for path in /docs /openapi.json; do
  [ "$(https -o /dev/null -w '%{http_code}' "https://$DOMAIN:$HTTPS$path")" = "404" ] || fail "$path must not exist"
done
[ "$(https -o /dev/null -w '%{http_code}' "https://$DOMAIN:$HTTPS/health/ready")" = "403" ] || fail "/health/ready must be 403"
https --tls-max 1.1 -o /dev/null "https://$DOMAIN:$HTTPS/health" 2>/dev/null && fail "TLS 1.1 must be refused"
pass "HTTPS: the API and no pages, HSTS, no docs, no old TLS"

# The dashboard on its own host (ADR-059).
api="https://$DOMAIN:$HTTPS/api/v1"
ask() { # origin, path
  https -D "$WORK/headers" -o /dev/null -X OPTIONS "https://$DOMAIN:$HTTPS$2" -H "Origin: $1" \
    -H 'Access-Control-Request-Method: POST' -H 'Access-Control-Request-Headers: content-type'
}
# More often than signing in is allowed: questions must not count.
for _ in $(seq 1 15); do ask "https://$DASHBOARD" /api/v1/auth/login; done
grep -q '^HTTP/2 204' "$WORK/headers" || fail "the browser's question before a request: $(head -1 "$WORK/headers")"
for header in "allow-origin: https://$DASHBOARD" 'allow-credentials: true' 'allow-headers: Content-Type' \
  'allow-methods: GET, POST, PUT, PATCH, DELETE'; do
  grep -qi "^access-control-$header"$'\r' "$WORK/headers" || fail "no access-control-$header"
done
for origin in "https://$DOMAIN" https://evil.example "http://$DASHBOARD" "https://$DASHBOARD.evil.example" null; do
  ask "$origin" /api/v1/auth/login
  grep -qi '^access-control-' "$WORK/headers" && fail "$origin must not be allowed"
done
ask "https://$DASHBOARD" /webhooks/in/x
grep -qi '^access-control-' "$WORK/headers" && fail "only the API is for the dashboard"
https -D "$WORK/headers" -o /dev/null -H "Origin: https://$DASHBOARD" "$api/auth/me"
{ grep -q '^HTTP/2 401' "$WORK/headers" && grep -qi "^access-control-allow-origin: https://$DASHBOARD" "$WORK/headers" \
  && grep -qi '^vary: origin' "$WORK/headers"; } || fail "the dashboard must be able to read errors"
[ "$(https -o /dev/null -w '%{http_code}' -X POST "$api/auth/login" -H "Origin: https://$DOMAIN" \
  -H 'Content-Type: application/json' -d '{}')" = "403" ] || fail "only the dashboard may sign in"
pass "the dashboard's origin, and no other, may use the API from a browser"

credentials='{"email":"smoke@example.com","password":"smoke-test-password-123"}'
for action in register login; do
  https -D "$WORK/headers" -o /dev/null -X POST "https://$DOMAIN:$HTTPS/api/v1/auth/$action" \
    -H "Origin: https://$DASHBOARD" -H 'Content-Type: application/json' -d "$credentials"
done
grep -qiE '^set-cookie: __Host-wg_session=.*secure' "$WORK/headers" || fail "sign-in must set a secure cookie"
pass "signing in sets a cookie that is only sent over HTTPS"
for _ in $(seq 1 15); do
  https -D "$WORK/headers" -o /dev/null -X POST "$api/auth/login" -H "Origin: https://$DASHBOARD" \
    -H 'Content-Type: application/json' -d '{}'
done
{ grep -q '^HTTP/2 429' "$WORK/headers" && grep -qi "^access-control-allow-origin: https://$DASHBOARD" "$WORK/headers" \
  && grep -qi '^strict-transport-security' "$WORK/headers"; } || fail "the dashboard must be able to read refusals of Nginx"
pass "the dashboard can read that there were too many requests"

host="Host: $DOMAIN"
[ "$(curl -s -o /dev/null -w '%{http_code} %{redirect_url}' -H "$host" "http://127.0.0.1:$HTTP/login?a=1")" \
  = "301 https://$DOMAIN/login?a=1" ] || fail "plain HTTP must redirect to HTTPS"
[ "$(status_of -X POST -H "$host" "http://127.0.0.1:$HTTP/webhooks/in/x" -d '{}')" = "403" ] \
  || fail "plain HTTP must not accept or redirect webhooks"
[ "$(status_of "http://127.0.0.1:$HTTP/health")" = "000" ] || fail "unknown names must get no answer over HTTP"
[ "$(status_of -k "https://127.0.0.1:$HTTPS/health")" = "000" ] || fail "unknown names must get no certificate"
[ "$(https -H 'Host: other.example' -o /dev/null -w '%{http_code}' "https://$DOMAIN:$HTTPS/health" || true)" = "421" ] \
  || fail "a wrong Host header must be refused over HTTPS"
pass "plain HTTP only redirects; unknown names get nothing"

dc run --rm --no-deps -T --entrypoint /bin/sh certbot -c \
  'certbot --version && mkdir -p /var/www/acme/.well-known/acme-challenge && echo proof > /var/www/acme/.well-known/acme-challenge/token' \
  >/dev/null 2>&1 || fail "certbot does not run"
[ "$(curl -s -H "$host" "http://127.0.0.1:$HTTP/.well-known/acme-challenge/token")" = "proof" ] \
  || fail "certbot's answer for Let's Encrypt is not served"
pass "certificate checks are answered"

if [ "${SMOKE_FIREWALL:-no}" = "yes" ]; then
  # Through the egress proxy, as deliveries go. A name shows that DNS works too.
  through_proxy() {
    dc exec -T worker python -c '
import socket, sys
with socket.create_connection(("egress-proxy", 4750), 15) as conn:
    conn.sendall(f"CONNECT {sys.argv[1]} HTTP/1.1\r\nHost: {sys.argv[1]}\r\n\r\n".encode())
    print(conn.recv(100).split()[1].decode())
' "$1"
  }
  for check in egress-check grafana-check; do
    before="$(dc run --rm --no-deps -T "$check" 2>&1)" && fail "$check must notice a missing firewall"
    [ "$(grep -c 'the server itself can be reached' <<<"$before")" = "2" ] || fail "$check must try both networks: $before"
  done
  [ "$(through_proxy 1.1.1.1:80)" = "200" ] || fail "port 80 must be reachable before the firewall is on"
  # Twice: a second run must change nothing.
  for _ in 1 2; do sudo WG_BRIDGE_PREFIX="$BRIDGES" "$ROOT/scripts/firewall.sh" apply; done
  [ "$(sudo iptables -S DOCKER-USER | grep -c -- "-i $BRIDGES-egress ")" = "1" ] || fail "the rules must exist once"
  for check in egress-check grafana-check; do
    dc run --rm --no-deps -T "$check" || fail "$check must accept the firewall"
  done
  [ "$(through_proxy example.com:443)" = "200" ] || fail "deliveries must still go out"
  [ "$(through_proxy 1.1.1.1:80)" != "200" ] || fail "port 80 must be closed"
  # Installed for good, as on a server: the service runs, and its rules are there.
  sudo WG_BRIDGE_PREFIX="$BRIDGES" "$ROOT/scripts/firewall.sh" install 2>/dev/null
  cmp -s "$ROOT/scripts/firewall.sh" /usr/local/sbin/webhookguard-firewall || fail "firewall.sh must install itself"
  systemctl is-active --quiet webhookguard-firewall || fail "the firewall's service must run"
  pass "the firewall lets deliveries out and nothing else"
fi

# A failed migration must leave the running version alone; the settings differ, so that everything
# would be replaced.
api="$(dc ps --quiet api)"
MIGRATION_LOCK_TIMEOUT=nonsense WG_SETTINGS_VERSION=next roll_out migrate >/dev/null 2>&1 \
  && fail "a failed migration must stop the deployment"
[ "$(dc ps --quiet api)" = "$api" ] || fail "a failed migration must not replace the API"
https --fail -o /dev/null "https://$DOMAIN:$HTTPS/health" || fail "a failed migration must not stop the API"
pass "a failed migration leaves the running version alone"

nginx="$(dc ps --quiet nginx)"
WG_SETTINGS_VERSION=next roll_out keep-database >/dev/null 2>&1 || fail "the next version does not start"
[ "$(dc ps --quiet nginx)" != "$nginx" ] || fail "changed settings must replace Nginx"
https --fail -o /dev/null "https://$DOMAIN:$HTTPS/health" || fail "the next version does not answer"
pass "changed settings reach the containers"

# A deployment can give the API a new address.
api="$(dc ps --quiet api)"
docker network disconnect "${PROJECT}_proxy" "$api"
sleep 7  # long enough for Nginx to look the name up and find nothing
docker network connect --alias api --ip "10.246.${OCTET}.77" "${PROJECT}_proxy" "$api"
for _ in $(seq 1 10); do
  if https --fail -o /dev/null "https://$DOMAIN:$HTTPS/health"; then moved=yes; break; fi
  sleep 1
done
[ "${moved:-}" = "yes" ] || fail "Nginx does not find the API at its new address"
pass "Nginx follows the API to a new address"

cp "$WORK/fullchain.pem" "$WORK/old.pem"
hand_over_certificate
for _ in $(seq 1 15); do
  # --cacert is the new certificate, so this fails for as long as Nginx shows the old one.
  if https -o /dev/null "https://$DOMAIN:$HTTPS/health"; then renewed=yes; break; fi
  sleep 1
done
[ "${renewed:-}" = "yes" ] || fail "Nginx does not pick up a new certificate"
cmp -s "$WORK/old.pem" "$WORK/fullchain.pem" && fail "the certificate did not change"
pass "a renewed certificate is used without a restart"
# --- Losing the database (T065) -------------------------------------------------------------
psql_as() { # user, password, statement
  PGPASSWORD="$2" dc exec -T -e PGPASSWORD postgres psql -h 127.0.0.1 -U "$1" -d webhookguard -Atc "$3" 2>&1 || true
}
backup_password="$(sed -n 's/^WG_BACKUP_DB_PASSWORD=//p' "$WORK/.env")"
grep -q 'permission denied' <<<"$(psql_as webhookguard_backup "$backup_password" "DELETE FROM users")" \
  || fail "the backup role must not change anything"
dc exec -T backup sh /backup.sh once >/dev/null || fail "backup"
# Stopping during a backup must leave no lock behind, which would block later ones.
# A locked table makes the backup wait, so that it is certainly running.
dc exec -T -d postgres sh -c \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "BEGIN; LOCK TABLE users; SELECT pg_sleep(50)"'
sleep 2
dc exec -T -d backup sh /backup.sh once
for _ in $(seq 1 30); do  # restic opens the storage twice before it starts, which takes seconds
  [ -z "$(dc exec -T backup sh -c 'ls /backups/smoke/locks')" ] || { locked=yes; break; }
  sleep 0.5
done
[ "${locked:-}" = "yes" ] || fail "no backup was running: the test proves nothing"
dc stop backup >/dev/null 2>&1
dc exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -qAtc \
  "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE query LIKE '"'%pg_sleep(50)%'"' AND pid <> pg_backend_pid()"' >/dev/null
[ -z "$(dc run --rm --no-deps -T --entrypoint ls backup /backups/smoke/locks 2>/dev/null)" ] \
  || fail "stopping during a backup must leave no lock ($(dc ps --all --format '{{.Status}}' backup))"
dc up --detach --wait --wait-timeout 60 --no-deps backup >/dev/null 2>&1 || fail "the backup service does not start again"
drill="$(dc exec -T backup sh /backup.sh drill)" || fail "restore drill"
grep -q 'backup_drill_done schema=[0-9]* users=1 ' <<<"$drill" || fail "restore drill: $drill"
restore_backup >/dev/null 2>&1 && fail "restoring must refuse a database with data"
dc exec -T -e PGPASSWORD=wrong backup sh /backup.sh once >/dev/null 2>&1 && fail "a failed dump must be reported"
# In its place it must be able to read when the last backup was. Prometheus does not run here.
[ "$(WG_BACKUP_INTERVAL_SECONDS=-900 dc run --rm --no-deps -T report problems 2>/dev/null | tr '\n' ' ')" \
  = "AlertsUnavailable AddressUnreachable BackupTooOld " ] || fail "the report must notice an old backup"
[ "$(dc run --rm --no-deps -T report problems 2>/dev/null | tr '\n' ' ')" \
  = "AlertsUnavailable AddressUnreachable " ] || fail "the report must see the backup"
pass "the report on alerts sees the backups and the disk"
[ "$(dc exec -T backup restic snapshots --json | python3 -c 'import json, sys; print(len(json.load(sys.stdin)) > 0)')" = "True" ] \
  || fail "no backups are kept"

dc stop >/dev/null 2>&1
older="$(dc run --rm --no-deps -T --entrypoint restic backup snapshots --no-lock --json 2>/dev/null \
  | python3 -c 'import json, sys; print(json.load(sys.stdin)[-1]["id"])')" || fail "list the backups"
dc rm --force postgres >/dev/null 2>&1
docker volume rm "${PROJECT}_postgres-data" >/dev/null
restore_backup "$older" >/dev/null 2>&1 || fail "restoring into a new database"
roll_out migrate >/dev/null 2>&1 || fail "the restored database does not start"
[ "$(https -o /dev/null -w '%{http_code}' -X POST "https://$DOMAIN:$HTTPS/api/v1/auth/login" \
  -H "Origin: https://$DASHBOARD" -H 'Content-Type: application/json' -d "$credentials")" = "200" ] \
  || fail "the account from before the loss must work"
pass "a lost database comes back from the backup"
echo "Production smoke test passed."
