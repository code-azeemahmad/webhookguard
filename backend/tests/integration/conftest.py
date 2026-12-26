"""Integration fixtures backed by a real PostgreSQL instance.

Uses TEST_DATABASE_URL when set (CI service containers); otherwise starts a throwaway
postgres:16-alpine container via testcontainers. Requires Docker in that case.
"""

import os
import uuid
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.common.config import AppEnv, Settings
from app.db.engine import SYNC_DRIVER, create_migration_engine, to_driver_url
from tests.celery_harness import ran  # noqa: F401  (re-exported fixture)

BACKEND_ROOT = Path(__file__).resolve().parents[2]
POSTGRES_IMAGE = "postgres:16-alpine"
REDIS_IMAGE = "redis:7-alpine"
TEST_REDIS_ENV = "TEST_REDIS_URL"
TEST_DATABASE_ENV = "TEST_DATABASE_URL"


def _assert_is_test_database(url: str) -> None:
    """Refuse to run destructive fixtures against anything not obviously a test database."""
    name = make_url(url).database or ""
    if name != "test" and not name.endswith("_test"):
        raise RuntimeError(f"{TEST_DATABASE_ENV} database name must be 'test' or end with '_test'")


@pytest.fixture(scope="session")
def postgres_url() -> Iterator[str]:
    # Read before the autouse env-isolation fixture runs; that fixture only clears app vars.
    configured = os.environ.get(TEST_DATABASE_ENV)
    if configured:
        _assert_is_test_database(configured)
        yield configured
        return

    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer(POSTGRES_IMAGE, dbname="test", driver=None) as container:
        yield container.get_connection_url()


LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _assert_is_test_redis(url: str) -> None:
    """Tests may flush keys; only allow a local Redis (CI service containers are local)."""
    if urlsplit(url).hostname not in LOOPBACK_HOSTS:
        raise RuntimeError(f"{TEST_REDIS_ENV} must point at a loopback host")


@pytest.fixture(scope="session")
def redis_url() -> Iterator[str]:
    configured = os.environ.get(TEST_REDIS_ENV)
    if configured:
        _assert_is_test_redis(configured)
        yield configured
        return

    from testcontainers.community.redis import RedisContainer

    with RedisContainer(REDIS_IMAGE) as container:
        host = container.get_container_host_ip()
        port = container.get_exposed_port(container.port)
        yield f"redis://{host}:{port}/0"


@pytest.fixture(scope="session")
def redis_acl_urls(redis_url: str) -> dict[str, str]:
    """``{user: url}`` for the deployed Redis ACL users (infrastructure/redis/acl.rules)."""
    from redis import Redis

    from tests.redis_acl import apply_acl_rules

    parts = urlsplit(redis_url)
    assert parts.hostname is not None and parts.port is not None
    admin = Redis.from_url(redis_url)
    try:
        return apply_acl_rules(admin, parts.hostname, parts.port)
    finally:
        admin.close()


@pytest.fixture
def db_settings(postgres_url: str) -> Settings:
    return Settings(app_env=AppEnv.TEST, database_url=postgres_url)


@pytest.fixture
def service_settings(postgres_url: str, redis_url: str) -> Settings:
    return Settings(app_env=AppEnv.TEST, database_url=postgres_url, redis_url=redis_url)


@pytest.fixture
def scratch_database_url(postgres_url: str) -> Iterator[str]:
    """A brand-new, empty database on the same server, dropped afterwards.

    For tests that create/drop schema (migrations), so they never disturb the shared test DB.
    """
    name = f"wg_scratch_{uuid.uuid4().hex[:12]}_test"
    admin = create_engine(to_driver_url(postgres_url, SYNC_DRIVER), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{name}"'))
        yield make_url(postgres_url).set(database=name).render_as_string(hide_password=False)
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    finally:
        admin.dispose()


@pytest.fixture(scope="session")
def migrated_database(postgres_url: str) -> str:
    """Upgrade the shared test database to head once per session."""
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.attributes["configure_logger"] = False
    previous = os.environ.get("MIGRATION_DATABASE_URL")
    os.environ["MIGRATION_DATABASE_URL"] = postgres_url
    try:
        command.upgrade(config, "head")
    finally:
        if previous is None:
            os.environ.pop("MIGRATION_DATABASE_URL", None)
        else:
            os.environ["MIGRATION_DATABASE_URL"] = previous
    return postgres_url


# Tables holding per-test data, truncated after each test that uses the schema.
DATA_TABLES = (
    "delivery_attempts",
    "outbox",
    "webhook_events",
    "audit_logs",
    "endpoint_signing_secrets",
    "endpoint_verification_secrets",
    "webhook_endpoints",
    "api_keys",
    "user_sessions",
    "users",
)


@pytest.fixture
def clean_database(migrated_database: str) -> Iterator[str]:
    yield migrated_database
    engine = create_migration_engine(migrated_database)
    try:
        with engine.begin() as conn:
            conn.execute(text(f"TRUNCATE {', '.join(DATA_TABLES)} RESTART IDENTITY CASCADE"))
    finally:
        engine.dispose()
