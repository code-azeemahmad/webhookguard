"""Finds rights that a database role loses with the new migrations (ADR-048).

During a deployment, and after going back, the previous version runs with the new rights. The
integration tests connect as the owner and do not notice a missing one.

Usage: python scripts/check-role-rights.py <backend of the old version> <backend of the new one>
Run by scripts/check-old-app.sh. Needs TEST_DATABASE_URL: it creates a database and roles of its
own on that server and removes them again.
"""

import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

# Rights that the previous version has but no longer uses: "worker UPDATE outbox.claim_token".
# First release the version that does not use it, then add it here and take the right away.
GIVEN_UP: frozenset[str] = frozenset()

PROCESSES = ("app", "dispatcher", "worker", "sweeper", "monitor")
PREFIX = "wg_rights_check"
RIGHTS = """
    SELECT c.relname, a.attname, p.name
    FROM pg_class c
    JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
    CROSS JOIN unnest(ARRAY['SELECT', 'INSERT', 'UPDATE']) AS p(name)
    WHERE c.relkind IN ('r', 'p') AND c.relnamespace = 'public'::regnamespace
      AND has_column_privilege(%(role)s, c.oid, a.attnum, p.name)
    UNION ALL
    SELECT c.relname, '*', 'DELETE'
    FROM pg_class c
    WHERE c.relkind IN ('r', 'p') AND c.relnamespace = 'public'::regnamespace
      AND has_table_privilege(%(role)s, c.oid, 'DELETE')
"""
COLUMNS = """
    SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'public'
    UNION ALL
    SELECT table_name, '*' FROM information_schema.tables WHERE table_schema = 'public'
"""

Right = tuple[str, str, str, str]  # process, table, column, privilege


def role_of(process: str) -> str:
    return f"{PREFIX}_{process}"


@contextmanager
def scratch_database(server: str) -> Iterator[str]:
    """A database with the roles of infrastructure/postgres/init, but without passwords."""
    database = sql.Identifier(PREFIX)
    with psycopg.connect(server, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE DATABASE {}").format(database))
        created = []
        try:
            for process in PROCESSES:
                role = sql.Identifier(role_of(process))
                connection.execute(sql.SQL("CREATE ROLE {}").format(role))
                created.append(role)
            url = make_conninfo(server, dbname=PREFIX)
            with psycopg.connect(url, autocommit=True) as scratch:
                scratch.execute(
                    sql.SQL(
                        "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
                        "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {}"
                    ).format(sql.Identifier(role_of("app")))
                )
            yield url
        finally:
            connection.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(database))
            for role in created:
                connection.execute(sql.SQL("DROP ROLE {}").format(role))


def migrate(backend: str, url: str) -> None:
    parts = conninfo_to_dict(url)
    environment = {name: value for name, value in os.environ.items() if name != "VIRTUAL_ENV"}
    environment |= {
        "MIGRATION_DATABASE_URL": (
            f"postgresql://{parts['user']}:{parts.get('password', '')}"
            f"@{parts['host']}:{parts.get('port', 5432)}/{parts['dbname']}"
        ),
        **{f"MIGRATION_{process.upper()}_ROLE": role_of(process) for process in PROCESSES},
    }
    command = ["uv", "run", "--quiet", "alembic", "upgrade", "head"]
    subprocess.run(command, cwd=backend, env=environment, check=True)  # noqa: S603 - constant


def rights(url: str) -> set[Right]:
    with psycopg.connect(url) as connection:
        return {
            (process, table, column, privilege)
            for process in PROCESSES
            for table, column, privilege in connection.execute(RIGHTS, {"role": role_of(process)})
        }


def main(old_backend: str, new_backend: str) -> int:
    with scratch_database(os.environ["TEST_DATABASE_URL"]) as url:
        migrate(old_backend, url)
        before = rights(url)
        migrate(new_backend, url)
        after = rights(url)
        with psycopg.connect(url) as connection:
            existing = set(connection.execute(COLUMNS).fetchall())
    if not {process for process, *_ in before} >= {"app", "worker"}:
        print("The old version's roles have no rights: nothing was compared", file=sys.stderr)
        return 1
    # What no longer exists is for the integration tests of the old version to find.
    lost = sorted(
        f"{process} {privilege} {table}.{column}"
        for process, table, column, privilege in before - after
        if (table, column) in existing
    )
    unexpected = [right for right in lost if right not in GIVEN_UP]
    for right in unexpected:
        print(f"The previous version loses a right: {right}", file=sys.stderr)
    print(f"Rights of the database roles: {len(before)} before, {len(unexpected)} lost")
    return 1 if unexpected else 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1], sys.argv[2]))
