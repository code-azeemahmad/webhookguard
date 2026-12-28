#!/usr/bin/env bash
# Deploys the dashboard to Cloudflare: a Worker, and the front on Pages that has our domain (ADR-059). Runs on your own computer, in a checkout of
# the commit that runs on the server. Deploy the server first.
# Usage: scripts/deploy-dashboard.sh <dashboard's name> <API's name>
#        scripts/deploy-dashboard.sh app.example.com api.example.com
# Needs Node 24, gh (signed in), and once what docs/deployment.md lists, "Dashboard on Cloudflare".
set -euo pipefail
cd "$(dirname "$0")/.."

fail() { echo "FAIL  $1" >&2; exit 1; }
[ "$#" = 2 ] || fail "usage: scripts/deploy-dashboard.sh <dashboard's name> <API's name>"
DASHBOARD="$1"
API="$2"
for name in "$DASHBOARD" "$API"; do
  [[ "$name" =~ ^[a-z0-9-]+(\.[a-z0-9-]+)+$ ]] || fail "not a name in lower case: $name"
done
[ "$DASHBOARD" != "$API" ] || fail "the dashboard and the API need different names"

[ -z "$(git status --porcelain)" ] || fail "this checkout has local changes"
COMMIT="$(git rev-parse HEAD)"
# A run that has not finished has no conclusion, and does not count.
passed="$(gh run list --workflow ci.yml --branch main --event push --commit "$COMMIT" \
  --json conclusion --jq 'any(.[]; .conclusion == "success")')" || fail "cannot ask GitHub about CI"
[ "$passed" = "true" ] || fail "CI on main has not passed for commit $COMMIT"
echo "PASS  CI on main has passed for commit ${COMMIT:0:12}"

# The API must already accept this dashboard, or nobody could sign in.
allowed="$(curl -s --max-time 15 -o /dev/null -w '%header{access-control-allow-origin}' \
  -H "Origin: https://$DASHBOARD" "https://$API/api/v1/auth/me" || true)"
[ "$allowed" = "https://$DASHBOARD" ] || fail "https://$API does not answer, or not to https://$DASHBOARD: deploy the server first"
echo "PASS  https://$API accepts https://$DASHBOARD"

cd frontend
npm ci --ignore-scripts --no-fund --no-audit
export NEXT_PUBLIC_API_ORIGIN="https://$API" NEXT_TELEMETRY_DISABLED=1 WRANGLER_SEND_METRICS=false
npx --no-install opennextjs-cloudflare build
npx --no-install opennextjs-cloudflare deploy
(cd front && npx --no-install wrangler pages deploy --branch main --commit-hash "$COMMIT")

policy="$(curl -s --retry 10 --retry-delay 6 --retry-all-errors --fail --max-time 20 -o /dev/null \
  -w '%header{content-security-policy}' "https://$DASHBOARD/login" || true)"
[[ "$policy" == *"connect-src 'self' https://$API;"* ]] || fail "https://$DASHBOARD does not answer with this version"
echo "PASS  https://$DASHBOARD runs commit ${COMMIT:0:12}"
