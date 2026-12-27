#!/bin/sh
# Runs ONCE, on first initialization of an empty data volume (postgres image entrypoint).
# Changing WG_*_PASSWORD later does not update existing roles: use ALTER ROLE or recreate
# the volume (docs/deployment.md).
#
# Creates a schema-owner role (migrations), a DML-only application role, and
# dispatcher, worker, sweeper and monitor roles with no default privileges (migrations grant them
# the columns they use, ADR-024, ADR-025, ADR-027, ADR-042). Default privileges cover only objects created BY the owner role; objects created by other roles
# (e.g. superuser-installed extensions) need explicit grants.
set -eu

: "${POSTGRES_DB:?}" "${WG_OWNER_DB_USER:?}" "${WG_OWNER_DB_PASSWORD:?}" \
  "${WG_APP_DB_USER:?}" "${WG_APP_DB_PASSWORD:?}" \
  "${WG_DISPATCHER_DB_USER:?}" "${WG_DISPATCHER_DB_PASSWORD:?}" \
  "${WG_WORKER_DB_USER:?}" "${WG_WORKER_DB_PASSWORD:?}" \
  "${WG_SWEEPER_DB_USER:?}" "${WG_SWEEPER_DB_PASSWORD:?}" \
  "${WG_MONITOR_DB_USER:?}" "${WG_MONITOR_DB_PASSWORD:?}"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v db="$POSTGRES_DB" \
  -v owner="$WG_OWNER_DB_USER" -v owner_pw="$WG_OWNER_DB_PASSWORD" \
  -v app="$WG_APP_DB_USER" -v app_pw="$WG_APP_DB_PASSWORD" \
  -v dispatcher="$WG_DISPATCHER_DB_USER" -v dispatcher_pw="$WG_DISPATCHER_DB_PASSWORD" \
  -v worker="$WG_WORKER_DB_USER" -v worker_pw="$WG_WORKER_DB_PASSWORD" \
  -v sweeper="$WG_SWEEPER_DB_USER" -v sweeper_pw="$WG_SWEEPER_DB_PASSWORD" \
  -v monitor="$WG_MONITOR_DB_USER" -v monitor_pw="$WG_MONITOR_DB_PASSWORD" <<'SQL'
CREATE ROLE :"owner" LOGIN PASSWORD :'owner_pw';
CREATE ROLE :"app" LOGIN PASSWORD :'app_pw';
CREATE ROLE :"dispatcher" LOGIN PASSWORD :'dispatcher_pw';
CREATE ROLE :"worker" LOGIN PASSWORD :'worker_pw';
CREATE ROLE :"sweeper" LOGIN PASSWORD :'sweeper_pw';
CREATE ROLE :"monitor" LOGIN PASSWORD :'monitor_pw';

-- Owner of the database, and therefore of the public schema (pg_database_owner, PG15+).
ALTER DATABASE :"db" OWNER TO :"owner";
REVOKE ALL ON DATABASE :"db" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"db" TO :"app", :"dispatcher", :"worker", :"sweeper", :"monitor";
REVOKE CONNECT ON DATABASE postgres, template1 FROM PUBLIC;

-- The application may read and write rows but never change schema or create temp objects.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO :"app", :"dispatcher", :"worker", :"sweeper", :"monitor";
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO :"app";
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO :"app";
-- PostgreSQL grants EXECUTE on new functions to PUBLIC by default; require explicit grants.
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
SQL
