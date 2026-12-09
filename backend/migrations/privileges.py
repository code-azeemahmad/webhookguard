"""Post-migration privilege adjustments (ADR-012/013, ADR-024).

The init script's default privileges give the app role DML on every table the owner
creates, including ``alembic_version``. The app must never rewrite migration state.

The dispatcher role gets no default privileges: only the outbox columns its claims read and
write (ADR-024), so the process cannot read event bodies or any other tenant data.
"""

import re

from sqlalchemy import Connection, text

# Tables the application may insert into and read, but never change (ADR-019).
APPEND_ONLY_TABLES = ("audit_logs",)
# PostgreSQL unquoted-identifier shape; rejects anything that could break out of quoting.
ROLE_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")


# Outbox columns the dispatcher reads (claim filter, ordering, RETURNING, greatest(...)) and
# writes (claim, mark, failure, release). Not user_id or last_publish_error (write-only).
DISPATCHER_OUTBOX_SELECT = (
    "id",
    "event_id",
    "created_at",
    "available_at",
    "published_at",
    "claim_token",
    "publish_attempts",
)
DISPATCHER_OUTBOX_UPDATE = (
    "available_at",
    "published_at",
    "claim_token",
    "publish_attempts",
    "last_publish_error",
)


def _quoted_role(connection: Connection, role: str, setting: str) -> str:
    if not ROLE_NAME_PATTERN.fullmatch(role):
        raise ValueError(f"{setting} is not a valid role name")
    return connection.dialect.identifier_preparer.quote_identifier(role)


def restrict_app_role(connection: Connection, role: str) -> None:
    quoted = _quoted_role(connection, role, "MIGRATION_APP_ROLE")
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


def grant_dispatcher_role(connection: Connection, role: str) -> None:
    """Column-level outbox access for the dispatcher. Idempotent; a no-op before 0008."""
    quoted = _quoted_role(connection, role, "MIGRATION_DISPATCHER_ROLE")
    has_claims = connection.execute(
        text(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = 'outbox' "
            "AND column_name = 'claim_token'"
        )
    ).scalar()
    if has_claims is None:
        return
    # Constant column lists; SELECT ... FOR UPDATE needs UPDATE on at least one column.
    select_cols = ", ".join(DISPATCHER_OUTBOX_SELECT)
    update_cols = ", ".join(DISPATCHER_OUTBOX_UPDATE)
    connection.execute(text(f"GRANT SELECT ({select_cols}) ON outbox TO {quoted}"))
    connection.execute(text(f"GRANT UPDATE ({update_cols}) ON outbox TO {quoted}"))
