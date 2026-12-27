"""Listing events and viewing their details and attempts (FR-15, ADR-032)."""

import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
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
from app.modules.events.models import EventStatus
from app.modules.events.repository import EventFilters, EventRepository

pytestmark = pytest.mark.integration

ORIGIN = "http://localhost:8080"
PASSWORD = "correct horse battery staple"
EVENTS = "/api/v1/events"
SIGNATURE = "t=1,v1=signature-zz9"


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


def _client(app: FastAPI, **headers: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers=headers
    )


@dataclass(frozen=True)
class Account:
    session: httpx.AsyncClient
    script: httpx.AsyncClient  # the same account through an API key

    async def endpoint(self) -> dict[str, Any]:
        body = {"name": "E", "destination_url": "https://receiver.example.com/h"}
        created = await self.session.post("/api/v1/endpoints", json=body)
        assert created.status_code == 201, created.text
        data: dict[str, Any] = created.json()["data"]
        return data

    async def capture(self, endpoint: dict[str, Any], body: bytes = b"{}") -> str:
        response = await self.session.post(
            f"/webhooks/in/{endpoint['capture_token']}?key=query-zz9",
            content=body,
            headers={"Content-Type": "application/json", "Stripe-Signature": SIGNATURE},
        )
        assert response.status_code == 202, response.text
        return str(response.json()["data"]["event_id"])

    async def page(self, **params: Any) -> httpx.Response:
        return await self.session.get(EVENTS, params=params)

    async def ids(self, **params: Any) -> list[str]:
        response = await self.page(**params)
        assert response.status_code == 200, response.text
        return [event["id"] for event in response.json()["data"]]


@asynccontextmanager
async def _account(app: FastAPI, email: str) -> AsyncIterator[Account]:
    async with _client(app, Origin=ORIGIN) as session:
        creds = {"email": email, "password": PASSWORD}
        assert (await session.post("/api/v1/auth/register", json=creds)).status_code == 201
        assert (await session.post("/api/v1/auth/login", json=creds)).status_code == 200
        created = await session.post("/api/v1/api-keys", json={"name": "k"})
        key = created.json()["data"]["key"]
        async with _client(app, Authorization=f"Bearer {key}") as script:
            yield Account(session, script)


@pytest.fixture
async def account(app: FastAPI) -> AsyncIterator[Account]:
    async with _account(app, "a@example.com") as created:
        yield created


def _execute(engine: Engine, sql: str, **params: Any) -> None:
    with engine.begin() as conn:
        conn.execute(text(sql), params)


def _rows(engine: Engine, sql: str) -> list[Any]:
    with engine.connect() as conn:
        return list(conn.execute(text(sql)).all())


def _received(engine: Engine, event_id: str, at: str) -> None:
    _execute(
        engine,
        "UPDATE webhook_events SET received_at = cast(:at AS timestamptz) WHERE id = :id",
        at=at,
        id=event_id,
    )


def _add_attempt(engine: Engine, event_id: str, generation: int, number: int) -> None:
    _execute(
        engine,
        "INSERT INTO delivery_attempts (id, user_id, event_id, generation, attempt_number, status,"
        " http_status_code, duration_ms, response_headers, response_body_excerpt, error_type,"
        " started_at, completed_at)"
        " SELECT gen_random_uuid(), user_id, id, :generation, :number, 'failed', 503, 12,"
        """ '[["content-type", "text/plain"], ["x-csrf-token", "token-zz9"]]', 'answer-zz9',"""
        " 'http_status', '2026-12-26T10:00:00Z', '2026-12-26T10:00:01Z'"
        " FROM webhook_events WHERE id = :id",
        id=event_id,
        generation=generation,
        number=number,
    )


# --- list ------------------------------------------------------------------------------------


async def test_list_shows_the_delivery_state_but_no_payload(
    account: Account, engine: Engine
) -> None:
    endpoint = await account.endpoint()
    event_id = await account.capture(endpoint)
    _received(engine, event_id, "2026-12-26T09:00:00Z")

    for client in (account.session, account.script):
        response = await client.get(EVENTS)

        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {
            "success": True,
            "data": [
                {
                    "id": event_id,
                    "endpoint_id": endpoint["id"],
                    "status": "pending",
                    "generation": 1,
                    "attempt_count": 0,
                    "next_attempt_at": None,
                    "last_error": None,
                    "signature_verified": False,
                    "received_at": "2026-12-26T09:00:00Z",
                    "delivered_at": None,
                }
            ],
            "pagination": {"next_cursor": None},
        }


async def test_pages_are_newest_first_and_complete_even_for_equal_times(
    account: Account, engine: Engine
) -> None:
    endpoint = await account.endpoint()
    events = [await account.capture(endpoint) for _ in range(5)]
    _received(engine, events[0], "2026-12-26T12:00:00Z")
    for event_id in events[1:4]:
        _received(engine, event_id, "2026-12-26T11:00:00.123456Z")
    _received(engine, events[4], "2026-12-26T10:00:00Z")

    seen: list[str] = []
    sizes = []
    params: dict[str, Any] = {"limit": 2}
    while True:
        page = (await account.page(**params)).json()
        seen += [event["id"] for event in page["data"]]
        sizes.append(len(page["data"]))
        if page["pagination"]["next_cursor"] is None:
            break
        params["cursor"] = page["pagination"]["next_cursor"]

    assert sizes == [2, 2, 1]
    assert (seen[0], seen[4]) == (events[0], events[4])
    assert seen[1:4] == sorted(events[1:4], reverse=True)


async def test_new_events_do_not_shift_the_next_page(account: Account) -> None:
    endpoint = await account.endpoint()
    events = [await account.capture(endpoint) for _ in range(4)]
    first = (await account.page(limit=2)).json()

    await account.capture(endpoint)

    rest = await account.ids(limit=2, cursor=first["pagination"]["next_cursor"])
    assert [event["id"] for event in first["data"]] + rest == events[::-1]


async def test_full_last_page_has_no_cursor(account: Account) -> None:
    endpoint = await account.endpoint()
    for _ in range(2):
        await account.capture(endpoint)

    page = (await account.page(limit=2)).json()

    assert len(page["data"]) == 2 and page["pagination"]["next_cursor"] is None


async def test_filters_narrow_the_list(account: Account, engine: Engine) -> None:
    first, second = await account.endpoint(), await account.endpoint()
    old, new = await account.capture(first), await account.capture(first)
    other = await account.capture(second)
    _received(engine, old, "2026-12-25T00:00:00Z")
    _received(engine, new, "2026-12-26T00:00:00Z")
    _received(engine, other, "2026-12-27T00:00:00Z")
    _execute(engine, "UPDATE webhook_events SET status = 'dead' WHERE id = :id", id=old)

    assert await account.ids() == [other, new, old]
    assert await account.ids(status="dead") == [old]
    assert await account.ids(endpoint_id=first["id"]) == [new, old]
    assert await account.ids(endpoint_id=first["id"], status="pending") == [new]
    # From is included, to is not, so consecutive ranges never overlap.
    assert await account.ids(received_from="2026-12-26T00:00:00Z") == [other, new]
    assert await account.ids(received_to="2026-12-26T00:00:00Z") == [old]
    assert await account.ids(received_to="2026-12-26T01:00:00+02:00") == [old]


async def test_events_of_a_deleted_endpoint_stay_visible(account: Account) -> None:
    endpoint = await account.endpoint()
    event_id = await account.capture(endpoint)
    await account.session.delete(f"/api/v1/endpoints/{endpoint['id']}")

    assert await account.ids(endpoint_id=endpoint["id"]) == [event_id]


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 101},
        {"status": "lost"},
        {"endpoint_id": "x"},
        {"received_from": "2026-12-26T00:00:00"},  # which time zone?
        {"received_from": "0001-01-01T00:00:00+14:00"},
        {"received_to": "9999-12-31T23:59:59-14:00"},
        {"state": "dead"},  # a mistyped filter must not return everything
    ],
)
async def test_invalid_filters_are_refused(account: Account, params: dict[str, Any]) -> None:
    response = await account.page(**params)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_invalid_cursor_is_refused(account: Account) -> None:
    event_id = await account.capture(await account.endpoint())

    for url in (EVENTS, f"{EVENTS}/{event_id}/attempts"):
        response = await account.session.get(url, params={"cursor": "nonsense"})
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "INVALID_CURSOR"


async def test_another_accounts_filter_and_cursor_reveal_nothing(
    app: FastAPI, account: Account
) -> None:
    endpoint = await account.endpoint()
    for _ in range(3):
        await account.capture(endpoint)
    cursor = (await account.page(limit=1)).json()["pagination"]["next_cursor"]

    async with _account(app, "b@example.com") as other:
        assert await other.ids(endpoint_id=endpoint["id"]) == []
        assert await other.ids(cursor=cursor) == []


@pytest.mark.parametrize("status", [EventStatus.DEAD, EventStatus.CANCELLED])
async def test_rare_status_is_found_without_reading_the_history(
    account: Account, engine: Engine, status: EventStatus
) -> None:
    event_id = await account.capture(await account.endpoint())
    columns = "user_id, endpoint_id, method, query_string, headers, body, dedupe_outcome"
    _execute(
        engine,
        f"INSERT INTO webhook_events (id, {columns}, status, delivered_at, received_at, created_at)"  # noqa: S608
        f" SELECT gen_random_uuid(), {columns}, 'delivered', now(),"
        " now() - n * interval '1 minute', now()"
        " FROM webhook_events, generate_series(1, 5000) n WHERE id = :id",
        id=event_id,
    )
    _execute(engine, "UPDATE webhook_events SET status = :s WHERE id = :id", s=status, id=event_id)
    _execute(engine, "ANALYZE webhook_events")
    [owner] = _rows(engine, "SELECT user_id FROM webhook_events LIMIT 1")

    async with AsyncSession() as unused:
        repository = EventRepository(unused, TenantContext(owner[0]))
        statement = repository.page_statement(EventFilters(status=status), None, 51)
    compiled = statement.compile(engine, compile_kwargs={"render_postcompile": True})
    with engine.connect() as conn:
        [plan] = conn.exec_driver_sql(
            f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {compiled}", compiled.params
        ).scalar_one()

    assert plan["Plan"]["Actual Rows"] == 1
    assert plan["Plan"]["Shared Hit Blocks"] + plan["Plan"]["Shared Read Blocks"] < 20, plan


# --- detail ----------------------------------------------------------------------------------


async def test_session_sees_the_captured_request_without_signatures(account: Account) -> None:
    endpoint = await account.endpoint()
    event_id = await account.capture(endpoint, b'{"n":1,"password":"body-zz9"}')

    response = await account.session.get(f"{EVENTS}/{event_id}")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    data = response.json()["data"]
    [listed] = (await account.page()).json()["data"]
    assert {key: data[key] for key in listed} == listed
    assert data.keys() - listed.keys() == {"method", "content_type", "request"}
    assert (data["method"], data["content_type"]) == ("POST", "application/json")
    assert data["request"]["query_string"] == "key=[redacted]"
    assert data["request"]["body"] == {
        "encoding": "utf-8",
        "content": '{"n":1,"password":"[redacted]"}',
        "size": 29,
        "truncated": False,
    }
    headers = data["request"]["headers"]
    assert ["stripe-signature", "[redacted]"] in headers
    assert ["content-type", "application/json"] in headers
    assert "zz9" not in response.text


async def test_secrets_in_a_captured_form_are_hidden(account: Account) -> None:
    endpoint = await account.endpoint()
    captured = await account.session.post(
        f"/webhooks/in/{endpoint['capture_token']}", data={"user": "a", "password": "zz9"}
    )
    event_id = captured.json()["data"]["event_id"]

    data = (await account.session.get(f"{EVENTS}/{event_id}")).json()["data"]

    assert data["request"]["body"]["content"] == "user=a&password=[redacted]"


async def test_large_body_is_cut(account: Account) -> None:
    event_id = await account.capture(await account.endpoint(), b"x" * 70_000)

    data = (await account.session.get(f"{EVENTS}/{event_id}")).json()["data"]

    assert data["request"]["body"] == {
        "encoding": "utf-8",
        "content": "x" * 65_536,
        "size": 70_000,
        "truncated": True,
    }


async def test_api_key_sees_no_payload(account: Account, engine: Engine) -> None:
    event_id = await account.capture(await account.endpoint(), b"body-zz9")
    _add_attempt(engine, event_id, 1, 1)

    detail = await account.script.get(f"{EVENTS}/{event_id}")
    attempts = await account.script.get(f"{EVENTS}/{event_id}/attempts")

    assert detail.status_code == attempts.status_code == 200
    assert detail.json()["data"]["request"] is None
    assert detail.json()["data"]["status"] == "pending"
    assert detail.json()["data"]["content_type"] == "application/json"
    [attempt] = attempts.json()["data"]
    assert attempt["response"] is None
    assert (attempt["http_status_code"], attempt["error_type"]) == (503, "http_status")
    assert "zz9" not in detail.text + attempts.text


# --- attempts --------------------------------------------------------------------------------


async def test_attempts_of_every_generation_in_order(account: Account, engine: Engine) -> None:
    event_id = await account.capture(await account.endpoint())
    for generation, number in ((2, 1), (1, 2), (1, 10), (1, 1)):
        _add_attempt(engine, event_id, generation, number)
    url = f"{EVENTS}/{event_id}/attempts"

    first = (await account.session.get(url, params={"limit": 3})).json()
    cursor = first["pagination"]["next_cursor"]
    second = (await account.session.get(url, params={"limit": 3, "cursor": cursor})).json()

    order = [(a["generation"], a["attempt_number"]) for a in first["data"] + second["data"]]
    assert order == [(1, 1), (1, 2), (1, 10), (2, 1)]
    assert second["pagination"]["next_cursor"] is None
    attempt = first["data"][0]
    assert uuid.UUID(attempt.pop("id"))
    assert attempt == {
        "generation": 1,
        "attempt_number": 1,
        "status": "failed",
        "http_status_code": 503,
        "duration_ms": 12,
        "error_type": "http_status",
        "started_at": "2026-12-26T10:00:00Z",
        "completed_at": "2026-12-26T10:00:01Z",
        "response": {
            "headers": [["content-type", "text/plain"], ["x-csrf-token", "[redacted]"]],
            "body_excerpt": "answer-zz9",
        },
    }


async def test_attempt_without_an_answer(account: Account, engine: Engine) -> None:
    event_id = await account.capture(await account.endpoint())
    _add_attempt(engine, event_id, 1, 1)
    _execute(
        engine,
        "UPDATE delivery_attempts SET http_status_code = NULL, response_headers = NULL,"
        " response_body_excerpt = NULL, error_type = 'timeout'",
    )

    response = await account.session.get(f"{EVENTS}/{event_id}/attempts")

    [attempt] = response.json()["data"]
    assert attempt["response"] == {"headers": [], "body_excerpt": None}


async def test_secrets_echoed_by_the_destination_are_hidden(
    account: Account, engine: Engine
) -> None:
    event_id = await account.capture(await account.endpoint())
    _add_attempt(engine, event_id, 1, 1)
    _execute(
        engine,
        "UPDATE delivery_attempts SET response_body_excerpt = :body, response_headers = "
        """'[["content-type", "application/x-www-form-urlencoded"],"""
        """ ["location", "https://a.example/?token=zz9"]]'""",
        body="user=a&password=zz9",
    )

    response = await account.session.get(f"{EVENTS}/{event_id}/attempts")

    [attempt] = response.json()["data"]
    assert attempt["response"]["body_excerpt"] == "user=a&password=[redacted]"
    assert "zz9" not in response.text


async def test_fields_chosen_by_the_owner_are_hidden(account: Account, engine: Engine) -> None:
    endpoint = await account.endpoint()
    path = f"/api/v1/endpoints/{endpoint['id']}"
    event_id = await account.capture(endpoint, b'{"taxId":"zz9","n":1}')
    other_id = await account.capture(await account.endpoint(), b'{"taxId":"zz9","n":1}')
    _add_attempt(engine, event_id, 1, 1)
    _execute(
        engine,
        "UPDATE delivery_attempts SET response_body_excerpt = :body, response_headers = "
        """'[["content-type", "application/json"]]'""",
        body='{"tax_id":"zz9"}',
    )

    async def shown(event: str) -> str:
        detail = await account.session.get(f"{EVENTS}/{event}")
        attempts = await account.session.get(f"{EVENTS}/{event}/attempts")
        assert (detail.status_code, attempts.status_code) == (200, 200)
        return detail.text + attempts.text

    assert "zz9" in await shown(event_id)
    changed = await account.session.patch(path, json={"hidden_fields": ["tax_id"]})
    assert changed.json()["data"]["hidden_fields"] == ["tax_id"]
    # Events from before the change, too, but not those of other endpoints.
    assert "zz9" not in await shown(event_id)
    assert "zz9" in await shown(other_id)

    assert (await account.session.delete(path)).status_code == 200
    assert "zz9" not in await shown(event_id)
    [(stored,)] = _rows(engine, f"SELECT body FROM webhook_events WHERE id = '{event_id}'")  # noqa: S608
    assert b"zz9" in stored


async def test_event_without_attempts_and_unknown_event(account: Account) -> None:
    event_id = await account.capture(await account.endpoint())

    none_yet = await account.session.get(f"{EVENTS}/{event_id}/attempts")
    assert (none_yet.status_code, none_yet.json()["data"]) == (200, [])
    for path in ("", "/attempts"):
        unknown = await account.session.get(f"{EVENTS}/{uuid.uuid4()}{path}")
        assert unknown.status_code == 404
        assert unknown.json()["error"]["code"] == "EVENT_NOT_FOUND"
