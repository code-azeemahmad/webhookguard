"""Serialize concurrent ``alembic upgrade`` runs (rolling deploys, multiple replicas)."""

import os

from sqlalchemy import Connection, text

# Arbitrary constant shared by every migration runner; "WGMIGR" in ASCII.
MIGRATION_LOCK_KEY = 0x57474D49_4752
DEFAULT_MIGRATION_LOCK_TIMEOUT = "5s"
LOCK_TIMEOUT_ENV = "MIGRATION_LOCK_TIMEOUT"


def acquire_migration_lock(connection: Connection) -> None:
    """Take a transaction-scoped advisory lock with a bounded wait.

    ``lock_timeout`` also bounds DDL waiting on ACCESS EXCLUSIVE locks behind long
    transactions, so a migration fails fast instead of stalling all traffic.
    """
    timeout = os.environ.get(LOCK_TIMEOUT_ENV, DEFAULT_MIGRATION_LOCK_TIMEOUT)
    connection.execute(text("SELECT set_config('lock_timeout', :t, true)"), {"t": timeout})
    connection.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": MIGRATION_LOCK_KEY})
