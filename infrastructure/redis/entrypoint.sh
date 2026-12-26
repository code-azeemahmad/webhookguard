#!/bin/sh
# Redis entrypoint (ADR-023): renders the server config and ACL users into a private tmpfs,
# then execs redis-server. Passwords come from the environment, are stored only as SHA-256
# hashes, and never appear on a command line (printf is a shell builtin).
# Users and permissions: /etc/redis/acl.rules (shared with the integration tests).
set -eu
umask 077

# Overridable only so tests can render into a scratch directory.
RULES="${WG_REDIS_ACL_RULES:-/etc/redis/acl.rules}"
CONF="${WG_REDIS_CONF:-/tmp/redis.conf}"
ACL="${WG_REDIS_ACL_FILE:-/tmp/users.acl}"

printf 'user default off resetpass resetkeys resetchannels -@all\n' > "$ACL"
while read -r name rules; do
  case "$name" in ''|'#'*) continue ;; esac
  case "$rules" in
    *'#'*) echo "redis-entrypoint: inline comments are not allowed in acl.rules" >&2; exit 1 ;;
  esac
  case "$name" in
    wg_*) ;;
    *) echo "redis-entrypoint: invalid user name in acl.rules" >&2; exit 1 ;;
  esac
  suffix=$(printf '%s' "${name#wg_}" | tr 'a-z' 'A-Z')
  case "$suffix" in *[!A-Z]*|'') echo "redis-entrypoint: invalid user name" >&2; exit 1 ;; esac
  var="WG_REDIS_${suffix}_PASSWORD"
  eval "password=\${$var:-}"
  if [ -z "$password" ]; then
    echo "redis-entrypoint: $var is not set" >&2
    exit 1
  fi
  hash=$(printf '%s' "$password" | sha256sum | cut -d' ' -f1)
  printf 'user %s reset on #%s %s\n' "$name" "$hash" "$rules" >> "$ACL"
done < "$RULES"
unset password

# Broker/cache only (ADR-002): no persistence; never evict broker keys. Writes past
# maxmemory fail with OOM, which publishers must treat as "not published".
MAXMEMORY="${WG_REDIS_MAXMEMORY:-64mb}"
case "$MAXMEMORY" in
  *[!0-9kmgbKMGB]*|'') echo "redis-entrypoint: invalid WG_REDIS_MAXMEMORY" >&2; exit 1 ;;
esac
printf 'aclfile %s\nsave ""\nappendonly no\nmaxmemory %s\nmaxmemory-policy noeviction\n' \
  "$ACL" "$MAXMEMORY" > "$CONF"
exec redis-server "$CONF"
