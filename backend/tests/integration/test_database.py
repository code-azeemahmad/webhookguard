import json
import logging
import sys
from collections.abc import AsyncIterator
from typing import Annotated, Any

import httpx
import pytest
from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.config import Settings
from app.common.logging import JsonFormatter
from app.db.engine import create_async_db_engine, create_sync_db_engine
from app.db.session import get_db_session
from app.main import create_app

pytestmark = pytest.mark.integration


@pytest.fixture
def db_app(service_settings: Settings) -> FastAPI:
    app = create_app(service_settings)

    async def tenant_lookup(
        session: Annotated[AsyncSession, Depends(get_db_session)],
    ) -> int:
        # Simulates a T010 current-user dependency querying the same request session.
        return int((await session.execute(text("SELECT 7"))).scalar_one())

    @app.post("/_test/unit-of-work")
    async def unit_of_work(
        session: Annotated[AsyncSession, Depends(get_db_session)],
        tenant: Annotated[int, Depends(tenant_lookup)],
    ) -> dict[str, Any]:
        # Convention (database.md): services commit explicitly before returning.
        await session.execute(text("CREATE TEMP TABLE IF NOT EXISTS uow (v int)"))
        await session.execute(text("INSERT INTO uow VALUES (:v)"), {"v": tenant})
        await session.commit()
        value = (await session.execute(text("SELECT sum(v) FROM uow"))).scalar_one()
        return {"value": value}

    @app.get("/_test/db")
    async def query(session: Annotated[AsyncSession, Depends(get_db_session)]) -> dict[str, Any]:
        value = (await session.execute(text("SELECT 41 + 1"))).scalar_one()
        return {"value": value}

    return app


@pytest.fixture
async def db_client(db_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=db_app)
    async with db_app.router.lifespan_context(db_app):
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            yield c


async def test_readiness_ok_with_reachable_dependencies(db_client: httpx.AsyncClient) -> None:
    response = await db_client.get("/health/ready")

    assert response.status_code == 200
    assert response.json() == {
        "success": True,
        "data": {"status": "ready", "checks": {"database": "ok", "redis": "ok"}},
    }


async def test_request_scoped_session_executes_queries(db_client: httpx.AsyncClient) -> None:
    response = await db_client.get("/_test/db")

    assert response.json() == {"value": 42}


def _assert_parameters_hidden(message: str) -> None:
    # hide_parameters stops SQLAlchemy rendering the parameter dict. PostgreSQL itself may
    # still echo a rejected value in its error text, which is why logs withhold exception
    # messages in deployed environments (see test_logged_database_error_withholds_values).
    assert "SQL parameters hidden" in message
    assert "'v': 'secret-param-value'" not in message


async def test_async_engine_errors_do_not_include_bound_parameters(db_settings: Settings) -> None:
    engine = create_async_db_engine(db_settings)
    try:
        async with engine.connect() as conn:
            with pytest.raises(DBAPIError) as exc_info:
                await conn.execute(text("SELECT CAST(:v AS integer)"), {"v": "secret-param-value"})
    finally:
        await engine.dispose()

    _assert_parameters_hidden(str(exc_info.value))


def test_sync_engine_connects_and_hides_parameters(db_settings: Settings) -> None:
    engine = create_sync_db_engine(db_settings)
    try:
        with engine.connect() as conn:
            assert conn.execute(text("SELECT 1")).scalar_one() == 1
            with pytest.raises(DBAPIError) as exc_info:
                conn.execute(text("SELECT CAST(:v AS integer)"), {"v": "secret-param-value"})
    finally:
        engine.dispose()

    _assert_parameters_hidden(str(exc_info.value))


# Built at runtime so traceback source lines (code, not data) don't contain the value.
SECRET_VALUE = "-".join(["secret", "param", "value"])


def test_logged_database_error_withholds_values(db_settings: Settings) -> None:
    engine = create_sync_db_engine(db_settings)
    try:
        with engine.connect() as conn:
            try:
                conn.execute(text("SELECT CAST(:v AS integer)"), {"v": SECRET_VALUE})
            except DBAPIError:
                record = logging.LogRecord(
                    "wg", logging.ERROR, __file__, 1, "db_failed", None, sys.exc_info()
                )
    finally:
        engine.dispose()

    line = JsonFormatter(include_exception_messages=False).format(record)

    payload = json.loads(line)
    assert SECRET_VALUE not in line
    assert payload["exc_type"] == "DataError"
    assert payload["sqlstate"] == "22P02"  # invalid_text_representation


async def test_dependency_query_then_service_commit_works(db_client: httpx.AsyncClient) -> None:
    response = await db_client.post("/_test/unit-of-work")

    assert response.status_code == 200
    assert response.json() == {"value": 7}


# PostgreSQL displays settings in its own units ("30s"); compare in milliseconds instead.
SETTING_MS = "SELECT (EXTRACT(EPOCH FROM current_setting(:name)::interval) * 1000)::bigint"


async def test_async_engine_applies_server_timeouts(db_settings: Settings) -> None:
    engine = create_async_db_engine(db_settings)
    try:
        async with engine.connect() as conn:
            statement = (
                await conn.execute(text(SETTING_MS), {"name": "statement_timeout"})
            ).scalar_one()
            idle = (
                await conn.execute(
                    text(SETTING_MS), {"name": "idle_in_transaction_session_timeout"}
                )
            ).scalar_one()
    finally:
        await engine.dispose()

    assert statement == db_settings.db_statement_timeout_ms
    assert idle == db_settings.db_idle_in_transaction_timeout_ms


def test_sync_engine_applies_server_timeouts(db_settings: Settings) -> None:
    engine = create_sync_db_engine(db_settings)
    try:
        with engine.connect() as conn:
            statement = conn.execute(text(SETTING_MS), {"name": "statement_timeout"}).scalar_one()
    finally:
        engine.dispose()

    assert statement == db_settings.db_statement_timeout_ms


async def test_logged_async_database_error_withholds_values(db_settings: Settings) -> None:
    engine = create_async_db_engine(db_settings)
    try:
        async with engine.connect() as conn:
            try:
                await conn.execute(text("SELECT CAST(:v AS integer)"), {"v": SECRET_VALUE})
            except DBAPIError:
                record = logging.LogRecord(
                    "wg", logging.ERROR, __file__, 1, "db_failed", None, sys.exc_info()
                )
    finally:
        await engine.dispose()

    line = JsonFormatter(include_exception_messages=False).format(record)

    assert SECRET_VALUE not in line
    # asyncpg rejects the value client-side; SQLAlchemy may wrap it as DBAPIError or DataError.
    assert json.loads(line)["exc_type"] in {"DBAPIError", "DataError"}
