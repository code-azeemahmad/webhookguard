"""Failures injected into the running parts (T036; scenarios of docs/testing.md).

The failures are real: PostgreSQL ends connections in the middle of a transaction, and a worker
process is killed. Only waiting is skipped, by moving due times in the database. The last test
runs everything in one process, so there a worker "dies" by an exception. Failures of the broker,
the dispatcher and the sweeper have their own tests (see docs/testing.md).
"""

import multiprocessing
import queue
import random
import signal
import ssl
import threading
import time
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import Connection, Engine, event, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.common.config import AppEnv, Settings
from app.db.engine import create_migration_engine, create_sync_db_engine
from app.main import create_app
from app.modules.delivery.recovery import StalledEventRequeuer
from app.modules.delivery.transport import OutboundResponse, OutboundTransport
from app.workers.delivery import DeliveryProcessor
from app.workers.dispatcher import OutboxDispatcher
from tests.integration.seeding import seed_captures
from tests.tls_receiver import (
    OK_RESPONSE,
    RECEIVER_HOST,
    TlsReceiver,
    make_certificate,
    running_receiver,
)

pytestmark = pytest.mark.integration

ORIGIN = "http://localhost:8080"
NO_LIMIT = 100
WAIT_SECONDS = 20
CHILD_START_SECONDS = 90  # a new interpreter imports the application: slow on a busy machine


def _settings(database_url: str) -> Settings:
    return Settings(app_env=AppEnv.TEST, database_url=database_url, db_pool_size=20)


@pytest.fixture
def engine(clean_database: str) -> Iterator[Engine]:
    """For the code under test: its connections are the ones that get cut."""
    sync_engine = create_sync_db_engine(_settings(clean_database))
    yield sync_engine
    sync_engine.dispose()


@pytest.fixture
def admin(clean_database: str) -> Iterator[Engine]:
    """For looking at the outcome and for cutting connections."""
    admin_engine = create_migration_engine(clean_database)
    yield admin_engine
    admin_engine.dispose()


@pytest.fixture
def sessions(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
def event_id(admin: Engine, clean_database: str) -> uuid.UUID:
    [seeded] = seed_captures(clean_database, 1)
    _execute(admin, f"UPDATE webhook_endpoints SET destination_url = 'https://{RECEIVER_HOST}/h'")  # noqa: S608
    return seeded


@pytest.fixture(scope="module")
def certificate(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    return make_certificate(tmp_path_factory.mktemp("tls"))


@pytest.fixture
def receiver(certificate: tuple[Path, Path]) -> Iterator[TlsReceiver]:
    with running_receiver(*certificate) as running:
        yield running


def _processor(sessions: sessionmaker[Session], proxy_url: str, ca_file: Path) -> DeliveryProcessor:
    context = ssl.create_default_context(cafile=str(ca_file))
    transport = OutboundTransport(proxy_url, ssl_context=context)
    return DeliveryProcessor(sessions, transport, tenant_limit=NO_LIMIT, host_limit=NO_LIMIT)


@pytest.fixture
def process(
    sessions: sessionmaker[Session], receiver: TlsReceiver, certificate: tuple[Path, Path]
) -> DeliveryProcessor:
    return _processor(sessions, receiver.proxy_url, certificate[0])


def _execute(engine: Engine, sql: str) -> None:
    with engine.begin() as conn:
        conn.execute(text(sql))


def _rows(engine: Engine, sql: str) -> list[tuple[Any, ...]]:
    with engine.connect() as conn:
        return [tuple(row) for row in conn.execute(text(sql))]


def _event(admin: Engine) -> tuple[Any, ...]:
    [row] = _rows(admin, "SELECT status, attempt_count, last_error FROM webhook_events")
    return row


def _attempts(admin: Engine) -> list[tuple[Any, ...]]:
    return _rows(
        admin, "SELECT attempt_number, status FROM delivery_attempts ORDER BY attempt_number"
    )


def _cut_at_commit(engine: Engine, admin: Engine, when: Callable[[int], bool]) -> None:
    """PostgreSQL ends the connection just before its n-th commit (from 1) if ``when(n)``."""
    lock = threading.Lock()
    commits = 0

    def cut(conn: Connection) -> None:
        nonlocal commits
        with lock:
            commits += 1
            number = commits
        if not when(number):
            return
        pid = conn.exec_driver_sql("SELECT pg_backend_pid()").scalar_one()
        with admin.connect() as killer:
            gone = killer.execute(text("SELECT pg_terminate_backend(:pid, 5000)"), {"pid": pid})
            assert gone.scalar_one() is True

    event.listen(engine, "commit", cut)


# --- the destination (scenarios 1 and 2; 3 is in test_delivery.py) ----------------------------


@pytest.mark.parametrize("failure", ["connection", "timeout"])
def test_destination_outage_is_survived(
    admin: Engine,
    process: DeliveryProcessor,
    receiver: TlsReceiver,
    event_id: uuid.UUID,
    failure: str,
) -> None:
    if failure == "connection":
        receiver.connect_reply = b"HTTP/1.1 502 Bad Gateway\r\n\r\n"  # as Smokescreen says it
    else:
        _execute(admin, "UPDATE webhook_endpoints SET timeout_seconds = 1")
        receiver.respond = lambda _: cast(None, receiver.stopped.wait(WAIT_SECONDS))

    process(event_id)

    assert _event(admin) == ("retry_scheduled", 1, failure)
    assert _attempts(admin) == [(1, "failed")]

    receiver.connect_reply = b"HTTP/1.1 200 OK\r\n\r\n"
    receiver.respond = lambda conn: conn.sendall(OK_RESPONSE)
    _execute(admin, "UPDATE webhook_endpoints SET timeout_seconds = 10")
    _execute(admin, "UPDATE webhook_events SET next_attempt_at = now()")
    process(event_id)

    assert _event(admin) == ("delivered", 2, None)
    assert _attempts(admin) == [(1, "failed"), (2, "succeeded")]


# --- the worker (scenarios 6 and 7) -----------------------------------------------------------


def _deliver_in_child(database_url: str, proxy_url: str, ca_file: Path, target: uuid.UUID) -> None:
    child_engine = create_sync_db_engine(_settings(database_url))
    _processor(sessionmaker(child_engine), proxy_url, ca_file)(target)


def test_worker_killed_after_the_destination_got_the_request(
    clean_database: str,
    admin: Engine,
    sessions: sessionmaker[Session],
    process: DeliveryProcessor,
    receiver: TlsReceiver,
    certificate: tuple[Path, Path],
    event_id: uuid.UUID,
    tmp_path: Path,
) -> None:
    """The destination handled the request, but nobody recorded that: it is sent again."""
    receiver.respond = lambda _: cast(None, receiver.stopped.wait(WAIT_SECONDS))
    worker = multiprocessing.get_context("spawn").Process(
        target=_deliver_in_child,
        args=(clean_database, receiver.proxy_url, certificate[0], event_id),
        daemon=True,
    )
    worker.start()
    try:
        deadline = time.monotonic() + CHILD_START_SECONDS
        while not receiver.requests:
            assert worker.is_alive(), f"the worker ended by itself: {worker.exitcode}"
            assert time.monotonic() < deadline, "the worker sent nothing"
            time.sleep(0.02)
    finally:
        worker.kill()
        worker.join(WAIT_SECONDS)
    assert worker.exitcode == -signal.SIGKILL
    receiver.respond = lambda conn: conn.sendall(OK_RESPONSE)
    assert _event(admin) == ("processing", 1, None)

    process(event_id)  # Celery redelivers the message at once: the lease still holds
    assert len(receiver.requests) == 1

    _execute(admin, "UPDATE outbox SET published_at = created_at")
    _execute(admin, "UPDATE webhook_events SET lease_expires_at = now()")
    with sessions() as session:
        # The message that led to the crash was sent before the lease ran out: it is used up.
        assert StalledEventRequeuer(session).requeue(10, timedelta(0), timedelta(0)) == 1
        session.commit()
    dispatcher = OutboxDispatcher(
        sessions, process, tenant_limit=NO_LIMIT, heartbeat_path=tmp_path / "heartbeat"
    )
    assert dispatcher.dispatch_once().published == 1

    assert _event(admin) == ("delivered", 2, None)
    assert _attempts(admin) == [(1, "lost"), (2, "succeeded")]
    # The destination can recognise the repetition.
    (first, first_body), (second, second_body) = receiver.requests
    same_event = f"x-webhookguard-event-id: {event_id}".encode()
    assert same_event in first.lower() and same_event in second.lower()
    assert first_body == second_body


def test_same_message_in_many_workers_sends_one_request(
    admin: Engine, process: DeliveryProcessor, receiver: TlsReceiver, event_id: uuid.UUID
) -> None:
    workers = 8
    barrier = threading.Barrier(workers)

    def deliver(_: int) -> None:
        barrier.wait(WAIT_SECONDS)
        process(event_id)

    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(deliver, range(workers)))

    assert len(receiver.requests) == 1
    assert _event(admin) == ("delivered", 1, None)
    assert _attempts(admin) == [(1, "succeeded")]


# --- PostgreSQL (scenario 9) ------------------------------------------------------------------


@pytest.fixture
async def app(clean_database: str, redis_url: str) -> AsyncIterator[FastAPI]:
    settings = Settings(
        app_env=AppEnv.TEST,
        database_url=clean_database,
        redis_url=redis_url,
        public_base_url=ORIGIN,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        yield app


@pytest.mark.parametrize("cut", [1, 2])
async def test_capture_is_acknowledged_only_if_event_and_outbox_record_are_saved(
    app: FastAPI, admin: Engine, cut: int
) -> None:
    """Whichever commit fails: were the two saved separately, one would be left alone."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url=ORIGIN, headers={"Origin": ORIGIN}
    ) as client:
        creds = {"email": "a@example.com", "password": "correct horse battery staple"}
        await client.post("/api/v1/auth/register", json=creds)
        await client.post("/api/v1/auth/login", json=creds)
        body = {"name": "E", "destination_url": "https://receiver.example.com/h"}
        created = await client.post("/api/v1/endpoints", json=body)
        url = f"/webhooks/in/{created.json()['data']['capture_token']}"
        _cut_at_commit(app.state.db_engine.sync_engine, admin, lambda number: number == cut)

        acknowledged = 0
        for _ in range(3):  # a provider sends again what was not acknowledged
            response = await client.post(url, content=b"{}")
            assert response.status_code == 202 or response.status_code >= 500
            acknowledged += response.status_code == 202
            assert len(_rows(admin, "SELECT id FROM webhook_events")) == acknowledged
            assert len(_rows(admin, "SELECT id FROM outbox")) == acknowledged

    assert acknowledged == 2


def test_nothing_is_sent_if_the_claim_is_not_saved(
    engine: Engine,
    admin: Engine,
    process: DeliveryProcessor,
    receiver: TlsReceiver,
    event_id: uuid.UUID,
) -> None:
    _cut_at_commit(engine, admin, lambda number: number == 1)

    process(event_id)

    assert receiver.connects == []
    assert _event(admin) == ("pending", 0, None)
    assert _attempts(admin) == []

    process(event_id)
    assert _event(admin) == ("delivered", 1, None)


def test_outcome_is_saved_after_a_lost_connection_without_sending_again(
    engine: Engine,
    admin: Engine,
    process: DeliveryProcessor,
    receiver: TlsReceiver,
    event_id: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.workers.delivery.SETTLE_RETRY_SECONDS", (0.01, 0.01))
    _cut_at_commit(engine, admin, lambda number: number in (2, 3))  # 1 is the claim

    process(event_id)

    assert len(receiver.requests) == 1
    assert _event(admin) == ("delivered", 1, None)
    assert _attempts(admin) == [(1, "succeeded")]


def test_outcome_that_cannot_be_saved_leads_to_a_second_delivery(
    engine: Engine,
    admin: Engine,
    process: DeliveryProcessor,
    receiver: TlsReceiver,
    event_id: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """At-least-once: a repeated delivery is accepted, a lost one is not."""
    monkeypatch.setattr("app.workers.delivery.SETTLE_RETRY_SECONDS", (0.01, 0.01))
    _cut_at_commit(engine, admin, lambda number: number in (2, 3, 4))

    process(event_id)
    assert _event(admin) == ("processing", 1, None)

    _execute(admin, "UPDATE webhook_events SET lease_expires_at = now()")
    process(event_id)

    assert len(receiver.requests) == 2
    assert _event(admin) == ("delivered", 2, None)
    assert _attempts(admin) == [(1, "lost"), (2, "succeeded")]


# --- everything at once -----------------------------------------------------------------------


class _WorkerKilled(Exception):
    """Ends a delivery between the destination's answer and recording it."""


class _FlakyDestination:
    """Stands in for the transport: answers 500, or the worker dies after the answer."""

    def __init__(self, rng: random.Random) -> None:
        self._rng = rng
        self._lock = threading.Lock()
        self.sent: Counter[tuple[str, int]] = Counter()  # (event ID, attempt number)
        self.accepted: Counter[str] = Counter()
        self.kills = 0

    def send(
        self, _url: str, headers: Any, _body: bytes, _timeout: float, _query: str = ""
    ) -> OutboundResponse:
        sent = dict(headers)
        target = sent["X-WebhookGuard-Event-Id"]
        time.sleep(0.01)
        status = 500 if self._rng.random() < 0.3 else 200
        killed = self._rng.random() < 0.15
        with self._lock:
            killed = killed or not self.kills  # at least once
            self.sent[target, int(sent["X-WebhookGuard-Attempt"])] += 1
            self.accepted[target] += status == 200
            self.kills += killed
        if killed:
            raise _WorkerKilled
        return OutboundResponse(status, b"", truncated=False)


def test_every_event_is_delivered_despite_random_failures(
    clean_database: str,
    engine: Engine,
    admin: Engine,
    sessions: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Two dispatchers, two sweepers and four workers, while messages get lost or doubled,
    destinations fail, workers die and connections drop. Waits are shortened, nothing else."""
    rng = random.Random(36)  # noqa: S311 - not for security
    monkeypatch.setattr("app.workers.delivery.DELIVERY_LEASE", timedelta(seconds=2))
    monkeypatch.setattr("app.workers.delivery.SETTLE_RETRY_SECONDS", (0.05,))
    monkeypatch.setattr("app.workers.delivery.retry_delay", lambda *_: timedelta(seconds=0.1))
    monkeypatch.setattr("app.modules.outbox.claims.QUEUED_FOR", timedelta(seconds=1))
    events = {str(e) for _ in range(2) for e in seed_captures(clean_database, 12)}
    _execute(admin, "UPDATE webhook_endpoints SET max_attempts = 20")
    faults: Counter[str] = Counter()

    def drop_connection(number: int) -> bool:
        drop = number == 5 or rng.random() < 0.04
        faults["connection"] += drop
        return drop

    _cut_at_commit(engine, admin, drop_connection)
    messages: queue.Queue[uuid.UUID] = queue.Queue()

    def publish(target: uuid.UUID) -> None:
        fate = "lost" if not faults["lost"] else "doubled" if not faults["doubled"] else None
        fate = fate or rng.choices(["lost", "doubled", "sent"], [15, 20, 65])[0]
        faults[fate] += 1
        for _ in range({"lost": 0, "doubled": 2, "sent": 1}[fate]):
            messages.put(target)

    destination = _FlakyDestination(rng)
    limit = 3
    process = DeliveryProcessor(
        sessions, cast(OutboundTransport, destination), tenant_limit=limit, host_limit=NO_LIMIT
    )
    dispatcher = OutboxDispatcher(
        sessions,
        publish,
        tenant_limit=limit,
        lease=timedelta(seconds=1),
        heartbeat_path=tmp_path / "heartbeat",
    )

    def work() -> None:
        try:
            process(messages.get(timeout=0.05))
        except (queue.Empty, _WorkerKilled):
            pass

    def dispatch() -> None:
        dispatcher.dispatch_once()
        time.sleep(0.05)

    def sweep() -> None:
        with sessions() as session:
            StalledEventRequeuer(session).requeue(50, timedelta(seconds=1), timedelta(seconds=2))
            session.commit()
        time.sleep(0.1)

    stop = threading.Event()

    def repeat(step: Callable[[], None]) -> None:
        while not stop.is_set():
            try:
                step()
            except SQLAlchemyError:
                pass  # the real processes log it and go on

    def undelivered() -> int:
        [(count,)] = _rows(admin, "SELECT count(*) FROM webhook_events WHERE status <> 'delivered'")
        return int(count)

    with ThreadPoolExecutor(8) as pool:
        running = [pool.submit(repeat, s) for s in (*[work] * 4, *[dispatch] * 2, *[sweep] * 2)]
        try:
            deadline = time.monotonic() + 90
            while undelivered() and time.monotonic() < deadline:
                time.sleep(0.2)
        finally:
            stop.set()
    for part in running:
        part.result()  # nothing but the injected failures may have happened

    assert undelivered() == 0
    assert all(faults[kind] for kind in ("connection", "lost", "doubled")), faults
    assert destination.kills > 0
    # The destination accepted every event, and the history matches what it received.
    assert {target for target, count in destination.accepted.items() if count} == events
    history = _rows(
        admin,
        "SELECT e.id, e.attempt_count, array_agg(a.attempt_number ORDER BY a.attempt_number),"
        " array_agg(a.status ORDER BY a.attempt_number)"
        " FROM webhook_events e JOIN delivery_attempts a ON a.event_id = e.id GROUP BY e.id",
    )
    assert len(history) == len(events)
    for _target, attempt_count, numbers, statuses in history:
        assert numbers == list(range(1, attempt_count + 1))
        assert statuses[-1] == "succeeded" and statuses.count("succeeded") == 1
        assert "started" not in statuses
    recorded = {(str(target), number) for target, _, numbers, _ in history for number in numbers}
    assert destination.sent == Counter(recorded)  # each attempt was sent exactly once
