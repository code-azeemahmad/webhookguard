#!/usr/bin/env bash
# Deploys the images named in .env on this server (ADR-046). Run it on the server, in a checkout
# of the commit the images were built from. Setting up: docs/deployment.md, "Production server".
# Usage: scripts/deploy.sh              (Docker with Compose 2.24.4+, gh 2.68+ signed in, git)
#        scripts/deploy.sh --rollback   back to an earlier version: leaves the database as it is
set -euo pipefail
cd "$(dirname "$0")/.."

fail() { echo "FAIL  $1" >&2; exit 1; }
setting() { sed -n "s/^$1=//p" .env | tail -1; }
dc() { docker compose -f docker-compose.yml -f docker-compose.production.yml "$@"; }

case "${1:-}" in
  "") rollback=no ;;
  --rollback) rollback=yes ;;
  *) fail "usage: scripts/deploy.sh [--rollback]" ;;
esac
[ -f .env ] || fail "no .env"
[ "$(stat -c %a .env)" = "600" ] || fail ".env holds every secret: chmod 600 .env"
grep -qE '^[^#].*change-me' .env && fail ".env still has placeholders (change-me)"
DOMAIN="$(setting WG_DOMAIN)"
[ -n "$DOMAIN" ] || fail "WG_DOMAIN is not set"
case "$(setting APP_ENV)" in staging | production) ;; *) fail "APP_ENV must be staging or production" ;; esac

COMMIT="$(git rev-parse HEAD)"
[ -z "$(git status --porcelain --untracked-files=no)" ] || fail "this checkout has local changes"
for name in WG_BACKEND_IMAGE WG_FRONTEND_IMAGE; do
  image="$(setting $name)"
  [[ "$image" =~ ^ghcr\.io/([a-z0-9._-]+/[a-z0-9._-]+)/(backend|frontend)@sha256:[0-9a-f]{64}$ ]] \
    || fail "$name must be ghcr.io/OWNER/REPOSITORY/...@sha256:..."
  repository="${BASH_REMATCH[1]}"
  [ "WG_${BASH_REMATCH[2]^^}_IMAGE" = "$name" ] || fail "$name names the wrong image"
  # Built by our workflow, on main, from exactly this commit: the settings of Nginx, Redis and the
  # database are not in the images and must fit them.
  gh attestation verify "oci://$image" --repo "$repository" --source-ref refs/heads/main \
    --signer-workflow "$repository/.github/workflows/ci.yml" --source-digest "$COMMIT" >/dev/null \
    || fail "$name was not built by CI on main from commit $COMMIT"
  echo "PASS  $name comes from commit ${COMMIT:0:12}"
done

WG_SETTINGS_VERSION="$(git rev-parse HEAD:infrastructure)"
export WG_SETTINGS_VERSION
dc pull --quiet
if ! dc run --rm --no-deps -T --entrypoint /bin/sh certbot -c 'test -f /certs/fullchain.pem'; then
  echo "Getting the first certificate for $DOMAIN..."
  dc run --rm --no-deps -T --publish 80:80 certbot issue
fi

if [ "$rollback" = "yes" ]; then
  # An earlier version does not know the newer migrations, and its own would stop with an error.
  mapfile -t services < <(dc config --services | grep -vx migrate)
  dc up --detach --wait --wait-timeout 300 --no-deps "${services[@]}"
else
  # Migrations run first; the services wait for them.
  dc up --detach --wait --wait-timeout 300
fi
curl -sf --retry 5 --retry-delay 2 --retry-all-errors "https://$DOMAIN/health" >/dev/null \
  || fail "https://$DOMAIN/health does not answer"
echo "PASS  https://$DOMAIN runs commit ${COMMIT:0:12}"
