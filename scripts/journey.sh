#!/usr/bin/env bash
# Goes through the dashboard as a customer, in a real browser against an isolated Compose stack
# (T066, docs/testing.md). Nothing leaves this computer: a stand-in receives the webhooks.
# Usage: scripts/journey.sh   (Docker with Compose v2, Chrome, and `npm ci` done in frontend/)
# With JOURNEY_IMAGE_TAG it tests the existing images with that tag, and keeps them.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PROJECT="wg-journey-$$"
PORT="${JOURNEY_HTTP_PORT:-18095}"
IMAGE_TAG="${JOURNEY_IMAGE_TAG:-$PROJECT}"
BUILD=(--build)
[ -z "${JOURNEY_IMAGE_TAG:-}" ] || BUILD=(--no-build)
OCTET=$(( (RANDOM % 200) + 20 ))
WORK="$(mktemp -d)"
[ -d "$WORK" ] || exit 1
export LOAD_DIR="$WORK" RECEIVER_LOG=1

# Every placeholder gets a value of its own; the encryption key has a format.
while IFS= read -r line; do
  case "$line" in
    ENCRYPTION_KEYS=*) echo "ENCRYPTION_KEYS=journey:$(openssl rand -base64 32)" ;;
    *=change-me*) echo "${line%%=*}=$(openssl rand -hex 24)" ;;
    NGINX_HTTP_PORT=*) echo "NGINX_HTTP_PORT=$PORT" ;;
    PUBLIC_BASE_URL=*) echo "PUBLIC_BASE_URL=http://localhost:$PORT" ;;
    WG_PROXY_SUBNET=*) echo "WG_PROXY_SUBNET=10.245.${OCTET}.0/24" ;;
    WG_NGINX_PROXY_IP=*) echo "WG_NGINX_PROXY_IP=10.245.${OCTET}.10" ;;
    BACKEND_IMAGE_TAG=*) echo "BACKEND_IMAGE_TAG=$IMAGE_TAG" ;;
    FRONTEND_IMAGE_TAG=*) echo "FRONTEND_IMAGE_TAG=$IMAGE_TAG" ;;
    *) echo "$line" ;;
  esac
done < "$ROOT/.env.example" > "$WORK/.env"

# The load test's destination, and its certificate.
dc() {
  docker compose --project-directory "$ROOT" --project-name "$PROJECT" --env-file "$WORK/.env" \
    -f "$ROOT/docker-compose.yml" -f "$ROOT/tests/load/compose.load.yml" "$@"
}
cleanup() {
  status=$?
  if [ "$status" -ne 0 ]; then dc logs --no-color --tail 30 >&2 || true; fi
  dc down --volumes --remove-orphans >/dev/null 2>&1 || true
  [ -n "${JOURNEY_IMAGE_TAG:-}" ] \
    || docker image rm "webhookguard-backend:$IMAGE_TAG" "webhookguard-frontend:$IMAGE_TAG" >/dev/null 2>&1 || true
  rm -f "${WORK:?}/.env" "${WORK:?}/cert.pem" "${WORK:?}/key.pem" "${WORK:?}/sent"
  rmdir "${WORK:?}" || true
  exit "$status"
}
trap cleanup EXIT

openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=journey" -addext "subjectAltName=DNS:*.example.com" \
  -keyout "$WORK/key.pem" -out "$WORK/cert.pem" 2>/dev/null
chmod 644 "$WORK/key.pem"  # throwaway; the receiver runs as another user
dc up "${BUILD[@]}" --detach --wait --wait-timeout 180 nginx frontend worker dispatcher sweeper receiver >/dev/null
JOURNEY_URL="http://localhost:$PORT" JOURNEY_SENT="$WORK/sent" timeout 240 node "$ROOT/frontend/e2e/journey.mjs"
got="$(dc logs --no-color receiver | grep -c "$(cat "$WORK/sent")" || true)"
[ "$got" = "2" ] || { echo "FAIL  the destination got the original webhook $got times, not 2" >&2; exit 1; }
echo "ok  the destination got the original webhook, and its replay"
