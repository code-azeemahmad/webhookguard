#!/bin/sh
# Encrypted backups of the database, and the proof that they can be restored (ADR-049).
#   prepare     checks access to the storage; creates the repository the first time
#   once        one backup
#   drill       restores the newest backup into a scratch database in this container
#   fetch [ID]  writes a backup, the newest by default, to standard output (scripts/restore.sh)
#   run         a backup every WG_BACKUP_INTERVAL_SECONDS, a drill every week
# Connections and passwords come from the environment: PG*, RESTIC_*, AWS_*.
set -eu
# shellcheck disable=SC3040 # busybox has it
set -o pipefail
umask 077

FILE=webhookguard.dump
TAG=webhookguard
INTERVAL="${WG_BACKUP_INTERVAL_SECONDS:-3600}"
DAY=86400
WEEK=604800
STARTED=/tmp/started
LAST_SUCCESS="${RESTIC_CACHE_DIR:?}/last-success"  # in a volume: a restart must not look like a success
SCRATCH="${PGDATA:?}/drill-${PG_MAJOR:?}"

say() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1"; }

prepare() {
  code=0
  restic cat config --no-lock >/dev/null 2>/tmp/restic-error || code=$?
  case "$code" in
    0) ;;
    10) restic init --quiet && say "backup_repository_created" ;;  # 10: it does not exist
    *) cat /tmp/restic-error >&2; return 1 ;;
  esac
}

once() {
  # Left behind by a killed process. Only locks that nobody has renewed for 30 minutes.
  restic unlock --quiet || return 1
  # Uncompressed, so that restic finds what has not changed; it compresses itself. If pg_dump
  # fails, restic keeps nothing.
  restic backup --retry-lock 5m --quiet --host "$TAG" --tag "$TAG" --stdin-filename "$FILE" \
    --stdin-from-command -- \
    pg_dump --format=custom --compress=0 --lock-wait-timeout=60s || return 1
  say "backup_done"
  # All of the last day: one made by hand must not replace another of the same hour.
  restic forget --retry-lock 5m --quiet --host "$TAG" --tag "$TAG" --group-by host --prune \
    --keep-within 1d --keep-daily 14 --keep-weekly 4 || return 1
}

# Without a lock: a server that died while cleaning up must not prevent restoring.
fetch() { restic dump --no-lock --host "$TAG" --tag "$TAG" "${1:-latest}" "/$FILE"; }

# In a subshell, so that the traps and the lock belong to the drill only.
drill() (
  exec 9>/tmp/drill.lock
  waited=0
  until flock -n 9; do  # busybox cannot limit the wait
    [ "$waited" -lt 600 ] || { say "another drill does not end" >&2; exit 1; }
    sleep 5
    waited=$(( waited + 5 ))
  done
  size="$(psql --no-psqlrc -Atc 'SELECT pg_database_size(current_database()) / 1024')" || exit 1
  free="$(df -Pk "$PGDATA" | awk 'NR == 2 {print $4}')"
  # The scratch copy shares the disk with the real database, which must never run out of space.
  if [ "$free" -lt $(( size * 3 + 1048576 )) ]; then
    say "not enough free disk space for a drill" >&2
    exit 1
  fi
  export PGHOST=/tmp PGUSER=postgres PGDATABASE=postgres
  unset PGPASSWORD
  # A server of its own, kept from one drill to the next, reachable through a socket in this
  # container only.
  [ -f "$SCRATCH/PG_VERSION" ] \
    || initdb --pgdata "$SCRATCH" --username postgres --auth trust --encoding UTF8 >/dev/null || exit 1
  # shellcheck disable=SC2329 # called by the trap
  drill_end() {
    dropdb --if-exists --force --maintenance-db=postgres drill >/dev/null 2>&1 || true
    pg_ctl stop --pgdata "$SCRATCH" --mode fast --silent >/dev/null 2>&1 || true
  }
  trap drill_end EXIT
  trap 'exit 1' INT TERM
  # Left behind by a drill that was killed.
  pg_ctl stop --pgdata "$SCRATCH" --mode immediate --silent >/dev/null 2>&1 || true
  # 9>&-: the server must not hold the lock.
  pg_ctl start --pgdata "$SCRATCH" --silent --wait --log /tmp/drill.log \
    --options "-c listen_addresses='' -c unix_socket_directories=/tmp" 9>&- || exit 1
  dropdb --if-exists --force drill 2>/dev/null || exit 1
  createdb drill || exit 1
  # Rights and owners need the server's roles; the smoke test covers those.
  fetch | pg_restore --dbname drill --exit-on-error --no-owner --no-acl || exit 1
  found="$(psql --no-psqlrc -At -F ' ' -d drill --set ON_ERROR_STOP=1 --command \
    "SELECT 'schema=' || version_num, 'users=' || (SELECT count(*) FROM users),
            'events=' || (SELECT count(*) FROM webhook_events) FROM alembic_version")" || exit 1
  [ -n "$found" ] || { say "no schema version in the backup" >&2; exit 1; }
  say "backup_drill_done $found"
)

# This is process 1: when it ends, all others are killed. `wait` knows only its own children, not
# what these started nor a backup started by hand.
stop() {
  trap "" TERM INT
  set +e  # whatever fails here must not keep it from waiting: restic would leave its lock behind
  kill -TERM -1 || say "stop_signal_failed" >&2
  while pidof restic postgres >/dev/null; do
    sleep 0.2 || say "stop_wait_failed" >&2
  done
  exit 0
}

run() {
  # Work runs in the background, because a shell handles signals only between commands. Restic then
  # has time to remove its locks.
  trap stop TERM INT
  date +%s > "$STARTED"
  # Not with the first backup: a drill needs much computing time while everything else starts.
  next_drill=$(( $(date +%s) + 600 ))
  drilled=yes
  while :; do
    begun="$(date +%s)"
    backed_up=yes
    { prepare && once; } &
    wait $! || { backed_up=no; say "backup_failed" >&2; }
    if [ "$backed_up" = "yes" ] && [ "$begun" -ge "$next_drill" ]; then
      drilled=yes
      { drill && restic check --retry-lock 5m --quiet --read-data-subset=5%; } &
      wait $! || { drilled=no; say "backup_drill_failed" >&2; }
      [ "$drilled" = "yes" ] && next_drill=$(( begun + WEEK )) || next_drill=$(( begun + DAY ))
    fi
    [ "$backed_up$drilled" = "yesyes" ] && date +%s > "$LAST_SUCCESS"
    rest=$(( begun + INTERVAL - $(date +%s) ))
    sleep $(( rest > 60 ? rest : 60 )) &
    wait $! || true
  done
}

# Unhealthy after two missed backups. After a start there is time for one.
healthy() {
  now="$(date +%s)"
  [ $(( now - $(cat "$LAST_SUCCESS" 2>/dev/null || echo 0) )) -lt $(( INTERVAL * 2 + 1800 )) ] \
    || [ $(( now - $(cat "$STARTED") )) -lt "$INTERVAL" ]
}

case "${1:-}" in
  prepare) prepare ;;
  once) prepare && once ;;
  drill) drill ;;
  fetch) fetch "${2:-latest}" ;;
  run) run ;;
  healthy) healthy ;;
  *) echo "Usage: prepare | once | drill | fetch [ID] | run" >&2; exit 2 ;;
esac
