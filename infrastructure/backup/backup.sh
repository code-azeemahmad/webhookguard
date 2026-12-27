#!/bin/sh
# Encrypted backups of the database, and the proof that they can be restored (ADR-049).
#   prepare  checks access to the storage; creates the repository the first time
#   once     one backup
#   drill    restores the newest backup into a scratch database in this container
#   fetch    writes the newest backup to standard output (scripts/restore.sh)
#   run      a backup every WG_BACKUP_INTERVAL_SECONDS, a drill every week
# Connections and passwords come from the environment: PG*, RESTIC_*, AWS_*.
set -eu
umask 077

FILE=webhookguard.dump
TAG=webhookguard
INTERVAL="${WG_BACKUP_INTERVAL_SECONDS:-3600}"
WEEK=604800
HEALTHY=/tmp/last-success
SCRATCH="${PGDATA:?}/drill-${PG_MAJOR:?}"

say() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1"; }

prepare() {
  code=0
  restic cat config >/dev/null 2>/tmp/restic-error || code=$?
  case "$code" in
    0) ;;
    10) restic init --quiet && say "backup_repository_created" ;;  # 10: it does not exist
    *) cat /tmp/restic-error >&2; return 1 ;;
  esac
}

once() {
  # Uncompressed, so that restic finds what has not changed; it compresses itself. If pg_dump
  # fails, restic keeps nothing.
  restic backup --retry-lock 5m --quiet --host "$TAG" --tag "$TAG" --stdin-filename "$FILE" --stdin-from-command -- \
    pg_dump --format=custom --compress=0 --lock-wait-timeout=60s || return 1
  say "backup_done"
  restic forget --retry-lock 5m --quiet --host "$TAG" --tag "$TAG" --group-by host --prune \
    --keep-hourly 24 --keep-daily 14 --keep-weekly 4 || return 1
}

fetch() { restic dump --host "$TAG" --tag "$TAG" latest "/$FILE"; }

# In a subshell, so that the trap and the lock belong to the drill only.
drill() (
  exec 9>/tmp/drill.lock
  flock 9
  export PGHOST=/tmp PGUSER=postgres PGDATABASE=postgres
  unset PGPASSWORD
  # A server of its own, kept from one drill to the next, reachable through a socket in this
  # container only.
  [ -f "$SCRATCH/PG_VERSION" ] \
    || initdb --pgdata "$SCRATCH" --username postgres --auth trust --encoding UTF8 >/dev/null || exit 1
  # shellcheck disable=SC2329 # called by the trap
  drill_end() {
    rm -f "${SCRATCH:?}/$FILE"
    dropdb --if-exists --force drill >/dev/null 2>&1 || true
    pg_ctl stop --pgdata "$SCRATCH" --mode fast --silent >/dev/null 2>&1 || true
  }
  trap drill_end EXIT
  pg_ctl start --pgdata "$SCRATCH" --silent --wait --log /tmp/drill.log \
    --options "-c listen_addresses='' -c unix_socket_directories=/tmp" || exit 1
  dropdb --if-exists --force drill 2>/dev/null || exit 1
  createdb drill || exit 1
  export PGDATABASE=drill
  fetch > "$SCRATCH/$FILE" || exit 1
  # Rights and owners need the server's roles; the smoke test covers those.
  pg_restore --dbname drill --exit-on-error --no-owner --no-acl "$SCRATCH/$FILE" || exit 1
  found="$(psql --no-psqlrc --tuples-only --no-align --field-separator ' ' --set ON_ERROR_STOP=1 --command \
    "SELECT 'schema=' || version_num, 'users=' || (SELECT count(*) FROM users),
            'events=' || (SELECT count(*) FROM webhook_events) FROM alembic_version")" || exit 1
  [ -n "$found" ] || { say "backup_drill_failed: no schema version" >&2; exit 1; }
  say "backup_drill_done $found"
)

run() {
  trap 'exit 0' TERM INT
  date +%s > "$HEALTHY"
  # A restart does not postpone the drill for ever: the first one follows the first backup.
  next_drill=0
  while :; do
    ok=yes
    { prepare && once; } || { ok=no; say "backup_failed" >&2; }
    if [ "$ok" = "yes" ] && [ "$(date +%s)" -ge "$next_drill" ]; then
      if drill && restic check --retry-lock 5m --quiet --read-data-subset=5%; then
        next_drill=$(( $(date +%s) + WEEK ))
      else
        ok=no
        say "backup_drill_failed" >&2
      fi
    fi
    [ "$ok" = "no" ] || date +%s > "$HEALTHY"
    sleep "$INTERVAL" &
    wait $!
  done
}

# Unhealthy after two missed backups.
healthy() { [ $(( $(date +%s) - $(cat "$HEALTHY") )) -lt $(( INTERVAL * 2 + 1800 )) ]; }

case "${1:-}" in
  prepare) prepare ;;
  once) prepare && once ;;
  drill) drill ;;
  fetch) fetch ;;
  run) run ;;
  healthy) healthy ;;
  *) echo "Usage: prepare | once | drill | fetch | run" >&2; exit 2 ;;
esac
