"""The figures of the overview and analytics pages (T051, T056, ADR-052, ADR-053)."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.config import AppEnv, Settings
from app.db.engine import create_sync_db_engine
from app.db.tenancy import TenantContext
from app.main import create_app
from app.modules.analytics.repository import DeliveryFiguresRepository

pytestmark = pytest.mark.integration

ORIGIN = "http://localhost:8080"
OVERVIEW = "/api/v1/analytics/overview"
REPORT = "/api/v1/analytics/report"
# The columns that belong to each status (CHECK constraints of webhook_events).
STATE = {
    "pending": "NULL, NULL, NULL",
    "processing": "NULL, gen_random_uuid(), now() + interval '1 minute'",
    "retry_scheduled": "now() + interval '1 minute', NULL, NULL",
    "delivered": "NULL, NULL, NULL",
    "dead": "NULL, NULL, NULL",
    "cancelled": "NULL, NULL, NULL",
}


@pytest.fixture
async def app(clean_database: str, redis_url: str) -> AsyncIterator[FastAPI]:
    app = create_app(
        Settings(
            app_env=AppEnv.TEST,
            database_url=clean_database,
            redis_url=redis_url,
            public_base_url=ORIGIN,
        )
    )
    async with app.router.lifespan_context(app):
        yield app


@pytest.fixture
def engine(clean_database: str) -> Iterator[Engine]:
    sync_engine = create_sync_db_engine(
        Settings(app_env=AppEnv.TEST, database_url=clean_database, db_pool_size=2)
    )
    yield sync_engine
    sync_engine.dispose()


@asynccontextmanager
async def _signed_in(app: FastAPI, email: str) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    """A session of a new account, and the ID of its endpoint."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url=ORIGIN, headers={"Origin": ORIGIN}
    ) as client:
        credentials = {"email": email, "password": "correct horse battery staple"}
        for action in ("register", "login"):
            assert (await client.post(f"/api/v1/auth/{action}", json=credentials)).is_success
        body = {"name": "E", "destination_url": "https://receiver.example.com/h"}
        created = await client.post("/api/v1/endpoints", json=body)
        yield client, created.json()["data"]["id"]


def _event(
    engine: Engine,
    endpoint_id: str,
    status: str,
    *,
    hours_ago: float = 1,
    took: float = 0,
    generation: int = 1,
    attempts: int = 1,
) -> None:
    delivered = "now() - :age + :took" if status == "delivered" else "NULL"
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO webhook_events (id, user_id, endpoint_id, method, query_string,"  # noqa: S608
                " headers, body, dedupe_outcome, status, current_generation, attempt_count,"
                " received_at, created_at, delivered_at, next_attempt_at, claim_token,"
                " lease_expires_at) SELECT gen_random_uuid(), user_id, id, 'POST', '', '[]', '',"
                " 'disabled', :status, :generation, :attempts, now() - :age, now(),"
                f" {delivered}, {STATE[status]} FROM webhook_endpoints WHERE id = :endpoint"
            ),
            {
                "status": status,
                "generation": generation,
                "attempts": attempts,
                "age": timedelta(hours=hours_ago),
                "endpoint": uuid.UUID(endpoint_id),
                **({"took": timedelta(seconds=took)} if status == "delivered" else {}),
            },
        )


async def _overview(client: httpx.AsyncClient, period: str = "24h") -> dict[str, Any]:
    response = await client.get(OVERVIEW, params={"period": period})
    assert response.status_code == 200, response.text
    data: dict[str, Any] = response.json()["data"]
    return data


async def test_counts_by_state_and_the_success_rate(app: FastAPI, engine: Engine) -> None:
    async with _signed_in(app, "a@example.com") as (client, endpoint):
        for status, count in {
            "delivered": 3, "dead": 1, "pending": 1, "processing": 1, "retry_scheduled": 1,
            "cancelled": 1,
        }.items():  # fmt: skip
            for _ in range(count):
                _event(engine, endpoint, status)

        data = await _overview(client)

    assert (data["received"], data["delivered"], data["dead"]) == (8, 3, 1)
    assert (data["waiting"], data["cancelled"]) == (3, 1)
    assert data["success_rate"] == 0.75  # what waits or was cancelled does not lower it


async def test_the_delivery_time_includes_retries_but_not_replays(
    app: FastAPI, engine: Engine
) -> None:
    async with _signed_in(app, "a@example.com") as (client, endpoint):
        for took in range(1, 22):  # 1 to 21 seconds
            _event(engine, endpoint, "delivered", took=took)
        # Replayed much later by hand: that time says nothing about the destination.
        _event(engine, endpoint, "delivered", took=3000, generation=2)
        _event(engine, endpoint, "dead")

        data = await _overview(client)

    assert data["delivery_time_ms"] == {"median": 11_000, "p95": 20_000}
    assert data["delivered"] == 22


async def test_without_events_there_is_no_rate_and_no_time(app: FastAPI, engine: Engine) -> None:
    async with _signed_in(app, "a@example.com") as (client, endpoint):
        assert await _overview(client) | {"received_from": ""} == {
            "period": "24h", "received_from": "", "received": 0, "delivered": 0, "dead": 0,
            "waiting": 0, "cancelled": 0, "retried": 0, "success_rate": None,
            "delivery_time_ms": None,
        }  # fmt: skip
        _event(engine, endpoint, "pending")
        assert (await _overview(client))["success_rate"] is None


@pytest.mark.parametrize(("period", "hours"), [("24h", 24), ("7d", 7 * 24), ("30d", 30 * 24)])
async def test_the_period_is_when_the_webhook_was_received(
    app: FastAPI, engine: Engine, period: str, hours: int
) -> None:
    async with _signed_in(app, "a@example.com") as (client, endpoint):
        _event(engine, endpoint, "delivered", hours_ago=hours - 0.1)
        _event(engine, endpoint, "delivered", hours_ago=hours + 0.1)

        data = await _overview(client, period)

    assert (data["period"], data["received"]) == (period, 1)
    begin = datetime.now(UTC) - timedelta(hours=hours)
    assert abs(datetime.fromisoformat(data["received_from"]) - begin) < timedelta(minutes=1)


async def test_counts_only_the_callers_events_also_with_an_api_key(
    app: FastAPI, engine: Engine
) -> None:
    async with (
        _signed_in(app, "a@example.com") as (client, endpoint),
        _signed_in(app, "b@example.com") as (_, others),
    ):
        _event(engine, endpoint, "dead")
        for _ in range(3):
            _event(engine, others, "delivered")
        key = (await client.post("/api/v1/api-keys", json={"name": "k"})).json()["data"]["key"]
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url=ORIGIN,
            headers={"Authorization": f"Bearer {key}"},
        ) as script:
            for caller in (client, script):
                data = await _overview(caller)
                assert (data["received"], data["delivered"], data["dead"]) == (1, 0, 1)


@pytest.mark.parametrize("query", ["period=1y", "period=", "perod=7d"])
async def test_refuses_other_periods_and_unknown_parameters(app: FastAPI, query: str) -> None:
    async with _signed_in(app, "a@example.com") as (client, _):
        assert (await client.get(f"{OVERVIEW}?{query}")).status_code == 422


async def test_slow_counting_neither_piles_up_nor_goes_on_for_long(
    app: FastAPI, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Captures use the same database connections, so counting must never take them all."""
    monkeypatch.setattr("app.modules.analytics.service.MAX_SECONDS", 1.0)
    async with (
        _signed_in(app, "a@example.com") as (client, _),
        _signed_in(app, "b@example.com") as (other, _),
    ):
        with engine.begin() as conn:  # makes every count wait
            conn.execute(text("LOCK TABLE webhook_events IN ACCESS EXCLUSIVE MODE"))
            answers = await asyncio.gather(
                client.get(OVERVIEW), client.get(OVERVIEW), other.get(OVERVIEW)
            )
        after = await client.get(OVERVIEW)

    assert sorted((a.status_code, a.json()["error"]["code"]) for a in answers) == [
        (422, "PERIOD_TOO_LARGE"),  # each customer's first one gave up after a second
        (422, "PERIOD_TOO_LARGE"),
        (503, "OVERVIEW_BUSY"),
    ]
    assert next(a for a in answers if a.status_code == 503).headers["Retry-After"] == "1"
    assert after.status_code == 200


async def _report(client: httpx.AsyncClient, **query: str) -> dict[str, Any]:
    response = await client.get(REPORT, params=query)
    assert response.status_code == 200, response.text
    data: dict[str, Any] = response.json()["data"]
    return data


async def _second_endpoint(client: httpx.AsyncClient) -> str:
    body = {"name": "Second", "destination_url": "https://receiver.example.com/2"}
    second: str = (await client.post("/api/v1/endpoints", json=body)).json()["data"]["id"]
    return second


@pytest.mark.parametrize(
    ("period", "count", "hours"), [("24h", 24, 1), ("7d", 28, 6), ("30d", 30, 24)]
)
async def test_report_splits_the_period_into_equal_parts_up_to_now(
    app: FastAPI, engine: Engine, period: str, count: int, hours: int
) -> None:
    async with _signed_in(app, "a@example.com") as (client, endpoint):
        # Arrives while the request is being answered.
        _event(engine, endpoint, "delivered", hours_ago=-0.01)
        _event(engine, endpoint, "dead", hours_ago=hours * 1.5)
        _event(engine, endpoint, "delivered", hours_ago=hours * (count - 0.5))
        _event(engine, endpoint, "delivered", hours_ago=hours * (count + 0.5))  # too old

        data = await _report(client, period=period)

    parts = data["buckets"]
    assert (data["period"], data["bucket_seconds"], len(parts)) == (period, hours * 3600, count)
    starts = [datetime.fromisoformat(part["starts_at"]) for part in parts]
    assert starts[0] == datetime.fromisoformat(data["received_from"])
    assert {b - a for a, b in zip(starts, starts[1:], strict=False)} == {timedelta(hours=hours)}
    assert abs(starts[-1] + timedelta(hours=hours) - datetime.now(UTC)) < timedelta(minutes=1)
    # Parts in which nothing arrived are there too.
    assert [(p["received"], p["dead"]) for p in parts] == [
        (1, 0), *[(0, 0)] * (count - 3), (1, 1), (1, 0),
    ]  # fmt: skip
    assert parts[1]["success_rate"] is None
    assert parts[1]["delivery_time_ms"] is None


async def test_report_has_the_same_figures_as_the_overview(app: FastAPI, engine: Engine) -> None:
    async with _signed_in(app, "a@example.com") as (client, endpoint):
        for status in STATE:
            _event(engine, endpoint, status)
        for took in range(1, 22):
            _event(engine, endpoint, "delivered", took=took)
        _event(engine, endpoint, "delivered", took=3000, generation=2)
        overview = await _overview(client)
        data = await _report(client)

    names = ("received", "delivered", "dead", "waiting", "cancelled", "retried")
    for name in names:
        assert sum(part[name] for part in data["buckets"]) == overview[name], name
    (row,) = data["endpoints"]
    assert row == {"endpoint_id": endpoint} | {
        name: overview[name] for name in (*names, "success_rate", "delivery_time_ms")
    }


async def test_report_compares_endpoints_the_busiest_first(app: FastAPI, engine: Engine) -> None:
    async with _signed_in(app, "a@example.com") as (client, first):
        second = await _second_endpoint(client)
        _event(engine, first, "dead")
        for took in (1, 2, 3):
            _event(engine, second, "delivered", took=took)

        everything = await _report(client)
        filtered = await _report(client, endpoint_id=first)

    rows = [(r["endpoint_id"], r["received"], r["success_rate"]) for r in everything["endpoints"]]
    assert rows == [(second, 3, 1.0), (first, 1, 0.0)]
    assert everything["endpoints"][0]["delivery_time_ms"]["median"] == 2000
    assert sum(part["received"] for part in everything["buckets"]) == 4
    # The filter applies to all of it.
    assert [r["endpoint_id"] for r in filtered["endpoints"]] == [first]
    assert sum(part["received"] for part in filtered["buckets"]) == 1


async def test_counts_webhooks_that_needed_a_retry(app: FastAPI, engine: Engine) -> None:
    async with _signed_in(app, "a@example.com") as (client, endpoint):
        _event(engine, endpoint, "delivered", attempts=1)
        _event(engine, endpoint, "delivered", attempts=2)
        _event(engine, endpoint, "dead", attempts=5)
        _event(engine, endpoint, "dead", attempts=1)  # given up at once
        _event(engine, endpoint, "retry_scheduled", attempts=1)  # its first one failed
        _event(engine, endpoint, "processing", attempts=1)
        # Held back by us before any attempt (ADR-033): the destination did nothing wrong.
        _event(engine, endpoint, "retry_scheduled", attempts=0)

        data = await _report(client)

    assert data["endpoints"][0]["retried"] == 3


async def test_report_shows_nothing_of_other_customers(app: FastAPI, engine: Engine) -> None:
    async with (
        _signed_in(app, "a@example.com") as (client, endpoint),
        _signed_in(app, "b@example.com") as (_, others),
    ):
        _event(engine, endpoint, "dead")
        _event(engine, others, "delivered")

        own = await _report(client)
        asked_for_theirs = await _report(client, endpoint_id=others)

    assert [r["endpoint_id"] for r in own["endpoints"]] == [endpoint]
    assert sum(part["received"] for part in own["buckets"]) == 1
    assert asked_for_theirs["endpoints"] == []
    assert sum(part["received"] for part in asked_for_theirs["buckets"]) == 0


@pytest.mark.parametrize("query", ["period=1y", "endpoint_id=x", "endpoint=7"])
async def test_report_refuses_other_parameters(app: FastAPI, query: str) -> None:
    async with _signed_in(app, "a@example.com") as (client, _):
        assert (await client.get(f"{REPORT}?{query}")).status_code == 422


async def test_report_and_overview_share_the_one_count_per_customer(
    app: FastAPI, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.modules.analytics.service.MAX_SECONDS", 1.0)
    async with _signed_in(app, "a@example.com") as (client, _):
        with engine.begin() as conn:
            conn.execute(text("LOCK TABLE webhook_events IN ACCESS EXCLUSIVE MODE"))
            answers = await asyncio.gather(client.get(REPORT), client.get(OVERVIEW))
    assert sorted(a.status_code for a in answers) == [422, 503]


def test_counting_reads_the_index_only(engine: Engine) -> None:
    """Webhooks are large; reading them all to count them took five times as long (ADR-053)."""
    repository = DeliveryFiguresRepository(AsyncSession(), TenantContext(uuid.uuid4()))
    report = repository.report_statement(datetime.now(UTC), timedelta(days=1), 30, None)
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text("VACUUM webhook_events"))
        for other in ("seqscan", "bitmapscan"):  # the table is empty
            conn.execute(text(f"SET enable_{other} = off"))
        sql = report.compile(conn, compile_kwargs={"literal_binds": True})
        plan = "\n".join(conn.exec_driver_sql(f"EXPLAIN {sql}".replace("%", "%%")).scalars())
    assert "Index Only Scan using ix_webhook_events_figures" in plan, plan
    assert plan.count("Scan") == 1, plan
