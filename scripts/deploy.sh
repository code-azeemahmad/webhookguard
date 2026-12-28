#!/usr/bin/env bash
# Deploys the backend image named in .env on this server (ADR-046). Run it on the server, in a checkout
# of the commit the image was built from. Setting up: docs/deployment.md, "Production server".
# Usage: scripts/deploy.sh              (Docker with Compose 2.24.4+, gh 2.68+ signed in, git,
#        scripts/deploy.sh --rollback    python3, openssl). --rollback goes back to an earlier
#                                        version and leaves the database as it is.
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck source=scripts/rollout.sh
. scripts/rollout.sh

fail() { echo "FAIL  $1" >&2; exit 1; }
dc() { docker compose -f docker-compose.yml -f docker-compose.production.yml "$@"; }

case "${1:-}" in
  "") database=migrate ;;
  --rollback) database=keep-database ;;
  *) fail "usage: scripts/deploy.sh [--rollback]" ;;
esac
[ -f .env ] || fail "no .env"
[ "$(stat -c %a .env)" = "600" ] || fail ".env holds every secret: chmod 600 .env"
grep -qE '^[^#].*change-me' .env && fail ".env still has placeholders (change-me)"

COMMIT="$(git rev-parse HEAD)"
[ -z "$(git status --porcelain --untracked-files=no)" ] || fail "this checkout has local changes"
# Whole directories from here are mounted, so an extra file would be used too.
[ -z "$(git status --porcelain --untracked-files=all --ignored -- infrastructure)" ] \
  || fail "infrastructure/ has files that are not in the commit"

# What Compose will really use: variables of this shell override .env. The full output has secrets.
used="$(dc config --format json | python3 -I -c '
import json, sys
services = json.load(sys.stdin)["services"]
backend = ["api", "dispatcher", "migrate", "monitor", "sweeper", "worker"]
backend = [services[name] for name in backend if name in services]
one = lambda values: values.pop() if len(values) == 1 else "different-values"
print(one({s["environment"]["APP_ENV"] for s in backend}))
print(services["certbot"]["environment"]["WG_DOMAIN"])
print(one({s["image"] for s in backend}))
print(one({s["environment"]["DASHBOARD_ORIGIN"] for s in backend}))
print(services["backup"]["environment"]["RESTIC_REPOSITORY"])
print("yes" if services.get("report", {}).get("environment", {}).get("WG_ALERT_PING_URL") else "no")
')" || fail "the settings cannot be read"
{ read -r app_env; read -r DOMAIN; read -r backend_image; read -r dashboard; read -r backups; read -r alerts; } <<<"$used"
case "$app_env" in staging | production) ;; *) fail "APP_ENV must be staging or production" ;; esac
[[ "$DOMAIN" =~ ^[a-z0-9-]+(\.[a-z0-9-]+)+$ ]] || fail "WG_DOMAIN must be one name in lower case"

[[ "$backups" == s3:https://* ]] || fail "WG_BACKUP_REPOSITORY must be s3:https://..., outside this server"

dashboard="${dashboard#https://}"
[[ "$dashboard" =~ ^[a-z0-9-]+(\.[a-z0-9-]+)+$ && "$dashboard" != "$DOMAIN" ]] \
  || fail "WG_DASHBOARD_DOMAIN must be another name than WG_DOMAIN, in lower case"
# The session cookie is only sent between names of one site (SameSite=Lax).
last_two() { grep -oE '[^.]+\.[^.]+$' <<<"$1"; }
[ "$(last_two "$dashboard")" = "$(last_two "$DOMAIN")" ] \
  || fail "WG_DASHBOARD_DOMAIN and WG_DOMAIN must be names under the same domain"

check_image() { # backend, image
  local repository
  [[ "$2" =~ ^ghcr\.io/([a-z0-9._-]+/[a-z0-9._-]+)/$1@sha256:[0-9a-f]{64}$ ]] \
    || fail "the $1 image must be ghcr.io/OWNER/REPOSITORY/$1@sha256:..."
  repository="${BASH_REMATCH[1]}"
  # Built by our workflow, on main, from exactly this commit: the settings of Nginx, Redis and the
  # database are not in the images and must fit them.
  gh attestation verify "oci://$2" --repo "$repository" --source-ref refs/heads/main \
    --signer-workflow "$repository/.github/workflows/ci.yml" --source-digest "$COMMIT" >/dev/null \
    || fail "the $1 image was not built by CI on main from commit $COMMIT"
  echo "PASS  the $1 image comes from commit ${COMMIT:0:12}"
}
check_image backend "$backend_image"

WG_SETTINGS_VERSION="$(git rev-parse HEAD:infrastructure)"
export WG_SETTINGS_VERSION
dc pull --quiet --ignore-buildable
dc build --quiet backup
dc run --rm --no-deps -T backup prepare || fail "the storage for backups cannot be used"

{ cmp -s scripts/firewall.sh /usr/local/sbin/webhookguard-firewall \
  && systemctl is-enabled --quiet webhookguard-firewall \
  && systemctl is-active --quiet webhookguard-firewall; } \
  || fail "the firewall is not installed, or an older one is: sudo scripts/firewall.sh install"
for check in egress-check grafana-check; do
  dc run --rm --no-deps -T "$check" || fail "the firewall for outgoing connections"
done

certificate="$(dc run --rm --no-deps -T --entrypoint /bin/sh certbot -c 'cat /certs/fullchain.pem 2>/dev/null || true')"
if ! openssl x509 -noout -checkhost "$DOMAIN" <<<"$certificate" 2>/dev/null | grep 'does match' >/dev/null; then
  [ -z "$(dc ps --quiet nginx)" ] || fail "the certificate is not for $DOMAIN, and getting one needs port 80.
      This takes the site down until the new version runs: stop nginx (docker compose stop nginx), then deploy again"
  echo "Getting a certificate for $DOMAIN..."
  dc run --rm --no-deps -T --publish 80:80 certbot issue
fi

roll_out "$database" || fail "not deployed. 'docker compose ps' shows what is running"
dc exec -T backup sh /backup.sh once || fail "the new version runs, but the database cannot be backed up"
echo "PASS  a backup was made"
curl -sf --retry 5 --retry-delay 2 --retry-all-errors --resolve "$DOMAIN:443:127.0.0.1" \
  "https://$DOMAIN/health" >/dev/null || fail "this server does not answer for https://$DOMAIN"
echo "PASS  this server runs commit ${COMMIT:0:12}"
curl -sf --retry 5 --retry-delay 2 --retry-all-errors "https://$DOMAIN/health" >/dev/null \
  || fail "https://$DOMAIN does not answer: check DNS and the firewall"
echo "PASS  https://$DOMAIN answers"
if [ "$alerts" = "yes" ]; then
  dc exec -T report python3 -I /report.py greet \
    || fail "the new version runs, but alerts cannot be sent: check WG_ALERT_PING_URL"
  echo "PASS  alerts are sent"
else
  echo "WARN  alerts reach nobody: set WG_ALERT_PING_URL and COMPOSE_PROFILES=monitoring" >&2
fi
