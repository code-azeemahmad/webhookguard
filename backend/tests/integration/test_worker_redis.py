"""Celery worker against real Redis with the deployed ACL rules (T024, ADR-023)."""

import contextlib
import io
import logging
import pickle
import queue
import threading
import time
import uuid
from collections.abc import Iterator
from typing import Any

import celery
import pytest
from celery import Celery
from celery.contrib.testing.worker import TestWorkController, setup_app_for_worker
from celery.signals import task_postrun
from kombu import Exchange
from redis import Redis
from redis.exceptions import NoPermissionError, ResponseError

from app.common.config import AppEnv, Settings
from app.common.logging import JsonFormatter
from app.workers.celery_app import (
    DELIVER_EVENT_TASK,
    DELIVERY_QUEUE,
    KEY_PREFIX,
    create_celery_app,
)
from app.workers.heartbeat import HEARTBEAT_INTERVAL_SETTING, HEARTBEAT_PATH_SETTING, is_fresh
from app.workers.logs import CeleryLogSanitizer
from app.workers.publisher import enqueue_delivery

pytestmark = pytest.mark.integration

RUN_TIMEOUT_SECONDS = 20
QUIET_SECONDS = 2.0
PUBLISH_FAILURE_BOUND_SECONDS = 20
UNPICKLED: list[str] = []


def _record_unpickle() -> str:
    UNPICKLED.append("unpickled")
    return "x"


class _Tripwire:
    def __reduce__(self) -> tuple[Any, tuple[()]]:
        return (_record_unpickle, ())


@pytest.fixture(scope="module")
def admin_redis(redis_url: str) -> Iterator[Redis]:
    client = Redis.from_url(redis_url)
    yield client
    client.close()


@pytest.fixture
def acl_urls(redis_acl_urls: dict[str, str]) -> dict[str, str]:
    return redis_acl_urls


@pytest.fixture(autouse=True)
def clean_celery_keys(admin_redis: Redis) -> Iterator[None]:
    def purge() -> None:
        keys = list(admin_redis.scan_iter(match=f"{KEY_PREFIX}*"))
        if keys:
            admin_redis.delete(*keys)

    purge()
    yield
    purge()


def _app(url: str, **overrides: Any) -> Celery:
    app = create_celery_app(Settings(app_env=AppEnv.TEST, redis_url=url))
    app.conf.update(overrides)
    return app


@pytest.fixture
def ran() -> Iterator["queue.Queue[tuple[str, tuple[Any, ...]]]"]:
    results: queue.Queue[tuple[str, tuple[Any, ...]]] = queue.Queue()

    def on_postrun(sender: Any = None, args: Any = None, **_: Any) -> None:
        results.put((sender.name, tuple(args or ())))

    task_postrun.connect(on_postrun, weak=False)
    yield results
    task_postrun.disconnect(on_postrun)


WORKER_START_TIMEOUT_SECONDS = 15


@contextlib.contextmanager
def _worker(app: Celery) -> Iterator[Any]:
    """Embedded solo worker. Unlike celery's start_worker, a failed start fails the test
    (with the worker's exception) instead of waiting forever. Restores the global logging
    level and current app that ``setup_app_for_worker`` changes."""
    root = logging.getLogger()
    saved_level = root.level
    previous_app = celery.current_app
    setup_app_for_worker(app, "INFO", None)
    worker = TestWorkController(
        app=app,
        concurrency=1,
        pool="solo",
        loglevel="INFO",
        logfile=None,
        ready_callback=None,
        without_heartbeat=True,
        without_mingle=True,
        without_gossip=True,
    )
    errors: list[BaseException] = []

    def run() -> None:
        try:
            worker.start()
        except BaseException as exc:  # surfaced to the test thread below
            errors.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        # TestWorkController sets _on_started from on_consumer_ready.
        if not worker._on_started.wait(WORKER_START_TIMEOUT_SECONDS):
            raise AssertionError(f"worker did not start: {errors or 'timeout'}")
        yield worker
    finally:
        worker.stop()
        thread.join(10)
        root.setLevel(saved_level)
        previous_app.set_current()
        previous_app.set_default()
    assert not thread.is_alive(), "worker thread did not stop"
    assert not errors, errors


def test_published_before_worker_starts_is_consumed_once(
    acl_urls: dict[str, str], ran: "queue.Queue[tuple[str, tuple[Any, ...]]]"
) -> None:
    app = _app(acl_urls["wg_worker"])
    event_id = uuid.uuid4()
    enqueue_delivery(app, event_id)

    with _worker(app):
        assert ran.get(timeout=RUN_TIMEOUT_SECONDS) == (DELIVER_EVENT_TASK, (str(event_id),))
        with pytest.raises(queue.Empty):
            ran.get(timeout=QUIET_SECONDS)


def test_every_broker_key_is_under_the_prefix(
    acl_urls: dict[str, str], admin_redis: Redis, ran: "queue.Queue[tuple[str, tuple[Any, ...]]]"
) -> None:
    # Compare against a snapshot: other suites may share this Redis database.
    before = set(admin_redis.scan_iter(match="*"))
    app = _app(acl_urls["wg_worker"])
    enqueue_delivery(app, uuid.uuid4())
    with _worker(app):
        ran.get(timeout=RUN_TIMEOUT_SECONDS)
        created = [k.decode() for k in set(admin_redis.scan_iter(match="*")) - before]

    assert created, "expected Celery to create broker keys"
    assert all(k.startswith(KEY_PREFIX) for k in created), created


def test_pickle_message_is_refused_and_never_deserialized(
    acl_urls: dict[str, str],
    admin_redis: Redis,
    ran: "queue.Queue[tuple[str, tuple[Any, ...]]]",
) -> None:
    UNPICKLED.clear()
    app = _app(acl_urls["wg_worker"])
    with app.connection_for_write() as conn:
        conn.Producer().publish(
            pickle.dumps(((_Tripwire(),), {}, {})),
            exchange=Exchange(DELIVERY_QUEUE, type="direct"),
            routing_key=DELIVERY_QUEUE,
            content_type="application/x-python-serialize",
            content_encoding="binary",
            serializer=None,
            headers={"task": DELIVER_EVENT_TASK, "id": str(uuid.uuid4()), "lang": "py"},
            # Kombu's Redis transport drops messages for an exchange with no binding yet.
            declare=[app.amqp.queues[DELIVERY_QUEUE]],
        )
    good = uuid.uuid4()
    enqueue_delivery(app, good)
    # Both messages must really be queued, or the tripwire below proves nothing.
    assert admin_redis.llen(f"{KEY_PREFIX}{DELIVERY_QUEUE}") == 2

    with _worker(app):
        assert ran.get(timeout=RUN_TIMEOUT_SECONDS) == (DELIVER_EVENT_TASK, (str(good),))
        with pytest.raises(queue.Empty):
            ran.get(timeout=QUIET_SECONDS)

    assert UNPICKLED == []


def test_unacked_message_is_redelivered_after_visibility_timeout(
    acl_urls: dict[str, str], ran: "queue.Queue[tuple[str, tuple[Any, ...]]]"
) -> None:
    # Simulates a worker that took a message and died before acking (acks_late).
    # Kombu scans for expired unacked messages every interval x throttle seconds (~100 s).
    short = {"visibility_timeout": 1, "unacked_restore_interval": 1, "unacked_restore_throttle": 1}
    app = _app(acl_urls["wg_worker"])
    app.conf.broker_transport_options = {**app.conf.broker_transport_options, **short}
    event_id = uuid.uuid4()
    enqueue_delivery(app, event_id)

    crashed = app.connection_for_read()
    channel = crashed.default_channel
    taken = channel.basic_get(DELIVERY_QUEUE, no_ack=False)
    assert taken is not None
    channel.qos.restore_at_shutdown = False  # a killed process restores nothing
    try:
        with _worker(app):
            assert ran.get(timeout=RUN_TIMEOUT_SECONDS) == (DELIVER_EVENT_TASK, (str(event_id),))
    finally:
        crashed.close()


def test_worker_starts_on_an_empty_broker(
    acl_urls: dict[str, str], ran: "queue.Queue[tuple[str, tuple[Any, ...]]]"
) -> None:
    # Regression: the first start takes kombu's restore mutex, released with EVALSHA.
    app = _app(acl_urls["wg_worker"])
    with _worker(app):
        event_id = uuid.uuid4()
        enqueue_delivery(app, event_id)
        assert ran.get(timeout=RUN_TIMEOUT_SECONDS) == (DELIVER_EVENT_TASK, (str(event_id),))


@pytest.mark.parametrize(
    "command",
    [
        ("FLUSHALL",),
        ("SCRIPT", "FLUSH"),
        ("SCRIPT", "KILL"),
        ("FUNCTION", "LIST"),
        ("CONFIG", "GET", "*"),
        ("KEYS", "*"),
        ("INFO",),
        ("EVAL", "return 1", "0"),
        ("ACL", "LIST"),
        ("SET", "other:key", "v"),
        ("GET", "other:key"),
        ("PUBLISH", "chan", "m"),
        ("SCAN", "0"),
        ("RANDOMKEY",),
        ("DBSIZE",),
        ("SELECT", "1"),
        ("PUBSUB", "CHANNELS"),
    ],
)
def test_worker_user_is_denied(acl_urls: dict[str, str], command: tuple[str, ...]) -> None:
    client = Redis.from_url(acl_urls["wg_worker"])
    try:
        with pytest.raises(NoPermissionError):
            client.execute_command(*command)  # type: ignore[no-untyped-call]
    finally:
        client.close()


def test_worker_user_cannot_subscribe(acl_urls: dict[str, str]) -> None:
    client = Redis.from_url(acl_urls["wg_worker"])
    pubsub = client.pubsub()
    try:
        with pytest.raises((NoPermissionError, ResponseError)):
            pubsub.subscribe("chan")
            pubsub.get_message(timeout=1)
    finally:
        pubsub.close()
        client.close()


def test_worker_user_may_use_prefixed_keys(acl_urls: dict[str, str]) -> None:
    client = Redis.from_url(acl_urls["wg_worker"])
    try:
        client.lpush(f"{KEY_PREFIX}probe", "1")
        assert client.rpop(f"{KEY_PREFIX}probe") == b"1"
    finally:
        client.close()


@pytest.mark.parametrize(
    "command",
    [
        ("GET", f"{KEY_PREFIX}{DELIVERY_QUEUE}"),
        ("LPUSH", f"{KEY_PREFIX}{DELIVERY_QUEUE}", "x"),
        ("KEYS", "*"),
        ("INFO",),
        ("SUBSCRIBE", "chan"),
    ],
)
def test_api_user_is_denied_everything_but_ping(
    acl_urls: dict[str, str], command: tuple[str, ...]
) -> None:
    client = Redis.from_url(acl_urls["wg_api"])
    try:
        assert client.ping() is True
        with pytest.raises(NoPermissionError):
            client.execute_command(*command)  # type: ignore[no-untyped-call]
    finally:
        client.close()


def test_running_worker_keeps_refreshing_heartbeat(acl_urls: dict[str, str], tmp_path: Any) -> None:
    path = tmp_path / "hb"
    app = _app(
        acl_urls["wg_worker"],
        **{HEARTBEAT_PATH_SETTING: str(path), HEARTBEAT_INTERVAL_SETTING: 0.2},
    )
    with _worker(app):
        assert is_fresh(path, max_age=5)
        first = path.stat().st_mtime_ns
        deadline = time.monotonic() + 5
        while path.stat().st_mtime_ns == first:
            assert time.monotonic() < deadline, "heartbeat timer never refreshed the file"
            time.sleep(0.05)


def test_worker_recovers_after_broker_connection_is_killed(
    acl_urls: dict[str, str],
    admin_redis: Redis,
    ran: "queue.Queue[tuple[str, tuple[Any, ...]]]",
) -> None:
    app = _app(acl_urls["wg_worker"])
    with _worker(app):
        killed = admin_redis.execute_command(  # type: ignore[no-untyped-call]
            "CLIENT", "KILL", "USER", "wg_worker"
        )
        assert killed > 0
        event_id = uuid.uuid4()
        enqueue_delivery(app, event_id)
        assert ran.get(timeout=RUN_TIMEOUT_SECONDS) == (DELIVER_EVENT_TASK, (str(event_id),))


def test_forged_argsrepr_never_reaches_logs(
    acl_urls: dict[str, str], ran: "queue.Queue[tuple[str, tuple[Any, ...]]]"
) -> None:
    # Anyone with broker write access controls argsrepr, which Celery logs on every task.
    secret = "forged-argsrepr-zz9"
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(CeleryLogSanitizer())
    root = logging.getLogger()
    root.addHandler(handler)
    app = _app(acl_urls["wg_worker"])
    try:
        app.send_task(
            DELIVER_EVENT_TASK,
            args=[secret],
            argsrepr=f"['{secret}']",
            kwargsrepr=secret,
            queue=DELIVERY_QUEUE,
        )
        with _worker(app):
            ran.get(timeout=RUN_TIMEOUT_SECONDS)
    finally:
        root.removeHandler(handler)

    output = stream.getvalue()
    assert "succeeded" in output  # Celery's success line was emitted, sanitised
    assert secret not in output


def test_publish_to_unreachable_broker_raises_promptly() -> None:
    # T025 relies on a failed publish raising (not blocking) so the record stays unpublished.
    app = _app("redis://wg_worker:pw@127.0.0.1:1/0")
    started = time.monotonic()
    with pytest.raises(Exception) as exc_info:  # noqa: B017, PT011  # kombu's OperationalError
        enqueue_delivery(app, uuid.uuid4())
    assert time.monotonic() - started < PUBLISH_FAILURE_BOUND_SECONDS
    assert "pw@" not in str(exc_info.value)
