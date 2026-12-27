"""Outbox dispatcher: claims, leases, publish failures and crash recovery (T025, ADR-024)."""

import base64
import itertools
import json
import logging
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest
from prometheus_client import CollectorRegistry
from redis import Redis
from redis.exceptions import NoPermissionError
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.common.config import AppEnv, Settings
from app.db.engine import (
    create_sync_db_engine,
)
from app.modules.outbox.claims import ClaimedRecord, OutboxClaimer
from app.workers.celery_app import DELIVER_EVENT_TASK, DELIVERY_QUEUE, KEY_PREFIX, create_celery_app
from app.workers.dispatcher import DispatcherMetrics, OutboxDispatcher
from app.workers.publisher import enqueue_delivery
from tests.celery_harness import TaskRuns, embedded_worker
from tests.integration.seeding import seed_captures

pytestmark = pytest.mark.integration

LEASE = timedelta(seconds=60)
SHORT_LEASE = timedelta(seconds=1)
# Long enough that "nobody may claim it yet" cannot race the lease on a slow runner.
CRASH_LEASE = timedelta(seconds=3)
RUN_TIMEOUT_SECONDS = 20
NO_LIMIT = 1000  # the limit per tenant has its own tests: test_tenant_delivery_limit.py


class Crash(BaseException):
    """Stands in for the process dying: not caught by the dispatcher's error handling."""


# --- fixtures -------------------------------------------------------------------------------


@pytest.fixture
def engine(clean_database: str) -> Iterator[Engine]:
    sync_engine = create_sync_db_engine(Settings(app_env=AppEnv.TEST, database_url=clean_database))
    yield sync_engine
    sync_engine.dispose()


@pytest.fixture
def sessions(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
def seed(clean_database: str) -> Callable[[int], list[uuid.UUID]]:
    return lambda n: seed_captures(clean_database, n)


class RecordingPublisher:
    """Fake broker: records event IDs; can fail or crash on chosen calls (1-based)."""

    def __init__(self, fail_on: set[int] | None = None, crash_on: set[int] | None = None) -> None:
        self.published: list[uuid.UUID] = []
        self.calls = 0
        self.fail_on = fail_on or set()
        self.crash_on = crash_on or set()

    def __call__(self, event_id: uuid.UUID) -> None:
        self.calls += 1
        if self.calls in self.fail_on:
            raise ConnectionError("broker down")
        self.published.append(event_id)
        if self.calls in self.crash_on:
            raise Crash


def _rows(engine: Engine) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        result = conn.execute(
            text(
                "SELECT event_id, published_at, claim_token, publish_attempts,"
                " last_publish_error, available_at, created_at,"
                " extract(epoch FROM available_at - statement_timestamp()) AS due_in"
                " FROM outbox ORDER BY created_at, id"
            )
        )
        return [dict(row._mapping) for row in result]


def _dispatcher(
    sessions: sessionmaker[Session], publish: Callable[[uuid.UUID], None], **kwargs: Any
) -> OutboxDispatcher:
    return OutboxDispatcher(
        sessions, publish, rng=lambda: 0.5, **{"tenant_limit": NO_LIMIT, **kwargs}
    )


# --- claim, publish, mark ------------------------------------------------------------------


def test_publishes_due_records_oldest_first_and_marks_them(
    engine: Engine, sessions: sessionmaker[Session], seed: Callable[[int], list[uuid.UUID]]
) -> None:
    event_ids = seed(3)
    publisher = RecordingPublisher()

    result = _dispatcher(sessions, publisher).dispatch_once()

    assert (result.claimed, result.published, result.failed) == (3, 3, False)
    assert publisher.published == event_ids
    rows = _rows(engine)
    assert all(r["published_at"] is not None for r in rows)
    assert all(r["claim_token"] is None and r["publish_attempts"] == 0 for r in rows)
    assert all(r["published_at"] >= r["created_at"] for r in rows)
    # Nothing left to do: a second pass claims nothing and publishes nothing.
    assert _dispatcher(sessions, publisher).dispatch_once().claimed == 0
    assert len(publisher.published) == 3


def test_batch_size_limits_one_pass(
    sessions: sessionmaker[Session], seed: Callable[[int], list[uuid.UUID]]
) -> None:
    event_ids = seed(5)
    publisher = RecordingPublisher()
    dispatcher = _dispatcher(sessions, publisher, batch_size=2)

    assert dispatcher.dispatch_once().claimed == 2
    assert dispatcher.dispatch_once().claimed == 2
    assert dispatcher.dispatch_once().claimed == 1
    assert publisher.published == event_ids


def test_records_not_yet_available_are_not_claimed(
    engine: Engine, sessions: sessionmaker[Session], seed: Callable[[int], list[uuid.UUID]]
) -> None:
    seed(1)
    with engine.begin() as conn:
        conn.execute(text("UPDATE outbox SET available_at = now() + interval '1 hour'"))

    assert _dispatcher(sessions, RecordingPublisher()).dispatch_once().claimed == 0


def test_concurrent_claimers_wait_and_get_disjoint_records(
    sessions: sessionmaker[Session], seed: Callable[[int], list[uuid.UUID]]
) -> None:
    event_ids = seed(6)

    def claim_rest() -> list[ClaimedRecord]:
        with sessions() as session:
            rest = OutboxClaimer(session).claim(uuid.uuid4(), 10, LEASE, NO_LIMIT)
            session.commit()
            return rest

    with ThreadPoolExecutor(1) as pool, sessions() as session:
        first = OutboxClaimer(session).claim(uuid.uuid4(), 3, LEASE, NO_LIMIT)
        racing = pool.submit(claim_rest)
        with pytest.raises(TimeoutError):
            racing.result(timeout=0.5)  # must see what the first claimer did, so it waits
        session.commit()
        rest = racing.result(timeout=10)

    assert [r.event_id for r in first] == event_ids[:3]
    assert [r.event_id for r in rest] == event_ids[3:]


def test_parallel_dispatchers_publish_each_record_once(
    sessions: sessionmaker[Session], seed: Callable[[int], list[uuid.UUID]]
) -> None:
    event_ids = seed(40)
    publishers = [RecordingPublisher() for _ in range(4)]
    barrier = threading.Barrier(len(publishers), timeout=10)

    def drain(publisher: RecordingPublisher) -> None:
        dispatcher = _dispatcher(sessions, publisher, batch_size=3)
        barrier.wait()
        while dispatcher.dispatch_once().claimed:
            pass

    with ThreadPoolExecutor(len(publishers)) as pool:
        for future in [pool.submit(drain, p) for p in publishers]:
            future.result(timeout=30)  # re-raises a thread's failure

    published = [e for p in publishers for e in p.published]
    assert sorted(published) == sorted(event_ids)  # every record exactly once


# --- crash recovery and stale claims -------------------------------------------------------


def test_crash_after_publish_before_mark_republishes_after_lease(
    engine: Engine, sessions: sessionmaker[Session], seed: Callable[[int], list[uuid.UUID]]
) -> None:
    [event_id] = seed(1)
    crashing = RecordingPublisher(crash_on={1})
    with pytest.raises(Crash):
        _dispatcher(sessions, crashing, lease=CRASH_LEASE).dispatch_once()
    [row] = _rows(engine)
    assert row["published_at"] is None and row["claim_token"] is not None

    # While the lease holds, nobody else may claim it.
    recovering = RecordingPublisher()
    assert _dispatcher(sessions, recovering).dispatch_once().claimed == 0

    _wait_until_due(engine)
    assert _dispatcher(sessions, recovering).dispatch_once().published == 1

    # At-least-once: the event was handed to the broker twice (T030's claim deduplicates).
    assert crashing.published + recovering.published == [event_id, event_id]
    [row] = _rows(engine)
    assert row["published_at"] is not None and row["claim_token"] is None


def test_stale_claim_cannot_mark_or_fail_a_reclaimed_record(
    engine: Engine, sessions: sessionmaker[Session], seed: Callable[[int], list[uuid.UUID]]
) -> None:
    seed(1)
    stale, fresh = uuid.uuid4(), uuid.uuid4()
    with sessions() as session:
        [record] = OutboxClaimer(session).claim(
            stale, limit=1, lease=SHORT_LEASE, tenant_limit=NO_LIMIT
        )
        session.commit()
    _wait_until_due(engine)
    with sessions() as session:
        assert OutboxClaimer(session).claim(fresh, limit=1, lease=LEASE, tenant_limit=NO_LIMIT)
        session.commit()

    with sessions() as session:
        claimer = OutboxClaimer(session)
        assert claimer.mark_published(stale, record.id) is False
        assert claimer.record_failure(stale, record.id, "X", timedelta(seconds=1)) is False
        assert claimer.release(stale, [record.id], timedelta(0)) == 0
        session.commit()

    [row] = _rows(engine)
    assert row["claim_token"] == fresh and row["published_at"] is None
    assert row["publish_attempts"] == 0


def test_published_record_cannot_be_failed_released_or_marked_again(
    engine: Engine, sessions: sessionmaker[Session], seed: Callable[[int], list[uuid.UUID]]
) -> None:
    seed(1)
    token = uuid.uuid4()
    with sessions() as session:
        claimer = OutboxClaimer(session)
        [record] = claimer.claim(token, limit=1, lease=LEASE, tenant_limit=NO_LIMIT)
        assert claimer.mark_published(token, record.id) is True
        session.commit()
    [before] = _rows(engine)

    with sessions() as session:
        claimer = OutboxClaimer(session)
        assert claimer.mark_published(token, record.id) is False
        assert claimer.record_failure(token, record.id, "X", timedelta(seconds=1)) is False
        assert claimer.release(token, [record.id], timedelta(0)) == 0
        session.commit()

    [after] = _rows(engine)
    assert {**after, "due_in": None} == {**before, "due_in": None}  # due_in is relative to now


@pytest.mark.parametrize(
    ("assignment", "constraint"),
    [
        (
            "claim_token = gen_random_uuid(), published_at = now()",
            "ck_outbox_published_not_claimed",
        ),
        ("publish_attempts = -1", "ck_outbox_publish_attempts_non_negative"),
    ],
)
def test_outbox_check_constraints(
    engine: Engine, seed: Callable[[int], list[uuid.UUID]], assignment: str, constraint: str
) -> None:
    seed(1)
    with pytest.raises(IntegrityError, match=constraint), engine.begin() as conn:
        conn.execute(text(f"UPDATE outbox SET {assignment}"))  # noqa: S608 - fixed test literals


def _wait_until_due(engine: Engine, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while any(r["due_in"] > 0 for r in _rows(engine) if r["published_at"] is None):
        assert time.monotonic() < deadline, "lease never expired"
        time.sleep(0.05)


# --- publish failures ----------------------------------------------------------------------


def test_publish_failure_backs_off_and_releases_the_rest_of_the_batch(
    engine: Engine, sessions: sessionmaker[Session], seed: Callable[[int], list[uuid.UUID]]
) -> None:
    first, second, third = seed(3)
    with engine.begin() as conn:  # 3rd failure -> 4 s backoff: wide margins on slow runners
        conn.execute(
            text("UPDATE outbox SET publish_attempts = 2 WHERE event_id = :e"), {"e": second}
        )
    publisher = RecordingPublisher(fail_on={2})

    result = _dispatcher(sessions, publisher).dispatch_once()

    assert (result.claimed, result.published, result.failed) == (3, 1, True)
    assert publisher.published == [first]
    rows = {r["event_id"]: r for r in _rows(engine)}
    failed, released = rows[second], rows[third]
    assert failed["publish_attempts"] == 3
    assert failed["last_publish_error"] == "ConnectionError"
    assert failed["claim_token"] is None and failed["published_at"] is None
    assert 2 < failed["due_in"] <= 4.0  # third backoff: 4 s (rng 0.5 = no jitter)
    # Not attempted: released untouched, but held back too, since the broker is failing.
    assert released["publish_attempts"] == 0 and released["last_publish_error"] is None
    assert released["claim_token"] is None and 2 < released["due_in"] <= 4.0

    # Nothing is due during the backoff; afterwards both go out.
    assert _dispatcher(sessions, publisher).dispatch_once().claimed == 0
    with engine.begin() as conn:  # skip the wait
        conn.execute(text("UPDATE outbox SET available_at = now()"))
    assert _dispatcher(sessions, publisher).dispatch_once().published == 2
    assert publisher.published[0] == first  # equal available_at below: order is by id
    assert set(publisher.published[1:]) == {second, third}
    assert all(r["published_at"] is not None for r in _rows(engine))


def test_repeated_failures_keep_retrying_with_growing_backoff(
    engine: Engine, sessions: sessionmaker[Session], seed: Callable[[int], list[uuid.UUID]]
) -> None:
    seed(1)
    with engine.begin() as conn:  # start at a long backoff: wide margins on slow runners
        conn.execute(text("UPDATE outbox SET publish_attempts = 4"))
    always_down = RecordingPublisher(fail_on=set(range(1, 100)))
    for attempt, expected in [(5, 16), (6, 32), (7, 60), (8, 60)]:  # capped at 60 s
        with engine.begin() as conn:  # skip the wait: make the record due again
            conn.execute(text("UPDATE outbox SET available_at = now()"))
        assert _dispatcher(sessions, always_down).dispatch_once().failed is True
        [row] = _rows(engine)
        assert row["publish_attempts"] == attempt
        assert expected - 5 < row["due_in"] <= expected
        assert row["published_at"] is None  # never given up


def test_lease_deadline_stops_the_batch_and_releases_unpublished_records(
    engine: Engine, sessions: sessionmaker[Session], seed: Callable[[int], list[uuid.UUID]]
) -> None:
    first, second = seed(2)
    ticks = itertools.chain([0.0, 0.0], itertools.repeat(1000.0))  # 2nd is past the deadline
    publisher = RecordingPublisher()

    result = _dispatcher(sessions, publisher, monotonic=lambda: next(ticks)).dispatch_once()

    assert (result.claimed, result.published) == (2, 1)
    assert publisher.published == [first]
    rows = {r["event_id"]: r for r in _rows(engine)}
    assert rows[second]["claim_token"] is None
    assert rows[second]["publish_attempts"] == 0
    assert rows[second]["due_in"] <= 0  # released for immediate re-claim


def test_stop_request_releases_unpublished_records(
    engine: Engine, sessions: sessionmaker[Session], seed: Callable[[int], list[uuid.UUID]]
) -> None:
    first, second = seed(2)
    stop = threading.Event()

    def publish_then_stop(event_id: uuid.UUID) -> None:
        publisher(event_id)
        stop.set()

    publisher = RecordingPublisher()
    result = _dispatcher(sessions, publish_then_stop, stop=stop).dispatch_once()

    assert result.published == 1 and publisher.published == [first]
    [row] = [r for r in _rows(engine) if r["event_id"] == second]
    assert row["claim_token"] is None and row["due_in"] <= 0


def test_mark_failure_releases_the_rest_and_republishes_later(
    engine: Engine,
    sessions: sessionmaker[Session],
    seed: Callable[[int], list[uuid.UUID]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    first, second = seed(2)

    def mark_fails(self: OutboxClaimer, token: uuid.UUID, record_id: uuid.UUID) -> bool:
        raise OperationalError("UPDATE outbox", {}, Exception("connection lost"))

    monkeypatch.setattr(OutboxClaimer, "mark_published", mark_fails)
    publisher = RecordingPublisher()
    with caplog.at_level(logging.WARNING, logger="app.workers.dispatcher"):
        with pytest.raises(OperationalError):
            _dispatcher(sessions, publisher).dispatch_once()

    assert publisher.published == [first]
    assert [r.msg for r in caplog.records] == ["outbox_mark_failed"]
    rows = {r["event_id"]: r for r in _rows(engine)}
    # Published but unmarked: stays claimed, so it is published again after the lease.
    assert rows[first]["claim_token"] is not None and rows[first]["published_at"] is None
    # Not attempted: released at once instead of waiting out the lease.
    assert rows[second]["claim_token"] is None and rows[second]["due_in"] <= 0


def test_lost_claim_is_logged_and_not_counted(
    engine: Engine,
    sessions: sessionmaker[Session],
    seed: Callable[[int], list[uuid.UUID]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    [event_id] = seed(1)

    registry = CollectorRegistry()

    def publish_while_another_dispatcher_reclaims(published: uuid.UUID) -> None:
        with engine.begin() as conn:  # lease ran out and someone else claimed the record
            conn.execute(text("UPDATE outbox SET claim_token = gen_random_uuid()"))

    with caplog.at_level(logging.WARNING, logger="app.workers.dispatcher"):
        result = _dispatcher(
            sessions,
            publish_while_another_dispatcher_reclaims,
            metrics=DispatcherMetrics(registry),
        ).dispatch_once()

    assert (result.claimed, result.published, result.failed) == (1, 0, False)
    assert [r.msg for r in caplog.records] == ["outbox_claim_lost"]
    assert getattr(caplog.records[0], "event_id") == str(event_id)  # noqa: B009
    assert registry.get_sample_value("wg_outbox_claims_lost_total") == 1
    assert registry.get_sample_value("wg_outbox_published_total") == 0
    [row] = _rows(engine)
    assert row["published_at"] is None  # the other dispatcher's claim is untouched


# --- real Redis: ACL user, ID-only messages, end to end ------------------------------------


@pytest.fixture
def admin_redis(redis_url: str) -> Iterator[Redis]:
    client = Redis.from_url(redis_url)
    for key in client.scan_iter(match=f"{KEY_PREFIX}*"):
        client.delete(key)
    yield client
    for key in client.scan_iter(match=f"{KEY_PREFIX}*"):
        client.delete(key)
    client.close()


def _celery(url: str) -> Any:
    return create_celery_app(Settings(app_env=AppEnv.TEST, redis_url=url))


def test_dispatcher_user_publishes_id_only_messages(
    sessions: sessionmaker[Session],
    seed: Callable[[int], list[uuid.UUID]],
    redis_acl_urls: dict[str, str],
    admin_redis: Redis,
) -> None:
    event_ids = seed(2)
    app = _celery(redis_acl_urls["wg_dispatcher"])

    result = _dispatcher(sessions, lambda e: enqueue_delivery(app, e)).dispatch_once()

    assert result.published == 2
    queued = admin_redis.lrange(f"{KEY_PREFIX}{DELIVERY_QUEUE}", 0, -1)
    bodies = [_decode_body(m) for m in reversed(queued)]  # LPUSH: newest first
    assert [b[0] for b in bodies] == [[str(e)] for e in event_ids]
    assert all(b[1] == {} for b in bodies)


def test_publishing_survives_a_broker_restart(
    sessions: sessionmaker[Session],
    seed: Callable[[int], list[uuid.UUID]],
    redis_acl_urls: dict[str, str],
    admin_redis: Redis,
) -> None:
    # Redis keeps no data across restarts: the binding sets vanish while the producer's pooled
    # connection may still think the queue is declared. Messages must not be dropped.
    _, second = seed(2)
    app = _celery(redis_acl_urls["wg_dispatcher"])
    publish = _dispatcher(sessions, lambda e: enqueue_delivery(app, e), batch_size=1)
    queue = f"{KEY_PREFIX}{DELIVERY_QUEUE}"

    assert publish.dispatch_once().published == 1
    for key in admin_redis.scan_iter(match=f"{KEY_PREFIX}*"):  # what a restart loses
        admin_redis.delete(key)
    assert publish.dispatch_once().published == 1

    # Kombu caches the declaration, so the binding set is not rewritten, but the message
    # still reaches the queue key the worker consumes (Celery routes by queue name).
    assert [_decode_body(m)[0] for m in admin_redis.lrange(queue, 0, -1)] == [[str(second)]]


def _decode_body(raw: bytes | str) -> Any:
    """Kombu's Redis message envelope -> the Celery body ``[args, kwargs, embed]``."""
    envelope = json.loads(raw)
    body = envelope["body"]
    if envelope["properties"].get("body_encoding") == "base64":
        body = base64.b64decode(body).decode()
    return json.loads(body)


def test_committed_capture_reaches_the_worker(
    sessions: sessionmaker[Session],
    seed: Callable[[int], list[uuid.UUID]],
    redis_acl_urls: dict[str, str],
    admin_redis: Redis,
    ran: TaskRuns,
) -> None:
    [event_id] = seed(1)
    producer = _celery(redis_acl_urls["wg_dispatcher"])
    worker_app = _celery(redis_acl_urls["wg_worker"])

    with embedded_worker(worker_app):
        assert _dispatcher(sessions, lambda e: enqueue_delivery(producer, e)).dispatch_once()
        assert ran.get(timeout=RUN_TIMEOUT_SECONDS) == (DELIVER_EVENT_TASK, (str(event_id),))


def test_message_published_before_any_worker_ran_is_consumed(
    sessions: sessionmaker[Session],
    seed: Callable[[int], list[uuid.UUID]],
    redis_acl_urls: dict[str, str],
    admin_redis: Redis,
    ran: TaskRuns,
) -> None:
    # The dispatcher never declares the queue (its user cannot): with no binding in Redis,
    # the message must still be queued, and a worker started later must run it.
    [event_id] = seed(1)
    producer = _celery(redis_acl_urls["wg_dispatcher"])

    assert _dispatcher(sessions, lambda e: enqueue_delivery(producer, e)).dispatch_once()
    assert not admin_redis.exists(f"{KEY_PREFIX}_kombu.binding.{DELIVERY_QUEUE}")
    assert admin_redis.llen(f"{KEY_PREFIX}{DELIVERY_QUEUE}") == 1

    with embedded_worker(_celery(redis_acl_urls["wg_worker"])):
        assert ran.get(timeout=RUN_TIMEOUT_SECONDS) == (DELIVER_EVENT_TASK, (str(event_id),))


def test_broker_outage_then_recovery(
    engine: Engine,
    sessions: sessionmaker[Session],
    seed: Callable[[int], list[uuid.UUID]],
    redis_acl_urls: dict[str, str],
    admin_redis: Redis,
    caplog: pytest.LogCaptureFixture,
) -> None:
    [event_id] = seed(1)
    password = f"outage-pw-{uuid.uuid4().hex}"
    down = _celery(f"redis://wg_dispatcher:{password}@127.0.0.1:1/0")  # nothing on port 1

    registry = CollectorRegistry()
    metrics = DispatcherMetrics(registry)
    with caplog.at_level(logging.DEBUG):
        result = _dispatcher(
            sessions, lambda e: enqueue_delivery(down, e), metrics=metrics
        ).dispatch_once()
    assert result.failed
    assert registry.get_sample_value("wg_outbox_publish_failures_total") == 1
    [row] = _rows(engine)
    assert row["publish_attempts"] == 1 and row["last_publish_error"] == "OperationalError"
    assert [r.msg for r in caplog.records if r.name == "app.workers.dispatcher"] == [
        "outbox_publish_failed"
    ]
    assert password not in caplog.text and "127.0.0.1:1" not in caplog.text

    up = _celery(redis_acl_urls["wg_dispatcher"])
    _wait_until_due(engine)
    recovered = _dispatcher(sessions, lambda e: enqueue_delivery(up, e), metrics=metrics)
    assert recovered.dispatch_once().published == 1
    assert registry.get_sample_value("wg_outbox_published_total") == 1
    assert admin_redis.llen(f"{KEY_PREFIX}{DELIVERY_QUEUE}") == 1
    [row] = _rows(engine)
    assert row["published_at"] is not None and row["event_id"] == event_id


@pytest.mark.parametrize(
    "command",
    [
        ("RPOP", f"{KEY_PREFIX}{DELIVERY_QUEUE}"),
        ("BRPOP", f"{KEY_PREFIX}{DELIVERY_QUEUE}", "1"),
        ("LPOP", f"{KEY_PREFIX}{DELIVERY_QUEUE}"),
        ("LRANGE", f"{KEY_PREFIX}{DELIVERY_QUEUE}", "0", "-1"),
        ("LINDEX", f"{KEY_PREFIX}{DELIVERY_QUEUE}", "0"),
        ("LMOVE", f"{KEY_PREFIX}{DELIVERY_QUEUE}", f"{KEY_PREFIX}x", "LEFT", "RIGHT"),
        ("DEL", f"{KEY_PREFIX}{DELIVERY_QUEUE}"),
        ("LPUSH", f"{KEY_PREFIX}unacked", "x"),
        ("LLEN", f"{KEY_PREFIX}{DELIVERY_QUEUE}"),
        ("SADD", f"{KEY_PREFIX}_kombu.binding.{DELIVERY_QUEUE}", "x"),
        ("SMEMBERS", f"{KEY_PREFIX}_kombu.binding.{DELIVERY_QUEUE}"),
        ("MULTI",),
        ("EVALSHA", "0" * 40, "0"),
        ("KEYS", "*"),
        ("SCAN", "0"),
        ("FLUSHALL",),
        ("SUBSCRIBE", "chan"),
    ],
)
def test_dispatcher_user_is_denied(
    redis_acl_urls: dict[str, str], command: tuple[str, ...]
) -> None:
    client = Redis.from_url(redis_acl_urls["wg_dispatcher"])
    try:
        with pytest.raises(NoPermissionError):
            client.execute_command(*command)  # type: ignore[no-untyped-call]
    finally:
        client.close()
