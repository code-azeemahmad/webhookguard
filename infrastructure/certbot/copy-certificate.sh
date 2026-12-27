#!/bin/sh
# Certbot's deploy hook: hands a new certificate to Nginx, which runs as uid 101 and cannot read
# certbot's own files. The key goes first: Nginx looks for a changed certificate.
set -eu
umask 077
for name in privkey fullchain; do
  cp "$RENEWED_LINEAGE/$name.pem" "/certs/$name.pem.new"
  chown 101:101 "/certs/$name.pem.new"
  mv "/certs/$name.pem.new" "/certs/$name.pem"
done
