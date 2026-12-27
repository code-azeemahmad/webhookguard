"""Alembic environment.

Needs only MIGRATION_DATABASE_URL (falls back to DATABASE_URL): migrations do not load the
app's deployed-secret validation, so the DDL role can differ from the app's DML role.
"""

import os

from alembic import context

import app.models  # noqa: F401 - registers all models on Base.metadata
from app.common.logging import configure_logging
from app.db.base import Base
from app.db.engine import create_migration_engine
from migrations.locking import acquire_migration_lock
from migrations.privileges import (
    grant_dispatcher_role,
    grant_monitor_role,
    grant_sweeper_role,
    grant_worker_role,
    restrict_app_role,
)

MIGRATION_URL_ENVS = ("MIGRATION_DATABASE_URL", "DATABASE_URL")
APP_ROLE_ENV = "MIGRATION_APP_ROLE"
DISPATCHER_ROLE_ENV = "MIGRATION_DISPATCHER_ROLE"
WORKER_ROLE_ENV = "MIGRATION_WORKER_ROLE"
SWEEPER_ROLE_ENV = "MIGRATION_SWEEPER_ROLE"
MONITOR_ROLE_ENV = "MIGRATION_MONITOR_ROLE"

config = context.config
target_metadata = Base.metadata

if config.attributes.get("configure_logger", True):
    # JSON logs with exception messages withheld: DDL/data errors can echo row values.
    configure_logging("INFO")


def _migration_url() -> str:
    for name in MIGRATION_URL_ENVS:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    raise RuntimeError("MIGRATION_DATABASE_URL or DATABASE_URL must be set")


def run_migrations_offline() -> None:
    # Offline mode only renders SQL; it never needs (or sees) credentials.
    context.configure(
        dialect_name="postgresql",
        target_metadata=target_metadata,
        literal_binds=True,
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_migration_engine(_migration_url())
    try:
        with engine.connect() as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                compare_type=True,
                compare_server_default=True,
            )
            with context.begin_transaction():
                acquire_migration_lock(connection)
                context.run_migrations()
                app_role = os.environ.get(APP_ROLE_ENV, "").strip()
                if app_role:
                    restrict_app_role(connection, app_role)
                dispatcher_role = os.environ.get(DISPATCHER_ROLE_ENV, "").strip()
                if dispatcher_role:
                    grant_dispatcher_role(connection, dispatcher_role)
                worker_role = os.environ.get(WORKER_ROLE_ENV, "").strip()
                if worker_role:
                    grant_worker_role(connection, worker_role)
                sweeper_role = os.environ.get(SWEEPER_ROLE_ENV, "").strip()
                if sweeper_role:
                    grant_sweeper_role(connection, sweeper_role)
                monitor_role = os.environ.get(MONITOR_ROLE_ENV, "").strip()
                if monitor_role:
                    grant_monitor_role(connection, monitor_role)
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
