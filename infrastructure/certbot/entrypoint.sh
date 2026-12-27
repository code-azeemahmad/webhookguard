#!/bin/sh
# issue: gets the first certificate, before Nginx is started (port 80 must be free).
# renew: looks twice a day whether it is due, through the running Nginx.
set -eu
case "${1:-renew}" in
  issue)
    exec certbot certonly --standalone --non-interactive --agree-tos --no-eff-email \
      --email "$WG_ACME_EMAIL" --cert-name webhookguard --domain "$WG_DOMAIN" \
      --deploy-hook /copy-certificate.sh
    ;;
  renew)
    trap 'exit 0' TERM INT
    while :; do
      certbot renew --webroot --webroot-path /var/www/acme --non-interactive --quiet \
        --deploy-hook /copy-certificate.sh || echo "certificate renewal failed" >&2
      sleep 43200 &
      wait $!
    done
    ;;
  *)
    echo "Usage: issue | renew" >&2
    exit 2
    ;;
esac
