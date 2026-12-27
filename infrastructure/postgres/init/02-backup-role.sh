#!/bin/sh
# Runs ONCE, like 01-roles.sh. The role that backups use (ADR-049): reads everything, changes
# nothing. Only on a server; docker-compose.production.yml sets the password.
set -eu
[ -n "${WG_BACKUP_DB_PASSWORD:-}" ] || exit 0

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v db="$POSTGRES_DB" -v backup_pw="$WG_BACKUP_DB_PASSWORD" <<'SQL'
CREATE ROLE webhookguard_backup LOGIN PASSWORD :'backup_pw' IN ROLE pg_read_all_data;
GRANT CONNECT ON DATABASE :"db" TO webhookguard_backup;
SQL
