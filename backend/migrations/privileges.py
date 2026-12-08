"""Post-migration privilege adjustments for the application role (ADR-012/013).

The init script's default privileges give the app role DML on every table the owner
creates, including ``alembic_version``. The app must never rewrite migration state.
"""

import re

from sqlalchemy import Connection, text

# PostgreSQL unquoted-identifier shape; rejects anything that could break out of quoting.
ROLE_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")


def restrict_app_role(connection: Connection, role: str) -> None:
    if not ROLE_NAME_PATTERN.fullmatch(role):
        raise ValueError("MIGRATION_APP_ROLE is not a valid role name")
    quoted = connection.dialect.identifier_preparer.quote_identifier(role)
    connection.execute(
        text(f"REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON alembic_version FROM {quoted}")
    )
