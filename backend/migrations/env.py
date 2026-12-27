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
from migrations.roles import ROLE_GRANTS, configured_roles, deployed_env

MIGRATION_URL_ENVS = ("MIGRATION_DATABASE_URL", "DATABASE_URL")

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
    if deployed_env(os.environ):
        # The roles' rights depend on the live database, so the script would silently lack them.
        raise RuntimeError("--sql is not supported in staging and production")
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
    roles = configured_roles(os.environ)  # before anything is changed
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
                for setting, role in roles.items():
                    ROLE_GRANTS[setting](connection, role)
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
