# Replaces the running version (ADR-046). Sourced by deploy.sh and production-smoke.sh, which
# define dc(), the docker compose command to use.
# "docker compose up" alone would remove the old containers first and migrate afterwards: a failed
# migration would leave nothing running.
# shellcheck shell=bash

# roll_out migrate|keep-database
roll_out() {
  local listed service background=()
  listed="$(dc config --services)" || return 1
  for service in $listed; do
    case "$service" in
      migrate | postgres | api | nginx | frontend) ;;
      *) background+=("$service") ;;
    esac
  done
  [ "${#background[@]}" -gt 0 ] || return 1

  dc up --detach --wait --wait-timeout 120 postgres || return 1
  if [ "$1" = "migrate" ]; then
    dc run --rm --no-deps -T migrate || return 1
  fi
  # A worker may need two minutes to finish its requests, so the API is replaced separately.
  dc up --detach --wait --wait-timeout 300 --no-deps "${background[@]}" || return 1
  dc up --detach --wait --wait-timeout 120 --no-deps api nginx || return 1
  # Last: a dashboard that does not start must not keep webhooks from being received (ADR-041).
  dc up --detach --wait --wait-timeout 120 --no-deps frontend
}

# Only into an empty database: never over existing data. In one transaction: all or nothing.
restore_backup() { # [ID of the backup]
  local tables
  dc up --detach --wait --wait-timeout 120 postgres || return 1
  # shellcheck disable=SC2016 # expanded in the container
  tables="$(dc exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc \
    "SELECT count(*) FROM pg_tables WHERE schemaname = '"'public'"'"')" || return 1
  if [ "$tables" != "0" ]; then
    echo "The database is not empty: nothing was changed" >&2
    return 1
  fi
  # shellcheck disable=SC2016
  dc run --rm --no-deps -T backup fetch "${1:-latest}" | dc exec -T postgres sh -c \
    'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --exit-on-error --single-transaction'
}
