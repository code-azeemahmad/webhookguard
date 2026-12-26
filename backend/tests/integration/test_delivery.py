"""The whole delivery on real PostgreSQL and real TLS sockets (T032, ADR-028)."""

import logging
import ssl
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.common.config import AppEnv, Settings
from app.db.engine import create_sync_db_engine
from app.modules.delivery.claims import ClaimRefusal, DeliveryClaim, DeliveryClaimer
from app.modules.delivery.forwarding import AttemptResult
from app.modules.delivery.models import AttemptStatus
from app.modules.delivery.retries import retry_delay
from app.modules.delivery.transport import OutboundTransport
from app.workers.delivery import DeliveryProcessor
from tests.integration.seeding import seed_captures
from tests.tls_receiver import RECEIVER_HOST, TlsReceiver, make_certificate, running_receiver

pytestmark = pytest.mark.integration

SECRET = "url-secret-zz9"  # noqa: S105 - fake
LEASE = timedelta(seconds=60)
EXPIRED = timedelta(seconds=-1)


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


@pytest.fixture
def event_id(engine: Engine, clean_database: str) -> uuid.UUID:
    [seeded] = seed_captures(clean_database, 1)
    _execute(
        engine,
        f"UPDATE webhook_endpoints SET destination_url = 'https://{RECEIVER_HOST}/h?key={SECRET}'",  # noqa: S608
    )
    return seeded


@pytest.fixture(scope="module")
def certificate(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    return make_certificate(tmp_path_factory.mktemp("tls"))


@pytest.fixture
def receiver(certificate: tuple[Path, Path]) -> Iterator[TlsReceiver]:
    with running_receiver(*certificate) as running:
        yield running


@pytest.fixture
def process(
    sessions: sessionmaker[Session], receiver: TlsReceiver, certificate: tuple[Path, Path]
) -> DeliveryProcessor:
    context = ssl.create_default_context(cafile=str(certificate[0]))
    transport = OutboundTransport(receiver.proxy_url, ssl_context=context)
    return DeliveryProcessor(sessions, transport, tenant_limit=1, host_limit=1)


def _execute(engine: Engine, sql: str) -> None:
    with engine.begin() as conn:
        conn.execute(text(sql))


def _event(engine: Engine) -> dict[str, Any]:
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT status, attempt_count, last_error, delivered_at IS NOT NULL AS delivered,"
                " claim_token, round(extract(epoch FROM next_attempt_at - now())) AS retry_in"
                " FROM webhook_events"
            )
        ).one()
    return dict(row._mapping)


def _attempts(engine: Engine) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT * FROM delivery_attempts ORDER BY attempt_number")).all()
    return [dict(row._mapping) for row in rows]


def _answer(receiver: TlsReceiver, status: str, headers: str = "", body: bytes = b"") -> None:
    head = f"HTTP/1.1 {status}\r\nContent-Length: {len(body)}\r\n{headers}\r\n".encode()
    receiver.respond = lambda conn: conn.sendall(head + body)


# --- outcomes -------------------------------------------------------------------------------


def test_success_sends_the_captured_request_and_records_it(
    engine: Engine,
    process: DeliveryProcessor,
    receiver: TlsReceiver,
    event_id: uuid.UUID,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _execute(
        engine,
        "UPDATE webhook_events SET body = '\\x7b00ff7d', query_string = 'src=a%20b',"
        """ headers = '[["x-api-key", "k1"], ["x-webhookguard-attempt", "forged"]]'""",
    )
    _answer(receiver, "200 OK", "Set-Cookie: s=1\r\nX-Request: r1\r\n", b"thanks")

    with caplog.at_level(logging.INFO):
        process(event_id)

    [(head, body)] = receiver.requests
    assert body == b"\x7b\x00\xff\x7d"
    assert head.startswith(f"POST /h?key={SECRET}&src=a%20b HTTP/1.1\r\n".encode())
    lines = head.lower().split(b"\r\n")
    assert b"x-api-key: k1" in lines
    assert f"x-webhookguard-event-id: {event_id}".encode() in lines
    assert b"x-webhookguard-attempt: 1" in lines
    assert b"forged" not in head

    assert _event(engine) == {
        "status": "delivered",
        "attempt_count": 1,
        "last_error": None,
        "delivered": True,
        "claim_token": None,
        "retry_in": None,
    }
    [attempt] = _attempts(engine)
    assert (attempt["event_id"], attempt["generation"], attempt["attempt_number"]) == (
        event_id,
        1,
        1,
    )
    assert (attempt["status"], attempt["http_status_code"]) == ("succeeded", 200)
    assert attempt["response_body_excerpt"] == "thanks"
    assert attempt["response_headers"] == [["content-length", "6"], ["x-request", "r1"]]
    assert attempt["error_type"] is None and attempt["duration_ms"] >= 0
    assert attempt["completed_at"] >= attempt["started_at"]
    logged = " ".join(repr(vars(r)) for r in caplog.records)
    assert "delivery_attempt_finished" in logged
    assert SECRET not in logged and "thanks" not in logged and "k1" not in logged


@pytest.mark.parametrize("status", ["302 Found", "404 Not Found", "503 Unavailable"])
def test_failure_is_retried_later_without_following_redirects(
    engine: Engine,
    process: DeliveryProcessor,
    receiver: TlsReceiver,
    event_id: uuid.UUID,
    status: str,
) -> None:
    headers = f"Location: https://{RECEIVER_HOST}/elsewhere\r\nRetry-After: 300\r\n"
    _answer(receiver, status, headers, b"no")

    process(event_id)

    code = status[:3]
    assert len(receiver.requests) == 1
    event = _event(engine)
    assert (event["status"], event["last_error"]) == ("retry_scheduled", f"http_{code}")
    assert 295 <= event["retry_in"] <= 300
    [attempt] = _attempts(engine)
    assert (attempt["status"], attempt["error_type"]) == ("failed", "http_status")
    assert (attempt["http_status_code"], attempt["response_body_excerpt"]) == (int(code), "no")


def test_wait_grows_with_the_attempts(
    engine: Engine,
    process: DeliveryProcessor,
    receiver: TlsReceiver,
    event_id: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    longest = partial(retry_delay, rng=lambda: 1.0)
    monkeypatch.setattr("app.workers.delivery.retry_delay", longest)
    _answer(receiver, "500 Oops")
    waits = []
    for _ in range(3):
        process(event_id)
        waits.append(_event(engine)["retry_in"])
        _execute(engine, "UPDATE webhook_events SET next_attempt_at = now()")

    assert [round(wait / 60) for wait in waits] == [1, 2, 4]


def test_gone_destination_is_given_up_at_once(
    engine: Engine, process: DeliveryProcessor, receiver: TlsReceiver, event_id: uuid.UUID
) -> None:
    _answer(receiver, "410 Gone", "Retry-After: 60\r\n")

    process(event_id)
    process(event_id)

    assert len(receiver.requests) == 1
    event = _event(engine)
    assert (event["status"], event["attempt_count"], event["last_error"]) == ("dead", 1, "http_410")
    assert event["retry_in"] is None
    assert [a["status"] for a in _attempts(engine)] == ["failed"]


def test_blocked_destination_is_given_up_at_once(
    engine: Engine, process: DeliveryProcessor, receiver: TlsReceiver, event_id: uuid.UUID
) -> None:
    receiver.connect_reply = b"HTTP/1.1 407 Request rejected by proxy\r\n\r\n"

    process(event_id)

    event = _event(engine)
    assert (event["status"], event["last_error"]) == ("dead", "blocked")
    [attempt] = _attempts(engine)
    assert (attempt["status"], attempt["error_type"]) == ("failed", "blocked")
    assert attempt["http_status_code"] is None and attempt["response_headers"] is None


def test_event_is_retried_until_the_attempt_limit_and_then_dead(
    engine: Engine, process: DeliveryProcessor, receiver: TlsReceiver, event_id: uuid.UUID
) -> None:
    _execute(engine, "UPDATE webhook_endpoints SET max_attempts = 2")
    _answer(receiver, "500 Oops", "Retry-After: 60\r\n")

    process(event_id)
    process(event_id)  # not due yet
    assert len(receiver.requests) == 1

    _execute(engine, "UPDATE webhook_events SET next_attempt_at = now()")
    process(event_id)
    process(event_id)  # dead: a further message changes nothing

    assert len(receiver.requests) == 2
    event = _event(engine)
    assert (event["status"], event["attempt_count"], event["last_error"]) == ("dead", 2, "http_500")
    assert [a["status"] for a in _attempts(engine)] == ["failed", "failed"]


def test_later_success_clears_the_last_error(
    engine: Engine, process: DeliveryProcessor, receiver: TlsReceiver, event_id: uuid.UUID
) -> None:
    _answer(receiver, "500 Oops")
    process(event_id)
    _execute(engine, "UPDATE webhook_events SET next_attempt_at = now()")
    _answer(receiver, "204 No Content")

    process(event_id)

    event = _event(engine)
    assert (event["status"], event["last_error"]) == ("delivered", None)
    assert [a["status"] for a in _attempts(engine)] == ["failed", "succeeded"]


def test_proxy_outage_costs_no_attempt(
    engine: Engine, process: DeliveryProcessor, receiver: TlsReceiver, event_id: uuid.UUID
) -> None:
    receiver.connect_reply = b"HTTP/1.1 503 Service Unavailable\r\n\r\n"
    _execute(engine, "UPDATE webhook_endpoints SET max_attempts = 1")

    for _ in range(2):
        process(event_id)
        event = _event(engine)
        assert (event["status"], event["attempt_count"]) == ("retry_scheduled", 0)
        assert event["last_error"] == "proxy_unavailable"
        assert 295 <= event["retry_in"] <= 300
        assert [a["status"] for a in _attempts(engine)] == ["not_sent"]
        _execute(engine, "UPDATE webhook_events SET next_attempt_at = now()")

    receiver.connect_reply = b"HTTP/1.1 200 OK\r\n\r\n"
    process(event_id)

    assert _event(engine)["status"] == "delivered"
    [attempt] = _attempts(engine)  # the number that was never used is used now
    assert (attempt["attempt_number"], attempt["status"]) == (1, "succeeded")
    assert attempt["error_type"] is None


def test_event_that_webhookguard_sent_is_not_forwarded(
    engine: Engine, process: DeliveryProcessor, receiver: TlsReceiver, event_id: uuid.UUID
) -> None:
    # A destination that is a capture URL would otherwise create events for ever.
    _execute(engine, """UPDATE webhook_events SET headers = '[["x-webhookguard-event-id", "e"]]'""")

    process(event_id)

    assert receiver.connects == []
    assert _event(engine)["last_error"] == "loop_detected"
    assert [a["status"] for a in _attempts(engine)] == ["failed"]


# --- crashes and stale workers --------------------------------------------------------------


def _claim(
    sessions: sessionmaker[Session], event_id: uuid.UUID, lease: timedelta = LEASE
) -> DeliveryClaim | ClaimRefusal:
    with sessions() as session:
        claimed = DeliveryClaimer(session).claim(event_id, uuid.uuid4(), lease, 1, 1)
        session.commit()
    return claimed


def test_crashed_attempt_is_recorded_as_lost_and_sent_again(
    engine: Engine,
    sessions: sessionmaker[Session],
    process: DeliveryProcessor,
    receiver: TlsReceiver,
    event_id: uuid.UUID,
) -> None:
    _claim(sessions, event_id, EXPIRED)
    [started] = _attempts(engine)
    assert (started["status"], started["completed_at"]) == ("started", None)

    process(event_id)

    lost, sent = _attempts(engine)
    assert (lost["status"], lost["error_type"]) == ("lost", "worker_lost")
    assert (sent["attempt_number"], sent["status"]) == (2, "succeeded")
    assert b"x-webhookguard-attempt: 2" in receiver.requests[0][0].lower()


@pytest.mark.parametrize(
    ("change", "status"), [("max_attempts = 1", "dead"), ("deleted_at = now()", "cancelled")]
)
def test_crash_on_the_way_to_a_final_state_is_recorded(
    engine: Engine,
    sessions: sessionmaker[Session],
    event_id: uuid.UUID,
    change: str,
    status: str,
) -> None:
    _claim(sessions, event_id, EXPIRED)
    _execute(engine, f"UPDATE webhook_endpoints SET {change}")  # noqa: S608

    assert isinstance(_claim(sessions, event_id), ClaimRefusal)

    event = _event(engine)
    assert (event["status"], event["last_error"]) == (status, "worker_lost")
    assert [a["status"] for a in _attempts(engine)] == ["lost"]


def test_stale_worker_cannot_overwrite_the_newer_attempt(
    engine: Engine, sessions: sessionmaker[Session], event_id: uuid.UUID
) -> None:
    stale = _claim(sessions, event_id, EXPIRED)
    assert isinstance(stale, DeliveryClaim)
    _claim(sessions, event_id)
    before = (_event(engine), _attempts(engine))

    with sessions() as session:
        claimer = DeliveryClaimer(session)
        delivered = AttemptResult(duration_ms=1, http_status_code=200)
        assert claimer.settle(stale, delivered, timedelta(0)) is None
        assert claimer.release(stale, "proxy_unavailable", timedelta(0)) is False
        session.commit()

    assert (_event(engine), _attempts(engine)) == before


def test_stale_worker_racing_a_new_claim_waits_and_changes_nothing(
    engine: Engine, sessions: sessionmaker[Session], event_id: uuid.UUID
) -> None:
    stale = _claim(sessions, event_id, EXPIRED)
    assert isinstance(stale, DeliveryClaim)

    def settle_stale() -> object:
        with sessions() as session:
            delivered = AttemptResult(duration_ms=1, http_status_code=200)
            status = DeliveryClaimer(session).settle(stale, delivered, timedelta(0))
            session.commit()
        return status

    with ThreadPoolExecutor(1) as pool, sessions() as newer:
        DeliveryClaimer(newer).claim(event_id, uuid.uuid4(), LEASE, 1, 1)  # holds the row lock
        racing = pool.submit(settle_stale)
        with pytest.raises(TimeoutError):
            racing.result(timeout=0.5)
        newer.commit()
        assert racing.result(timeout=5) is None

    assert _event(engine)["status"] == "processing"
    assert [a["status"] for a in _attempts(engine)] == ["lost", "started"]


# --- constraints ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("assignment", "constraint"),
    [
        ("status = 'unknown', completed_at = now()", "status_known"),
        ("status = 'failed'", "completed_unless_started"),
        ("completed_at = now()", "completed_unless_started"),
        ("attempt_number = 0", "numbers_positive"),
        ("response_body_excerpt = repeat('a', 4097)", "excerpt_length"),
    ],
)
def test_database_rejects_inconsistent_attempts(
    engine: Engine,
    sessions: sessionmaker[Session],
    event_id: uuid.UUID,
    assignment: str,
    constraint: str,
) -> None:
    _claim(sessions, event_id)

    with pytest.raises(IntegrityError, match=f"ck_delivery_attempts_{constraint}"):
        _execute(engine, f"UPDATE delivery_attempts SET {assignment}")  # noqa: S608


def test_database_knows_exactly_the_attempt_statuses(engine: Engine) -> None:
    with engine.connect() as conn:
        definition = conn.execute(
            text(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint"
                " WHERE conname = 'ck_delivery_attempts_status_known'"
            )
        ).scalar_one()
    assert set(definition.split("'")[1::2]) == {s.value for s in AttemptStatus}
