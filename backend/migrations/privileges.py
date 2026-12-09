"""Post-migration privilege adjustments for the application role (ADR-012/013).

The init script's default privileges give the app role DML on every table the owner
creates, including ``alembic_version``. The app must never rewrite migration state.
"""

import re

from sqlalchemy import Connection, text

# Tables the application may insert into and read, but never change (ADR-019).
APPEND_ONLY_TABLES = ("audit_logs",)
# PostgreSQL unquoted-identifier shape; rejects anything that could break out of quoting.
ROLE_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")


def restrict_app_role(connection: Connection, role: str) -> None:
    if not ROLE_NAME_PATTERN.fullmatch(role):
        raise ValueError("MIGRATION_APP_ROLE is not a valid role name")
    quoted = connection.dialect.identifier_preparer.quote_identifier(role)
    connection.execute(
        text(f"REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON alembic_version FROM {quoted}")
    )
    for table in APPEND_ONLY_TABLES:
        # Absent when migrated to a revision before the table existed.
        if connection.execute(text("SELECT to_regclass(:t)"), {"t": table}).scalar() is None:
            continue
        # Constant table names; FK cascades still run (they use the owner's privileges).
        connection.execute(
            text(f"REVOKE UPDATE, DELETE, TRUNCATE ON {table} FROM {quoted}")  # noqa: S608
        )
