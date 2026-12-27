"""Webhooks and bytes a customer may send in a day (T047, ADR-056)."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any

import httpx
import pytest
from fastapi import Depends
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.common.clock import utc_now
from app.common.config import (
    DEFAULT_DB_MAX_OVERFLOW,
    DEFAULT_DB_POOL_SIZE,
    AppEnv,
    Settings,
)
from app.db.engine import (
    create_async_db_engine,
    create_async_session_factory,
    create_migration_engine,
)
from app.db.session import get_db_session
from app.db.tenancy import TenantContext
from app.main import create_app
from app.modules.ingestion.dependencies import get_ingestion_service
from app.modules.ingestion.request_capture import CapturedRequest
from app.modules.ingestion.service import IngestionService
from app.modules.usage.repository import (
    DEFAULT_DAILY_BYTES,
    DEFAULT_DAILY_EVENTS,
    SLOTS,
    DailyUsageRepository,
)

pytestmark = pytest.mark.integration

ORIGIN = "http://localhost:8080"
EMAIL = "a@example.com"
USAGE = "/api/v1/usage"


class Site:
    def __init__(self, app: Any, stack: AsyncExitStack[Any], database_url: str) -> None:
        self.app = app
        self._stack = stack
        self.database_url = database_url

    async def client(self, **headers: str) -> httpx.AsyncClient:
        transport = httpx.ASGITransport(app=self.app)
        return await self._stack.enter_async_context(
            httpx.AsyncClient(transport=transport, base_url=ORIGIN, headers=headers)
        )

    async def customer(self, email: str = EMAIL) -> httpx.AsyncClient:
        client = await self.client(Origin=ORIGIN)
        body = {"email": email, "password": "correct horse battery staple"}
        assert (await client.post("/api/v1/auth/register", json=body)).status_code == 201
        assert (await client.post("/api/v1/auth/login", json=body)).status_code == 200
        return client

    async def capture_path(self, customer: httpx.AsyncClient, **options: str) -> str:
        body = {"name": "n", "destination_url": "https://r.example.com/h"} | options
        answer = await customer.post("/api/v1/endpoints", json=body)
        assert answer.status_code == 201, answer.text
        return f"/webhooks/in/{answer.json()['data']['capture_token']}"

    def sql(self, statement: str) -> list[tuple[Any, ...]]:
        engine = create_migration_engine(self.database_url)
        try:
            with engine.begin() as conn:
                result = conn.execute(text(statement))
                return [tuple(row) for row in result] if result.returns_rows else []
        finally:
            engine.dispose()

    def set_limits(self, events: int | str = "NULL", size: int | str = "NULL") -> None:
        self.sql(
            f"UPDATE users SET daily_event_limit = {events}, daily_byte_limit = {size}"  # noqa: S608
            f" WHERE email = '{EMAIL}'"
        )

    def stored(self) -> tuple[Any, ...]:
        """Webhooks, outbox records, and what is counted."""
        (row,) = self.sql(
            "SELECT (SELECT count(*) FROM webhook_events), (SELECT count(*) FROM outbox),"
            " (SELECT coalesce(sum(events), 0) FROM daily_usage)"
        )
        return row


@pytest.fixture
async def site(clean_database: str, redis_url: str) -> AsyncIterator[Site]:
    app = create_app(
        Settings(
            app_env=AppEnv.TEST,
            database_url=clean_database,
            redis_url=redis_url,
            public_base_url=ORIGIN,
        )
    )
    async with app.router.lifespan_context(app), AsyncExitStack[Any]() as stack:
        yield Site(app, stack, clean_database)


@pytest.fixture
async def factory(clean_database: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_db_engine(Settings(app_env=AppEnv.TEST, database_url=clean_database))
    yield create_async_session_factory(engine)
    await engine.dispose()


async def test_webhooks_over_the_limit_are_refused_until_midnight(site: Site) -> None:
    customer, other = await site.customer(), await site.customer("b@example.com")
    first, second = [await site.capture_path(customer) for _ in range(2)]
    others = await site.capture_path(other)
    site.set_limits(events=2)
    sender = await site.client()

    # The endpoints of a customer count together.
    statuses = [(await sender.post(path, content=b"{}")).status_code for path in (first, second)]
    before = utc_now()
    refused = await sender.post(first, content=b"{}")

    assert statuses == [202, 202]
    assert (refused.status_code, refused.json()["error"]["code"]) == (429, "DAILY_LIMIT_REACHED")
    midnight = datetime.combine(before.date() + timedelta(days=1), datetime.min.time(), UTC)
    assert int(refused.headers["Retry-After"]) == pytest.approx(
        (midnight - before).total_seconds(), abs=30
    )
    assert site.stored() == (2, 2, 2)
    assert (await sender.post(others, content=b"{}")).status_code == 202


async def test_a_new_day_starts_at_midnight_utc(site: Site) -> None:
    path = await site.capture_path(await site.customer())
    site.set_limits(events=1)
    sender = await site.client()
    moment = datetime(2026, 12, 27, 23, 59, 58, tzinfo=UTC)

    def service(session: Annotated[AsyncSession, Depends(get_db_session)]) -> IngestionService:
        return IngestionService(session, clock=lambda: moment)

    site.app.dependency_overrides[get_ingestion_service] = service
    answers = [await sender.post(path, content=b"") for _ in range(2)]
    assert [a.status_code for a in answers] == [202, 429]
    assert answers[1].headers["Retry-After"] == "2"
    moment += timedelta(seconds=2)
    assert (await sender.post(path, content=b"")).status_code == 202


async def test_the_size_counts_with_headers_and_query(site: Site) -> None:
    customer = await site.customer()
    path = await site.capture_path(customer)
    sender = await site.client()
    assert (await sender.post(f"{path}?q=1", content=b"x" * 1000)).status_code == 202

    used = (await customer.get(USAGE)).json()["data"]["bytes"]["used"]
    ((stored,),) = site.sql(
        "SELECT octet_length(body) + length(query_string) + (SELECT sum(length(h->>0) +"
        " length(h->>1)) FROM jsonb_array_elements(headers::jsonb) h) FROM webhook_events"
    )
    assert used == stored > 1000

    site.set_limits(size=used * 2 - 1)
    assert (await sender.post(f"{path}?q=1", content=b"x" * 1000)).status_code == 429
    # A smaller one still fits.
    assert (await sender.post(path, content=b"")).status_code == 202


@pytest.mark.parametrize("limits", [{"events": 3}, {"size": 900}])
async def test_captures_at_the_same_moment_pass_the_limit_by_little(
    site: Site, limits: dict[str, int]
) -> None:
    path = await site.capture_path(await site.customer())
    site.set_limits(**limits)
    sender = await site.client()

    answers = await asyncio.gather(*(sender.post(path, content=b"x" * 200) for _ in range(40)))

    accepted = [a.status_code for a in answers].count(202)
    assert {a.status_code for a in answers} == {202, 429}
    # One for each connection at most: those that looked before the others were counted.
    assert accepted <= 3 + DEFAULT_DB_POOL_SIZE + DEFAULT_DB_MAX_OVERFLOW
    assert site.stored() == (accepted, accepted, accepted)
    assert (await sender.post(path, content=b"x" * 200)).status_code == 429


async def test_the_owner_sees_refusals_below_the_limit(site: Site) -> None:
    customer = await site.customer()
    path = await site.capture_path(customer)
    site.set_limits(size=1000)
    sender = await site.client()

    async def seen() -> Any:
        return (await customer.get(USAGE)).json()["data"]

    assert (await seen())["last_refused_at"] is None
    before = utc_now()
    assert (await sender.post(path, content=b"x" * 2000)).status_code == 429  # the first of the day
    noted = await seen()
    assert datetime.fromisoformat(noted["last_refused_at"]) >= before
    assert (noted["events"]["used"], noted["bytes"]["used"]) == (0, 0)

    # A flood writes once a minute, and a smaller webhook that fits does not hide the refusal.
    assert (await sender.post(path, content=b"x" * 2000)).status_code == 429
    assert (await sender.post(path, content=b"")).status_code == 202
    assert (await seen())["last_refused_at"] == noted["last_refused_at"]


async def test_a_refusal_that_cannot_be_noted_is_still_a_refusal(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = await site.capture_path(await site.customer())
    site.set_limits(events=0)

    async def broken(*_: object) -> None:
        raise SQLAlchemyError

    monkeypatch.setattr(DailyUsageRepository, "note_refusal", broken)
    answer = await (await site.client()).post(path, content=b"")
    assert (answer.status_code, answer.json()["error"]["code"]) == (429, "DAILY_LIMIT_REACHED")


async def test_counters_that_are_held_stop_only_their_customer(site: Site) -> None:
    customer, other = await site.customer(), await site.customer("b@example.com")
    path, others = await site.capture_path(customer), await site.capture_path(other)
    site.sql(
        "INSERT INTO daily_usage (id, user_id, slot, day, events, bytes)"  # noqa: S608
        f" SELECT gen_random_uuid(), u.id, s, '2026-01-01', 0, 0 FROM users u,"
        f" generate_series(0, {SLOTS - 1}) s WHERE email = '{EMAIL}'"
    )
    sender = await site.client()
    engine = create_migration_engine(site.database_url)
    try:
        with engine.begin() as conn:
            conn.execute(text("SELECT 1 FROM daily_usage FOR UPDATE"))
            busy, fine = await asyncio.gather(
                sender.post(path, content=b""), sender.post(others, content=b"")
            )
    finally:
        engine.dispose()

    assert (busy.status_code, busy.json()["error"]["code"]) == (503, "ENDPOINT_BUSY")
    assert fine.status_code == 202
    assert site.stored() == (1, 1, 1)


async def test_a_capture_from_before_midnight_does_not_bring_yesterday_back(
    site: Site, factory: async_sessionmaker[AsyncSession]
) -> None:
    await site.customer()
    ((user_id,),) = site.sql("SELECT id FROM users")
    today = date(2026, 12, 28)
    yesterday = today - timedelta(days=1)
    async with factory() as session:  # one connection: one counter
        counter = DailyUsageRepository(session, TenantContext(user_id))
        await counter.count(yesterday, 5)
        await counter.count(today, 7)
        await counter.count(yesterday, 11)
        usage = await counter.on(today)
        assert (usage.events, usage.bytes) == (2, 18)
        assert (await counter.on(yesterday)).events == 0
        await counter.note_refusal(yesterday, datetime(2026, 12, 27, 23, 59, tzinfo=UTC))
        assert (await counter.on(today)).last_refused_at is None


async def test_duplicates_neither_count_nor_are_refused(site: Site) -> None:
    path = await site.capture_path(
        await site.customer(), dedupe_strategy="header", dedupe_header="X-Id"
    )
    site.set_limits(events=1)
    sender = await site.client()

    first = await sender.post(path, headers={"X-Id": "1"})
    again = await sender.post(path, headers={"X-Id": "1"})
    new = await sender.post(path, headers={"X-Id": "2"})

    assert [a.status_code for a in (first, again, new)] == [202, 200, 429]
    assert again.json()["data"]["event_id"] == first.json()["data"]["event_id"]
    assert site.stored() == (1, 1, 1)


async def test_the_same_webhook_twice_at_once_takes_the_last_place_once(site: Site) -> None:
    path = await site.capture_path(
        await site.customer(), dedupe_strategy="header", dedupe_header="X-Id"
    )
    site.set_limits(events=1)
    sender = await site.client()

    answers = await asyncio.gather(*(sender.post(path, headers={"X-Id": "1"}) for _ in range(2)))

    assert sorted(a.status_code for a in answers) == [200, 202]
    assert site.stored() == (1, 1, 1)


async def test_shows_the_usage_of_the_own_account(site: Site) -> None:
    customer, other = await site.customer(), await site.customer("b@example.com")
    sender = await site.client()
    await sender.post(await site.capture_path(customer), content=b"{}")
    key = (await customer.post("/api/v1/api-keys", json={"name": "k"})).json()["data"]["key"]
    script = await site.client(Authorization=f"Bearer {key}")

    usage = (await customer.get(USAGE)).json()["data"]
    day = utc_now().date()
    assert usage["day"] == day.isoformat()
    assert usage["resets_at"] == f"{day + timedelta(days=1)}T00:00:00Z"
    assert usage["events"] == {"used": 1, "limit": DEFAULT_DAILY_EVENTS}
    assert usage["bytes"]["limit"] == DEFAULT_DAILY_BYTES
    assert (await script.get(USAGE)).json()["data"] == usage

    site.set_limits(events=50_000, size=250_000_000)
    raised = (await customer.get(USAGE)).json()["data"]
    assert (raised["events"]["limit"], raised["bytes"]["limit"]) == (50_000, 250_000_000)
    others = (await other.get(USAGE)).json()["data"]
    assert others["events"] == {"used": 0, "limit": DEFAULT_DAILY_EVENTS}
    assert others["bytes"] == {"used": 0, "limit": DEFAULT_DAILY_BYTES}


def test_the_approved_limits() -> None:
    assert (DEFAULT_DAILY_EVENTS, DEFAULT_DAILY_BYTES) == (10_000, 50_000_000)


def test_size_of_a_request() -> None:
    request = CapturedRequest(
        method="POST",
        query_string="a=1",
        headers=(("x-id", "12"),),
        content_type=None,
        body=b"four",
        received_at=utc_now(),
    )
    assert request.stored_size == 3 + 4 + 2 + 4
