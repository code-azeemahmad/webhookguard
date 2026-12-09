"""Engine and session factories: async (API), sync (worker), and migration engines (ADR-010)."""

from typing import Any

from sqlalchemy import Engine, NullPool, create_engine
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.common.config import DEFAULT_DB_CONNECT_TIMEOUT_SECONDS, Settings

ASYNC_DRIVER = "postgresql+asyncpg"
SYNC_DRIVER = "postgresql+psycopg"
POSTGRES_SCHEMES = frozenset({"postgres", "postgresql"})
SSL_MODES = frozenset({"disable", "allow", "prefer", "require", "verify-ca", "verify-full"})


def to_driver_url(raw_url: str, driver: str) -> URL:
    """Parse a PostgreSQL URL and force ``driver``. Errors never include the URL (credentials)."""
    try:
        url = make_url(raw_url)
    except ArgumentError:
        raise ValueError("DATABASE_URL is not a valid database URL") from None
    if url.get_backend_name() not in POSTGRES_SCHEMES:
        raise ValueError("DATABASE_URL must be a PostgreSQL URL")
    return url.set(drivername=driver)


def _database_url(settings: Settings, driver: str) -> URL:
    if settings.database_url is None:
        raise ValueError("DATABASE_URL is not configured")
    return to_driver_url(settings.database_url.get_secret_value(), driver)


def _split_ssl_mode(url: URL) -> tuple[URL, str | None]:
    """asyncpg rejects libpq's ``sslmode`` query arg; move it to the ``ssl`` connect arg."""
    mode = url.query.get("sslmode")
    if mode is None:
        return url, None
    if not isinstance(mode, str) or mode not in SSL_MODES:
        raise ValueError("DATABASE_URL has an unsupported sslmode")
    return url.difference_update_query(["sslmode"]), mode


def async_connect_args(settings: Settings, ssl_mode: str | None) -> dict[str, Any]:
    args: dict[str, Any] = {
        "timeout": settings.db_connect_timeout,
        "server_settings": {
            "statement_timeout": str(settings.db_statement_timeout_ms),
            "idle_in_transaction_session_timeout": str(settings.db_idle_in_transaction_timeout_ms),
        },
    }
    if ssl_mode is not None:
        args["ssl"] = ssl_mode
    return args


def _libpq_connect_timeout(seconds: float) -> int:
    return max(1, round(seconds))  # libpq accepts whole seconds only


def sync_connect_args(settings: Settings) -> dict[str, Any]:
    return {
        "connect_timeout": _libpq_connect_timeout(settings.db_connect_timeout),
        "options": (
            f"-c statement_timeout={settings.db_statement_timeout_ms} "
            f"-c idle_in_transaction_session_timeout={settings.db_idle_in_transaction_timeout_ms}"
        ),
    }


def _pool_args(settings: Settings) -> dict[str, Any]:
    return {
        "hide_parameters": True,  # bound values (payloads, secrets) never reach exception text
        "pool_pre_ping": True,
        "pool_size": settings.db_pool_size,
        "max_overflow": settings.db_max_overflow,
        "pool_timeout": settings.db_pool_timeout,
    }


def create_async_db_engine(settings: Settings) -> AsyncEngine:
    url, ssl_mode = _split_ssl_mode(_database_url(settings, ASYNC_DRIVER))
    return create_async_engine(
        url, connect_args=async_connect_args(settings, ssl_mode), **_pool_args(settings)
    )


def create_sync_db_engine(settings: Settings) -> Engine:
    return create_engine(
        _database_url(settings, SYNC_DRIVER),
        connect_args=sync_connect_args(settings),
        **_pool_args(settings),
    )


def create_migration_engine(raw_url: str) -> Engine:
    """Single-use engine for Alembic: no pool, no app statement_timeout (DDL may be slow)."""
    return create_engine(
        to_driver_url(raw_url, SYNC_DRIVER),
        poolclass=NullPool,
        hide_parameters=True,
        connect_args={
            "connect_timeout": _libpq_connect_timeout(DEFAULT_DB_CONNECT_TIMEOUT_SECONDS)
        },
    )


def create_async_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    # expire_on_commit=False: avoid implicit lazy reloads (which fail under asyncio) after commit.
    return async_sessionmaker(engine, expire_on_commit=False)
