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
      migrate | postgres | api | nginx) ;;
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
  dc up --detach --wait --wait-timeout 120 --no-deps api nginx
}
