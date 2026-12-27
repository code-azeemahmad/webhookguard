"""Post-migration privilege adjustments (ADR-012/013, ADR-024, ADR-025).

The init script's default privileges give the app role DML on every table the owner
creates, including ``alembic_version``. The app must never rewrite migration state.

The dispatcher role gets no default privileges: only the outbox columns its claims read and
write (ADR-024), and the state it needs to count deliveries in progress (ADR-029), so the
process cannot read event bodies, destinations or accounts' details. The worker
role works the same way: it gets the event state and endpoint settings its claims use (ADR-025).
So does the sweeper role, which can only read state, add outbox records (ADR-027) and delete events
(ADR-050), and the
monitor role, which can only read state (ADR-042).
"""

import re
from collections.abc import Iterable

from sqlalchemy import Connection, text

# Tables the application may insert into and read, but never change (ADR-019).
APPEND_ONLY_TABLES = ("audit_logs",)
# Tables only the worker writes (ADR-028).
READ_ONLY_TABLES = ("delivery_attempts",)
# Deleting a user would delete their audit records too (ADR-051).
NEVER_DELETED_FROM_TABLES = ("users",)
# PostgreSQL unquoted-identifier shape; rejects anything that could break out of quoting.
ROLE_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")


# Outbox columns the dispatcher reads (claim filter, ordering, RETURNING, greatest(...)) and
# writes (claim, mark, failure, release). Not last_publish_error (write-only).
DISPATCHER_OUTBOX_SELECT = (
    "id",
    "user_id",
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
# Read-only: what is in progress per tenant, and what is held (ADR-029).
DISPATCHER_STATE_SELECT = {
    "webhook_events": (
        "id",
        "user_id",
        "endpoint_id",
        "status",
        "next_attempt_at",
        "lease_expires_at",
    ),
    "webhook_endpoints": ("id", "user_id", "paused_at"),
    "users": ("id", "is_active"),
}
# What DeliveryClaimer reads and writes, including what it sends (ADR-028). No token hashes,
# names or dedupe keys. Attempts can be added and completed, never deleted.
WORKER_EVENT_UPDATE = (
    "status",
    "attempt_count",
    "next_attempt_at",
    "claim_token",
    "lease_expires_at",
    "delivered_at",
    "last_error",
)
WORKER_EVENT_SELECT = (
    "id",
    "user_id",
    "endpoint_id",
    "current_generation",
    "status",
    "attempt_count",
    "next_attempt_at",
    "claim_token",
    "lease_expires_at",
    "query_string",
    "headers",
    "body",
)
WORKER_ENDPOINT_SELECT = (
    "id",
    "user_id",
    "max_attempts",
    "paused_at",
    "deleted_at",
    "destination_url",
    "timeout_seconds",
)
WORKER_ATTEMPT_INSERT = (
    "id",
    "user_id",
    "event_id",
    "generation",
    "attempt_number",
    "status",
    "started_at",
)
WORKER_ATTEMPT_UPDATE = (
    "status",
    "started_at",
    "completed_at",
    "http_status_code",
    "duration_ms",
    "response_headers",
    "response_body_excerpt",
    "error_type",
)
# To find an attempt and see that it has no outcome yet; not the stored responses.
WORKER_ATTEMPT_SELECT = ("event_id", "generation", "attempt_number", "status")
WORKER_USER_SELECT = ("id", "is_active")  # deactivated accounts' events are held (ADR-026)
# Encrypted; useless without ENCRYPTION_KEYS (ADR-034).
WORKER_SIGNING_SECRET_SELECT = (
    "id",
    "user_id",
    "endpoint_id",
    "key_id",
    "ciphertext",
    "expires_at",
)
# What StalledEventRequeuer reads, and the outbox record it adds; what ExpiredEventPurger reads. It
# can change no row, but it can delete events.
SWEEPER_SELECT = {
    "webhook_events": (
        "id",
        "user_id",
        "endpoint_id",
        "status",
        "next_attempt_at",
        "lease_expires_at",
        "received_at",
    ),
    "webhook_endpoints": ("id", "user_id", "paused_at", "deleted_at"),
    "users": ("id", "is_active"),
    "outbox": ("event_id", "published_at"),
}
# Not the times: the database sets them, so a record cannot jump the queue or lie in the future.
SWEEPER_OUTBOX_INSERT = ("id", "user_id", "event_id")
# These delete only what is past its period; the role has no rights on the tables (ADR-051).
SWEEPER_FUNCTIONS = (
    "public.delete_old_audit_logs(integer)",
    "public.delete_ended_sessions(integer)",
    "public.delete_revoked_keys(integer)",
)
# What DeliveryStateReader counts. IDs only to join and to count customers.
MONITOR_SELECT = {
    "webhook_events": (
        "id",
        "user_id",
        "endpoint_id",
        "status",
        "received_at",
        "next_attempt_at",
        "lease_expires_at",
    ),
    "webhook_endpoints": ("id", "user_id", "paused_at", "deleted_at"),
    "users": ("id", "is_active"),
    "outbox": ("id", "event_id", "created_at", "available_at", "published_at"),
    "delivery_attempts": ("status", "completed_at", "duration_ms"),
}


def _quoted_role(connection: Connection, role: str, setting: str) -> str:
    if not ROLE_NAME_PATTERN.fullmatch(role):
        raise ValueError(f"{setting} is not a valid role name")
    return connection.dialect.identifier_preparer.quote_identifier(role)


def restrict_app_role(connection: Connection, role: str) -> None:
    quoted = _quoted_role(connection, role, "MIGRATION_APP_ROLE")
    connection.execute(
        text(f"REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON alembic_version FROM {quoted}")
    )
    revoked = {t: "UPDATE, DELETE, TRUNCATE" for t in APPEND_ONLY_TABLES}
    revoked |= {t: "INSERT, UPDATE, DELETE, TRUNCATE" for t in READ_ONLY_TABLES}
    revoked |= {t: "DELETE, TRUNCATE" for t in NEVER_DELETED_FROM_TABLES}
    for table, privileges in revoked.items():
        # Absent when migrated to a revision before the table existed.
        if connection.execute(text("SELECT to_regclass(:t)"), {"t": table}).scalar() is None:
            continue
        # Constant table names; FK cascades still run (they use the owner's privileges).
        connection.execute(
            text(f"REVOKE {privileges} ON {table} FROM {quoted}")  # noqa: S608
        )


def _has_column(connection: Connection, table: str, column: str) -> bool:
    found = connection.execute(
        text(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = :t AND column_name = :c"
        ),
        {"t": table, "c": column},
    ).scalar()
    return found is not None


def _grant(
    connection: Connection, role: str, privilege: str, table: str, columns: tuple[str, ...]
) -> None:
    # Constant table and column names; ``role`` is already validated and quoted.
    connection.execute(text(f"GRANT {privilege} ({', '.join(columns)}) ON {table} TO {role}"))


def _revoke_all(connection: Connection, role: str, tables: Iterable[str]) -> None:
    """A table-level REVOKE also removes column grants, so access cannot accumulate."""
    for table in tables:
        if _has_column(connection, table, "id"):
            connection.execute(text(f"REVOKE ALL ON {table} FROM {role}"))


def grant_dispatcher_role(connection: Connection, role: str) -> None:
    """Column-level access for the dispatcher. Replaces earlier grants; none before 0008, and
    no event state before 0009."""
    quoted = _quoted_role(connection, role, "MIGRATION_DISPATCHER_ROLE")
    _revoke_all(connection, quoted, ("outbox", *DISPATCHER_STATE_SELECT))
    if not _has_column(connection, "outbox", "claim_token"):
        return
    _grant(connection, quoted, "SELECT", "outbox", DISPATCHER_OUTBOX_SELECT)
    _grant(connection, quoted, "UPDATE", "outbox", DISPATCHER_OUTBOX_UPDATE)
    if not _has_column(connection, "webhook_events", "lease_expires_at"):
        return
    for table, columns in DISPATCHER_STATE_SELECT.items():
        _grant(connection, quoted, "SELECT", table, columns)


def grant_worker_role(connection: Connection, role: str) -> None:
    """Column-level access for delivery claims, and nothing else on those tables.

    Replaces earlier grants; before 0011 the role is left with none.
    """
    quoted = _quoted_role(connection, role, "MIGRATION_WORKER_ROLE")
    _revoke_all(
        connection,
        quoted,
        (
            "webhook_events",
            "webhook_endpoints",
            "users",
            "delivery_attempts",
            "endpoint_signing_secrets",
        ),
    )
    if not _has_column(connection, "delivery_attempts", "id"):
        return
    _grant(connection, quoted, "SELECT", "webhook_events", WORKER_EVENT_SELECT)
    _grant(connection, quoted, "UPDATE", "webhook_events", WORKER_EVENT_UPDATE)
    _grant(connection, quoted, "SELECT", "webhook_endpoints", WORKER_ENDPOINT_SELECT)
    _grant(connection, quoted, "SELECT", "users", WORKER_USER_SELECT)
    _grant(connection, quoted, "SELECT", "delivery_attempts", WORKER_ATTEMPT_SELECT)
    _grant(connection, quoted, "INSERT", "delivery_attempts", WORKER_ATTEMPT_INSERT)
    _grant(connection, quoted, "UPDATE", "delivery_attempts", WORKER_ATTEMPT_UPDATE)
    if _has_column(connection, "endpoint_signing_secrets", "id"):  # since 0014
        columns = WORKER_SIGNING_SECRET_SELECT
        _grant(connection, quoted, "SELECT", "endpoint_signing_secrets", columns)


def grant_sweeper_role(connection: Connection, role: str) -> None:
    """Column-level access for the sweeper. Replaces earlier grants; none before 0009."""
    quoted = _quoted_role(connection, role, "MIGRATION_SWEEPER_ROLE")
    _revoke_all(connection, quoted, SWEEPER_SELECT)
    if not _has_column(connection, "webhook_events", "claim_token"):
        return
    for table, columns in SWEEPER_SELECT.items():
        _grant(connection, quoted, "SELECT", table, columns)
    _grant(connection, quoted, "INSERT", "outbox", SWEEPER_OUTBOX_INSERT)
    # Attempts and outbox records go with the event, with the owner's rights (ADR-050).
    connection.execute(text(f"GRANT DELETE ON webhook_events TO {quoted}"))
    for function in SWEEPER_FUNCTIONS:
        found = connection.execute(text("SELECT to_regprocedure(:f)"), {"f": function}).scalar()
        if found is not None:  # since 0018 or 0019
            connection.execute(text(f"GRANT EXECUTE ON FUNCTION {function} TO {quoted}"))


def grant_monitor_role(connection: Connection, role: str) -> None:
    """Column-level read access for the monitor. Replaces earlier grants; none before 0011."""
    quoted = _quoted_role(connection, role, "MIGRATION_MONITOR_ROLE")
    _revoke_all(connection, quoted, MONITOR_SELECT)
    if not _has_column(connection, "delivery_attempts", "id"):
        return
    for table, columns in MONITOR_SELECT.items():
        _grant(connection, quoted, "SELECT", table, columns)
