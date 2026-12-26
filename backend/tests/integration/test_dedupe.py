"""Deduplication of captures, end to end (T022, ADR-022)."""

import asyncio
import re
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from enum import StrEnum
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import Connection, text

from app.common.config import AppEnv, Settings
from app.common.errors import AppError
from app.db.engine import (
    create_async_db_engine,
    create_async_session_factory,
    create_migration_engine,
)
from app.db.tenancy import TenantContext, TenantMismatchError
from app.main import create_app
from app.modules.audit.trail import Actor
from app.modules.auth.models import User
from app.modules.endpoints.dedupe import DedupeSettings
from app.modules.endpoints.models import DedupeStrategy
from app.modules.endpoints.service import EndpointDefaults, EndpointService
from app.modules.events.models import DedupeOutcome, WebhookEvent
from app.modules.events.repository import EventRepository
from app.modules.ingestion import service as ingestion_service
from app.modules.security.signatures import SignatureProvider

pytestmark = pytest.mark.integration

ORIGIN = "http://localhost:8080"
PASSWORD = "correct horse battery staple"
DEST = "https://receiver.example.com/hooks"
CONCURRENT_CAPTURES = 10
WAIT_DEADLINE_SECONDS = 5.0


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
async def owner(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url=ORIGIN, headers={"Origin": ORIGIN}
    ) as client:
        creds = {"email": "a@example.com", "password": PASSWORD}
        assert (await client.post("/api/v1/auth/register", json=creds)).status_code == 201
        assert (await client.post("/api/v1/auth/login", json=creds)).status_code == 200
        yield client


@pytest.fixture
async def sender(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as client:
        yield client


async def _endpoint(owner: httpx.AsyncClient, **dedupe: str) -> dict[str, Any]:
    response = await owner.post(
        "/api/v1/endpoints", json={"name": "Hooks", "destination_url": DEST, **dedupe}
    )
    assert response.status_code == 201, response.text
    data: dict[str, Any] = response.json()["data"]
    return data


async def _capture(
    sender: httpx.AsyncClient, endpoint: dict[str, Any], body: bytes = b"{}", **headers: str
) -> httpx.Response:
    return await sender.post(
        f"/webhooks/in/{endpoint['capture_token']}",
        content=body,
        headers={k.replace("_", "-"): v for k, v in headers.items()},
    )


def _events(database_url: str) -> list[Any]:
    engine = create_migration_engine(database_url)
    try:
        with engine.connect() as conn:
            return list(
                conn.execute(
                    text(
                        "SELECT e.id, e.endpoint_id, e.dedupe_key, e.dedupe_outcome, e.body, "
                        "(SELECT count(*) FROM outbox o WHERE o.event_id = e.id) AS outbox "
                        "FROM webhook_events e ORDER BY e.created_at"
                    )
                )
            )
    finally:
        engine.dispose()


async def test_github_redelivery_is_acknowledged_with_the_original_event(
    owner: httpx.AsyncClient, sender: httpx.AsyncClient, clean_database: str
) -> None:
    endpoint = await _endpoint(owner, dedupe_strategy="github")

    first = await _capture(sender, endpoint, b'{"a":1}', x_github_delivery="d-1")
    again = await _capture(sender, endpoint, b'{"a":1}', x_github_delivery="d-1")
    other = await _capture(sender, endpoint, b'{"a":1}', x_github_delivery="d-2")

    assert first.status_code == 202 and first.json()["data"]["duplicate"] is False
    assert again.status_code == 200
    assert again.json()["data"] == {"event_id": first.json()["data"]["event_id"], "duplicate": True}
    assert other.status_code == 202
    rows = _events(clean_database)
    assert [(r.dedupe_key, r.dedupe_outcome, r.outbox) for r in rows] == [
        ("github:d-1", "keyed", 1),
        ("github:d-2", "keyed", 1),
    ]


async def test_stripe_event_id_wins_over_body_differences(
    owner: httpx.AsyncClient, sender: httpx.AsyncClient, clean_database: str
) -> None:
    """The provider's event ID identifies the event; the first body stored is kept."""
    endpoint = await _endpoint(owner, dedupe_strategy="stripe")
    first = await _capture(sender, endpoint, b'{"id":"evt_1","attempt":1}')
    retry = await _capture(sender, endpoint, b'{"id":"evt_1","attempt":2}')

    assert (first.status_code, retry.status_code) == (202, 200)
    [row] = _events(clean_database)
    assert (row.dedupe_key, bytes(row.body)) == ("stripe:evt_1", b'{"id":"evt_1","attempt":1}')


async def test_request_without_a_usable_key_is_stored_as_new_and_marked(
    owner: httpx.AsyncClient, sender: httpx.AsyncClient, clean_database: str
) -> None:
    endpoint = await _endpoint(owner, dedupe_strategy="stripe")
    for _ in range(2):
        response = await _capture(sender, endpoint, b"not json")
        assert response.status_code == 202
        assert response.json()["data"]["duplicate"] is False

    rows = _events(clean_database)
    assert [(r.dedupe_key, r.dedupe_outcome) for r in rows] == [(None, "missing")] * 2


async def test_identical_payloads_are_not_duplicates_without_dedupe(
    owner: httpx.AsyncClient, sender: httpx.AsyncClient, clean_database: str
) -> None:
    endpoint = await _endpoint(owner)
    assert endpoint["dedupe_strategy"] == "none" and endpoint["dedupe_header"] is None
    for _ in range(2):
        response = await _capture(sender, endpoint, b'{"id":"evt_1"}', x_github_delivery="d-1")
        assert response.status_code == 202
    assert [r.dedupe_outcome for r in _events(clean_database)] == ["disabled"] * 2


async def test_custom_header_strategy(
    owner: httpx.AsyncClient, sender: httpx.AsyncClient, clean_database: str
) -> None:
    endpoint = await _endpoint(owner, dedupe_strategy="header", dedupe_header="Idempotency-Key")
    assert endpoint["dedupe_header"] == "idempotency-key"

    first = await _capture(sender, endpoint, idempotency_key="k-1")
    again = await _capture(sender, endpoint, IDEMPOTENCY_KEY="k-1")
    assert (first.status_code, again.status_code) == (202, 200)
    [row] = _events(clean_database)
    assert row.dedupe_key == "header:idempotency-key:k-1"


async def test_keys_are_scoped_to_their_endpoint(
    owner: httpx.AsyncClient, sender: httpx.AsyncClient, clean_database: str
) -> None:
    one = await _endpoint(owner, dedupe_strategy="github")
    two = await _endpoint(owner, dedupe_strategy="github")
    for endpoint in (one, two):
        response = await _capture(sender, endpoint, x_github_delivery="d-1")
        assert response.status_code == 202
    assert len(_events(clean_database)) == 2


async def test_changing_strategy_starts_a_new_key_namespace(
    owner: httpx.AsyncClient, sender: httpx.AsyncClient, clean_database: str
) -> None:
    endpoint = await _endpoint(owner, dedupe_strategy="github")
    assert (await _capture(sender, endpoint, x_github_delivery="d-1")).status_code == 202

    response = await owner.patch(
        f"/api/v1/endpoints/{endpoint['id']}",
        json={"dedupe_strategy": "header", "dedupe_header": "x-github-delivery"},
    )
    assert response.status_code == 200, response.text
    assert (await _capture(sender, endpoint, x_github_delivery="d-1")).status_code == 202
    assert (await _capture(sender, endpoint, x_github_delivery="d-1")).status_code == 200
    assert [r.dedupe_key for r in _events(clean_database)] == [
        "github:d-1",
        "header:x-github-delivery:d-1",
    ]


async def test_concurrent_identical_captures_store_exactly_one_event(
    owner: httpx.AsyncClient, sender: httpx.AsyncClient, clean_database: str
) -> None:
    endpoint = await _endpoint(owner, dedupe_strategy="github")

    responses = await asyncio.gather(
        *(
            _capture(sender, endpoint, b'{"n":1}', x_github_delivery="race")
            for _ in range(CONCURRENT_CAPTURES)
        )
    )

    statuses = sorted(r.status_code for r in responses)
    assert statuses == [200] * (CONCURRENT_CAPTURES - 1) + [202]
    assert len({r.json()["data"]["event_id"] for r in responses}) == 1
    [row] = _events(clean_database)
    assert row.outbox == 1


async def test_pause_wins_over_duplicate_detection(
    owner: httpx.AsyncClient, sender: httpx.AsyncClient
) -> None:
    endpoint = await _endpoint(owner, dedupe_strategy="github")
    assert (await _capture(sender, endpoint, x_github_delivery="d-1")).status_code == 202
    assert (await owner.post(f"/api/v1/endpoints/{endpoint['id']}/pause")).status_code == 200
    assert (await _capture(sender, endpoint, x_github_delivery="d-1")).status_code == 503


# --- endpoint settings through the API -----------------------------------------------------


async def test_dedupe_settings_are_validated_audited_and_returned(
    owner: httpx.AsyncClient, clean_database: str
) -> None:
    endpoint = await _endpoint(owner, dedupe_strategy="shopify")
    assert (endpoint["dedupe_strategy"], endpoint["dedupe_header"]) == ("shopify", None)

    path = f"/api/v1/endpoints/{endpoint['id']}"
    for invalid in (
        {"dedupe_header": "x-id"},
        {"dedupe_strategy": "header"},
        {"dedupe_strategy": "header", "dedupe_header": "authorization"},
        {"dedupe_strategy": "body-hash"},
    ):
        response = await owner.patch(path, json=invalid)
        assert response.status_code == 422, invalid

    response = await owner.patch(path, json={"dedupe_strategy": "none"})
    assert response.json()["data"]["dedupe_strategy"] == "none"
    unchanged = await owner.patch(path, json={"dedupe_strategy": "none"})
    assert unchanged.json()["data"]["updated_at"] == response.json()["data"]["updated_at"]

    engine = create_migration_engine(clean_database)
    try:
        with engine.connect() as conn:
            details = [
                row[0]
                for row in conn.execute(
                    text(
                        "SELECT details FROM audit_logs WHERE action NOT LIKE 'session.%'"
                        " ORDER BY created_at, action"
                    )
                )
            ]
    finally:
        engine.dispose()
    assert details[0]["dedupe_strategy"] == "shopify"
    assert details[1] == {"changes": {"dedupe_strategy": {"old": "shopify", "new": "none"}}}
    assert len(details) == 2  # the no-op PATCH recorded nothing


@pytest.mark.parametrize(
    ("constraint", "enum"),
    [
        ("ck_webhook_endpoints_dedupe_strategy_known", DedupeStrategy),
        ("ck_webhook_events_dedupe_outcome_known", DedupeOutcome),
        ("ck_endpoint_verification_secrets_provider_known", SignatureProvider),
    ],
)
async def test_check_constraints_match_their_enums(
    clean_database: str, constraint: str, enum: type[StrEnum]
) -> None:
    engine = create_migration_engine(clean_database)
    try:
        with engine.connect() as conn:
            definition = conn.execute(
                text("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = :n"),
                {"n": constraint},
            ).scalar_one()
    finally:
        engine.dispose()
    assert set(re.findall(r"'([^']+)'::", definition)) == {m.value for m in enum}


async def test_duplicate_whose_original_vanished_asks_the_sender_to_retry(
    owner: httpx.AsyncClient, sender: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the conflicting event disappears before it is read back, nothing is claimed."""
    endpoint = await _endpoint(owner, dedupe_strategy="github")
    assert (await _capture(sender, endpoint, x_github_delivery="d-1")).status_code == 202

    async def vanished(*_: object) -> None:
        return None

    monkeypatch.setattr(EventRepository, "find_by_dedupe_key", vanished)
    response = await _capture(sender, endpoint, x_github_delivery="d-1")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "ENDPOINT_BUSY"


async def test_service_rejects_invalid_dedupe_settings_from_any_caller(
    clean_database: str,
) -> None:
    engine = create_async_db_engine(Settings(app_env=AppEnv.TEST, database_url=clean_database))
    factory = create_async_session_factory(engine)
    try:
        async with factory() as session:
            user = User(email="svc@example.com", password_hash="unused")
            session.add(user)
            await session.commit()
            tenant = TenantContext(user.id)
        defaults = EndpointDefaults(public_origin=ORIGIN, max_attempts=8, timeout_seconds=10)
        for settings in (
            DedupeSettings(DedupeStrategy.HEADER),
            DedupeSettings("body-hash"),  # type: ignore[arg-type]
            DedupeSettings(DedupeStrategy.HEADER, "cookie"),
        ):
            async with factory() as session:
                with pytest.raises(AppError) as exc:
                    await EndpointService(session, defaults).create(
                        tenant, Actor.session(), "x", DEST, None, None, dedupe=settings
                    )
            assert (exc.value.status_code, exc.value.code) == (422, "INVALID_ENDPOINT_SETTINGS")
    finally:
        await engine.dispose()


@contextmanager
def _uncommitted_event(database_url: str, endpoint_id: str, key: str) -> Iterator[Connection]:
    """Another capture's transaction that has inserted ``key`` and not yet finished."""
    engine = create_migration_engine(database_url)
    try:
        with engine.connect() as conn:
            conn.execute(
                text(
                    "INSERT INTO webhook_events (id, user_id, endpoint_id, method, query_string, "
                    "headers, body, dedupe_key, dedupe_outcome, status, received_at, created_at) "
                    "SELECT :id, user_id, id, 'POST', '', '[]', '', :key, 'keyed', 'pending', "
                    "now(), now() FROM webhook_endpoints WHERE id = :endpoint"
                ),
                {"id": uuid.uuid4(), "key": key, "endpoint": endpoint_id},
            )
            yield conn
    finally:
        engine.dispose()


async def _wait_until_blocked_by(database_url: str, blocker: Connection) -> None:
    blocker_pid = blocker.execute(text("SELECT pg_backend_pid()")).scalar_one()
    engine = create_migration_engine(database_url)
    try:
        deadline = asyncio.get_running_loop().time() + WAIT_DEADLINE_SECONDS
        while asyncio.get_running_loop().time() < deadline:
            with engine.connect() as conn:
                waiting = conn.execute(
                    text(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE :pid = ANY(pg_blocking_pids(pid))"
                    ),
                    {"pid": blocker_pid},
                ).scalar_one()
            if waiting:
                return
            await asyncio.sleep(0.02)
    finally:
        engine.dispose()
    raise AssertionError("capture never waited for the conflicting insert")


async def test_capture_racing_an_uncommitted_duplicate_returns_the_committed_original(
    owner: httpx.AsyncClient, sender: httpx.AsyncClient, clean_database: str
) -> None:
    endpoint = await _endpoint(owner, dedupe_strategy="github")
    with _uncommitted_event(clean_database, endpoint["id"], "github:d-1") as first:
        capture = asyncio.create_task(_capture(sender, endpoint, x_github_delivery="d-1"))
        await _wait_until_blocked_by(clean_database, first)
        assert not capture.done()
        original = first.execute(text("SELECT id FROM webhook_events")).scalar_one()
        first.commit()
        response = await capture

    assert response.status_code == 200
    assert response.json()["data"] == {"event_id": str(original), "duplicate": True}
    assert len(_events(clean_database)) == 1


async def test_capture_racing_a_rolled_back_duplicate_stores_its_own_event(
    owner: httpx.AsyncClient, sender: httpx.AsyncClient, clean_database: str
) -> None:
    endpoint = await _endpoint(owner, dedupe_strategy="github")
    with _uncommitted_event(clean_database, endpoint["id"], "github:d-1") as first:
        capture = asyncio.create_task(_capture(sender, endpoint, x_github_delivery="d-1"))
        await _wait_until_blocked_by(clean_database, first)
        first.rollback()
        response = await capture

    assert response.status_code == 202
    rows = _events(clean_database)
    assert [(str(r.id), r.dedupe_key, r.outbox) for r in rows] == [
        (response.json()["data"]["event_id"], "github:d-1", 1)
    ]


async def test_capture_stuck_behind_a_duplicate_asks_the_sender_to_retry(
    owner: httpx.AsyncClient,
    sender: httpx.AsyncClient,
    clean_database: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ingestion_service, "CAPTURE_LOCK_TIMEOUT_MS", 300)
    endpoint = await _endpoint(owner, dedupe_strategy="github")
    with _uncommitted_event(clean_database, endpoint["id"], "github:d-1") as first:
        response = await _capture(sender, endpoint, x_github_delivery="d-1")
        first.rollback()

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "ENDPOINT_BUSY"
    assert response.headers["retry-after"] == "5"
    assert _events(clean_database) == []


async def test_switching_away_from_a_custom_header_clears_and_audits_it(
    owner: httpx.AsyncClient, clean_database: str
) -> None:
    endpoint = await _endpoint(owner, dedupe_strategy="header", dedupe_header="X-Id")
    assert endpoint["dedupe_header"] == "x-id"
    path = f"/api/v1/endpoints/{endpoint['id']}"

    same = await owner.patch(path, json={"dedupe_strategy": "header", "dedupe_header": "X-ID"})
    assert same.json()["data"]["updated_at"] == endpoint["updated_at"]
    for unsuitable in ("Stripe-Signature", "x-hub-signature-256", "content-type", "user-agent"):
        response = await owner.patch(
            path, json={"dedupe_strategy": "header", "dedupe_header": unsuitable}
        )
        assert response.status_code == 422, unsuitable
    cleared = await owner.patch(path, json={"dedupe_strategy": "github"})
    assert (cleared.json()["data"]["dedupe_strategy"], cleared.json()["data"]["dedupe_header"]) == (
        "github",
        None,
    )

    engine = create_migration_engine(clean_database)
    try:
        with engine.connect() as conn:
            stored = conn.execute(
                text("SELECT dedupe_header FROM webhook_endpoints WHERE id = :id"),
                {"id": endpoint["id"]},
            ).scalar_one()
            details = [
                row[0]
                for row in conn.execute(
                    text(
                        "SELECT details FROM audit_logs WHERE action NOT LIKE 'session.%'"
                        " ORDER BY created_at, action"
                    )
                )
            ]
    finally:
        engine.dispose()
    assert stored is None
    assert details[1:] == [
        {
            "changes": {
                "dedupe_strategy": {"old": "header", "new": "github"},
                "dedupe_header": {"old": "x-id", "new": None},
            }
        }
    ]


async def test_repository_refuses_events_of_another_tenant(clean_database: str) -> None:
    engine = create_async_db_engine(Settings(app_env=AppEnv.TEST, database_url=clean_database))
    factory = create_async_session_factory(engine)
    try:
        async with factory() as session:
            repo = EventRepository(session, TenantContext(uuid.uuid4()))
            foreign = WebhookEvent(id=uuid.uuid4(), user_id=uuid.uuid4())
            with pytest.raises(TenantMismatchError):
                await repo.insert_unless_duplicate(foreign)
    finally:
        await engine.dispose()
