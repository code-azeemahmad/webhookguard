"""Integration fixtures backed by a real PostgreSQL instance.

Uses TEST_DATABASE_URL when set (CI service containers); otherwise starts a throwaway
postgres:16-alpine container via testcontainers. Requires Docker in that case.
"""

import os
import uuid
from collections.abc import Iterator
from urllib.parse import urlsplit

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.common.config import AppEnv, Settings
from app.db.engine import SYNC_DRIVER, to_driver_url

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
