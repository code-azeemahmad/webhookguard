#!/bin/sh
# Run by the nginx image's entrypoint before Nginx starts (production only, ADR-046).
# Nginx reads its certificate only when it starts or reloads.
set -eu

watch_certificate() {
  seen="$(cksum < /certs/fullchain.pem)"
  while sleep "${WG_CERTIFICATE_CHECK_SECONDS:-3600}"; do
    now="$(cksum < /certs/fullchain.pem)" || continue
    [ "$now" = "$seen" ] && continue
    # If the new files are unusable, Nginx keeps the old ones and says so in its log.
    nginx -s reload && seen="$now"
  done
}

[ -r /certs/fullchain.pem ] && [ -r /certs/privkey.pem ] || {
  echo "No certificate yet: see 'Production server' in docs/deployment.md" >&2
  exit 1
}
watch_certificate &
