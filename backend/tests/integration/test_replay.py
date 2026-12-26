"""Replaying finished events: API, history, queueing and delivery (T034, ADR-031)."""

import asyncio
import ssl
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.common.config import AppEnv, Settings
from app.db.engine import create_sync_db_engine
from app.main import create_app
from app.modules.delivery.claims import ClaimRefusal, DeliveryClaim, DeliveryClaimer
from app.modules.delivery.forwarding import AttemptResult
from app.modules.delivery.recovery import StalledEventRequeuer
from app.modules.delivery.transport import OutboundTransport
from app.modules.outbox.claims import OutboxClaimer
from app.workers.delivery import DeliveryProcessor
from app.workers.sweeper import RESEND_AFTER, RESEND_MAX
from tests.tls_receiver import RECEIVER_HOST, make_certificate, running_receiver

pytestmark = pytest.mark.integration

ORIGIN = "http://localhost:8080"
PASSWORD = "correct horse battery staple"
LEASE = timedelta(seconds=60)
DELIVERED = AttemptResult(duration_ms=5, http_status_code=200)
FAILED = AttemptResult(duration_ms=5, error_type="http_status", http_status_code=503)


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


@pytest.fixture
def sessions(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


@dataclass(frozen=True)
class Captured:
    owner: httpx.AsyncClient
    endpoint_url: str
    event_id: uuid.UUID

    async def replay(self) -> httpx.Response:
        return await self.owner.post(_replay_url(self.event_id))


@asynccontextmanager
async def _owner(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers={"Origin": ORIGIN}
    ) as client:
        creds = {"email": "a@example.com", "password": PASSWORD}
        assert (await client.post("/api/v1/auth/register", json=creds)).status_code == 201
        assert (await client.post("/api/v1/auth/login", json=creds)).status_code == 200
        yield client


@pytest.fixture
async def captured(app: FastAPI) -> AsyncIterator[Captured]:
    async with _owner(app) as owner:
        body = {"name": "E", "destination_url": f"https://{RECEIVER_HOST}/h"}
        created = await owner.post("/api/v1/endpoints", json=body)
        assert created.status_code == 201, created.text
        endpoint = created.json()["data"]
        response = await owner.post(
            f"/webhooks/in/{endpoint['capture_token']}",
            content=b'{"n":1}',
            headers={"X-WebhookGuard-Generation": "forged"},
        )
        yield Captured(
            owner=owner,
            endpoint_url=f"/api/v1/endpoints/{endpoint['id']}",
            event_id=uuid.UUID(response.json()["data"]["event_id"]),
        )


def _replay_url(event_id: uuid.UUID) -> str:
    return f"/api/v1/events/{event_id}/replay"


def _claim(sessions: sessionmaker[Session], event_id: uuid.UUID) -> DeliveryClaim | ClaimRefusal:
    with sessions() as session:
        claim = DeliveryClaimer(session).claim(
            event_id, uuid.uuid4(), LEASE, tenant_limit=1, host_limit=1
        )
        session.commit()
    return claim


def _attempt(
    sessions: sessionmaker[Session],
    event_id: uuid.UUID,
    result: AttemptResult,
    retry_delay: timedelta | None = None,
) -> DeliveryClaim:
    """One real delivery attempt, without the network."""
    claim = _claim(sessions, event_id)
    assert isinstance(claim, DeliveryClaim)
    with sessions() as session:
        assert DeliveryClaimer(session).settle(claim, result, retry_delay) is not None
        session.commit()
    return claim


def _rows(engine: Engine, sql: str) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        return [dict(row._mapping) for row in conn.execute(text(sql))]


def _execute(engine: Engine, sql: str) -> None:
    with engine.begin() as conn:
        conn.execute(text(sql))


def _state(engine: Engine) -> dict[str, Any]:
    """Everything a refused replay must leave alone."""
    return {
        "events": _rows(engine, "SELECT * FROM webhook_events"),
        "outbox": _rows(engine, "SELECT * FROM outbox"),
        "attempts": _rows(engine, "SELECT * FROM delivery_attempts"),
        "audit": _rows(engine, "SELECT * FROM audit_logs"),
    }


# --- what a replay does ----------------------------------------------------------------------


@pytest.mark.parametrize(("result", "status"), [(DELIVERED, "delivered"), (FAILED, "dead")])
async def test_replay_starts_a_new_generation(
    captured: Captured,
    engine: Engine,
    sessions: sessionmaker[Session],
    result: AttemptResult,
    status: str,
) -> None:
    _attempt(sessions, captured.event_id, result)
    [before] = _rows(engine, "SELECT * FROM webhook_events")
    assert before["status"] == status

    response = await captured.replay()

    assert response.status_code == 202, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "success": True,
        "data": {"id": str(captured.event_id), "status": "pending", "generation": 2},
    }
    [after] = _rows(engine, "SELECT * FROM webhook_events")
    changed = {
        "status": "pending",
        "current_generation": 2,
        "attempt_count": 0,
        "delivered_at": None,
        "last_error": None,
    }
    assert after == before | changed  # the captured request above all


async def test_replay_keeps_the_history_and_counts_attempts_from_one(
    captured: Captured, engine: Engine, sessions: sessionmaker[Session]
) -> None:
    _attempt(sessions, captured.event_id, FAILED, retry_delay=timedelta(0))
    _attempt(sessions, captured.event_id, FAILED)
    history = _rows(engine, "SELECT * FROM delivery_attempts ORDER BY attempt_number")

    assert (await captured.replay()).status_code == 202
    assert _rows(engine, "SELECT * FROM delivery_attempts ORDER BY attempt_number") == history
    claim = _attempt(sessions, captured.event_id, DELIVERED)

    assert (claim.generation, claim.attempt_number) == (2, 1)
    attempts = _rows(
        engine,
        "SELECT generation, attempt_number, status FROM delivery_attempts"
        " ORDER BY generation, attempt_number",
    )
    assert [tuple(a.values()) for a in attempts] == [
        (1, 1, "failed"),
        (1, 2, "failed"),
        (2, 1, "succeeded"),
    ]


async def test_an_event_can_be_replayed_again(
    captured: Captured, sessions: sessionmaker[Session]
) -> None:
    generations = []
    for _ in range(2):
        _attempt(sessions, captured.event_id, DELIVERED)
        generations.append((await captured.replay()).json()["data"]["generation"])

    assert generations == [2, 3]


async def test_replay_is_queued_once_and_due_now(
    captured: Captured, engine: Engine, sessions: sessionmaker[Session]
) -> None:
    _execute(engine, "UPDATE outbox SET published_at = created_at")
    _attempt(sessions, captured.event_id, DELIVERED)
    [old] = _rows(engine, "SELECT id FROM outbox")

    await captured.replay()

    [record] = _rows(
        engine,
        "SELECT o.id, o.event_id, o.published_at, o.available_at <= now() AS due,"
        " o.user_id = e.user_id AS owned FROM outbox o JOIN webhook_events e ON e.id = o.event_id",
    )
    assert record.pop("id") != old["id"]
    assert record == {
        "event_id": captured.event_id,
        "published_at": None,
        "due": True,
        "owned": True,
    }


async def test_replay_leaves_other_events_queued(
    captured: Captured, engine: Engine, sessions: sessionmaker[Session]
) -> None:
    rotated = await captured.owner.post(f"{captured.endpoint_url}/rotate-token")
    token = rotated.json()["data"]["capture_token"]
    other = await captured.owner.post(f"/webhooks/in/{token}", content=b"{}")
    _attempt(sessions, captured.event_id, DELIVERED)

    assert (await captured.replay()).status_code == 202

    queued = {row["event_id"] for row in _rows(engine, "SELECT event_id FROM outbox")}
    assert queued == {captured.event_id, uuid.UUID(other.json()["data"]["event_id"])}


async def test_lost_replay_message_is_sent_again_after_the_first_interval(
    captured: Captured, engine: Engine, sessions: sessionmaker[Session]
) -> None:
    """Messages of earlier generations must not lengthen the sweeper's wait (ADR-027)."""
    for _ in range(5):
        _execute(
            engine,
            "INSERT INTO outbox (id, user_id, event_id)"
            " SELECT gen_random_uuid(), user_id, id FROM webhook_events",
        )
    _execute(engine, "UPDATE outbox SET published_at = greatest(now(), created_at)")
    _attempt(sessions, captured.event_id, FAILED)
    await captured.replay()
    ago = RESEND_AFTER.total_seconds() + 30
    _execute(
        engine,
        f"UPDATE outbox SET created_at = now() - interval '{ago} seconds',"  # noqa: S608
        f" published_at = now() - interval '{ago} seconds'",
    )

    with sessions() as session:
        assert StalledEventRequeuer(session).requeue(10, RESEND_AFTER, RESEND_MAX) == 1


async def test_dispatcher_survives_its_record_being_replaced(
    captured: Captured, engine: Engine, sessions: sessionmaker[Session]
) -> None:
    """The dispatcher holds the old record while a duplicate message delivers the event."""
    token = uuid.uuid4()
    with sessions() as session:
        [held] = OutboxClaimer(session).claim(token, 10, LEASE, 1)
        session.commit()
    _attempt(sessions, captured.event_id, DELIVERED)

    assert (await captured.replay()).status_code == 202

    with sessions() as session:
        assert OutboxClaimer(session).mark_published(token, held.id) is False
        session.commit()
    [record] = _rows(engine, "SELECT published_at FROM outbox")
    assert record["published_at"] is None


async def test_worker_of_the_old_generation_changes_nothing(
    captured: Captured, engine: Engine, sessions: sessionmaker[Session]
) -> None:
    old = _attempt(sessions, captured.event_id, DELIVERED)
    assert (await captured.replay()).status_code == 202
    assert isinstance(_claim(sessions, captured.event_id), DeliveryClaim)  # a new worker's
    before = _state(engine)

    with sessions() as session:
        assert DeliveryClaimer(session).settle(old, FAILED, None) is None
        assert DeliveryClaimer(session).release(old, "timeout", timedelta(0)) is False
        session.commit()

    assert _state(engine) == before


async def test_replay_is_audited(
    captured: Captured, engine: Engine, sessions: sessionmaker[Session]
) -> None:
    _attempt(sessions, captured.event_id, FAILED)
    key = (await captured.owner.post("/api/v1/api-keys", json={"name": "k"})).json()["data"]["key"]
    async with httpx.AsyncClient(
        transport=captured.owner._transport,
        base_url=ORIGIN,
        headers={"Authorization": f"Bearer {key}"},
    ) as script:
        assert (await script.post(_replay_url(captured.event_id))).status_code == 202

    [record] = _rows(
        engine,
        "SELECT resource_type, resource_id, actor_type, details FROM audit_logs"
        " WHERE action = 'event.replayed'",
    )
    assert record == {
        "resource_type": "event",
        "resource_id": captured.event_id,
        "actor_type": "api_key",
        "details": {"generation": 2, "previous_status": "dead"},
    }


# --- refusals --------------------------------------------------------------------------------


def _pending(_: sessionmaker[Session], __: uuid.UUID) -> None:
    pass


def _processing(sessions: sessionmaker[Session], event_id: uuid.UUID) -> None:
    assert isinstance(_claim(sessions, event_id), DeliveryClaim)


def _retry_scheduled(sessions: sessionmaker[Session], event_id: uuid.UUID) -> None:
    _attempt(sessions, event_id, FAILED, retry_delay=timedelta(hours=1))


@pytest.mark.parametrize("prepare", [_pending, _processing, _retry_scheduled])
async def test_unfinished_event_is_refused(
    captured: Captured,
    engine: Engine,
    sessions: sessionmaker[Session],
    prepare: Callable[[sessionmaker[Session], uuid.UUID], None],
) -> None:
    prepare(sessions, captured.event_id)
    before = _state(engine)

    response = await captured.replay()

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "EVENT_IN_PROGRESS"
    assert _state(engine) == before


@pytest.mark.parametrize("cancelled", [False, True])
async def test_event_of_a_deleted_endpoint_is_refused(
    captured: Captured, engine: Engine, sessions: sessionmaker[Session], cancelled: bool
) -> None:
    if not cancelled:
        _attempt(sessions, captured.event_id, DELIVERED)
    assert (await captured.owner.delete(captured.endpoint_url)).status_code == 200
    if cancelled:
        assert _claim(sessions, captured.event_id) is ClaimRefusal.CANCELLED
    before = _state(engine)

    response = await captured.replay()

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ENDPOINT_DELETED"
    assert _state(engine) == before


def _waiting_for_lock(engine: Engine) -> int:
    [row] = _rows(
        engine,
        "SELECT count(*) AS n FROM pg_stat_activity"
        " WHERE datname = current_database() AND wait_event_type = 'Lock'",
    )
    return int(row["n"])


async def test_simultaneous_replays_start_one_generation(
    captured: Captured, engine: Engine, sessions: sessionmaker[Session]
) -> None:
    _attempt(sessions, captured.event_id, DELIVERED)

    with engine.connect() as holder:  # until all of them wait for the event's row lock
        holder.execute(text("SELECT id FROM webhook_events FOR UPDATE"))
        replays = [asyncio.create_task(captured.replay()) for _ in range(4)]
        async with asyncio.timeout(10):
            while _waiting_for_lock(engine) < len(replays):  # noqa: ASYNC110 - polls the database
                await asyncio.sleep(0.02)
        holder.rollback()
    responses = await asyncio.gather(*replays)

    assert sorted(r.status_code for r in responses) == [202, 409, 409, 409]
    [event] = _rows(engine, "SELECT current_generation FROM webhook_events")
    assert event["current_generation"] == 2
    assert len(_rows(engine, "SELECT id FROM outbox")) == 1


# --- delivery --------------------------------------------------------------------------------


async def test_paused_endpoint_holds_the_replay_until_resumed(
    captured: Captured, sessions: sessionmaker[Session]
) -> None:
    _attempt(sessions, captured.event_id, DELIVERED)
    await captured.owner.post(f"{captured.endpoint_url}/pause")

    assert (await captured.replay()).status_code == 202
    assert _claim(sessions, captured.event_id) is ClaimRefusal.PAUSED

    await captured.owner.post(f"{captured.endpoint_url}/resume")
    assert isinstance(_claim(sessions, captured.event_id), DeliveryClaim)


async def test_replay_sends_the_same_request_to_the_current_url(
    captured: Captured,
    engine: Engine,
    sessions: sessionmaker[Session],
    tmp_path: Path,
) -> None:
    certificate = make_certificate(tmp_path)
    context = ssl.create_default_context(cafile=str(certificate[0]))
    with running_receiver(*certificate) as receiver:
        receiver.respond = lambda conn: conn.sendall(
            b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"
        )
        process = DeliveryProcessor(
            sessions,
            OutboundTransport(receiver.proxy_url, ssl_context=context),
            tenant_limit=1,
            host_limit=1,
        )
        for path in ("old", "new"):
            _execute(
                engine,
                f"UPDATE webhook_endpoints SET destination_url = 'https://{RECEIVER_HOST}/{path}'",  # noqa: S608
            )
            await asyncio.to_thread(process, captured.event_id)
            if path == "old":
                assert (await captured.replay()).status_code == 202

    (first, first_body), (second, second_body) = receiver.requests
    assert first.startswith(b"POST /old ") and second.startswith(b"POST /new ")
    assert first_body == second_body == b'{"n":1}'
    for head, generation in ((first, 1), (second, 2)):
        lines = head.lower().split(b"\r\n")
        assert f"x-webhookguard-event-id: {captured.event_id}".encode() in lines
        assert f"x-webhookguard-generation: {generation}".encode() in lines
        assert b"x-webhookguard-attempt: 1" in lines
        assert b"forged" not in head
