"""The limit on deliveries in progress per destination host (T044, ADR-033)."""

import threading
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.common.config import AppEnv, Settings
from app.db.engine import create_sync_db_engine
from app.modules.delivery.claims import ClaimRefusal, DeliveryClaim, DeliveryClaimer
from app.modules.delivery.forwarding import AttemptResult
from app.workers.dispatcher import OutboxDispatcher
from app.workers.sweeper import Sweeper
from tests.integration.seeding import seed_captures

pytestmark = pytest.mark.integration

LEASE = timedelta(seconds=60)
NO_LIMIT = 1000


@pytest.fixture
def engine(clean_database: str) -> Iterator[Engine]:
    sync_engine = create_sync_db_engine(Settings(app_env=AppEnv.TEST, database_url=clean_database))
    yield sync_engine
    sync_engine.dispose()


@pytest.fixture
def sessions(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


def _execute(engine: Engine, sql: str, **params: Any) -> None:
    with engine.begin() as conn:
        conn.execute(text(sql), params)


def _event(engine: Engine, event_id: uuid.UUID) -> dict[str, Any]:
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT status, attempt_count, last_error,"
                " extract(epoch FROM next_attempt_at - now()) AS wait"
                " FROM webhook_events WHERE id = :id"
            ),
            {"id": event_id},
        ).one()
    return dict(row._mapping)


def _seed(engine: Engine, database_url: str, url: str) -> uuid.UUID:
    """One event of a new tenant whose endpoint sends to ``url``."""
    [event_id] = seed_captures(database_url, 1)
    _execute(
        engine,
        "UPDATE webhook_endpoints SET destination_url = :url"
        " WHERE id = (SELECT endpoint_id FROM webhook_events WHERE id = :id)",
        url=url,
        id=event_id,
    )
    return event_id


def _claim(
    sessions: sessionmaker[Session],
    event_id: uuid.UUID,
    limit: int = 1,
    lease: timedelta = LEASE,
) -> DeliveryClaim | ClaimRefusal:
    with sessions() as session:
        claimer = DeliveryClaimer(session)
        result = claimer.claim(event_id, uuid.uuid4(), lease, NO_LIMIT, limit)
        session.commit()
    return result


def _finish(sessions: sessionmaker[Session], claim: DeliveryClaim | ClaimRefusal) -> None:
    assert isinstance(claim, DeliveryClaim)
    with sessions() as session:
        assert DeliveryClaimer(session).settle(claim, AttemptResult(duration_ms=1), None)
        session.commit()


@pytest.mark.parametrize(
    "url",
    [
        "https://r.example.com/other?a=b",
        "https://r.example.com",
        "https://r.example.com:8443/h",
        "https://r.example.com?x=https://elsewhere.example.com/",
    ],
)
def test_customers_share_the_limit_of_a_host(
    engine: Engine, clean_database: str, sessions: sessionmaker[Session], url: str
) -> None:
    first = _seed(engine, clean_database, "https://r.example.com/h")
    second = _seed(engine, clean_database, url)
    running = _claim(sessions, first)

    assert _claim(sessions, second) is ClaimRefusal.HOST_BUSY

    event = _event(engine, second)
    assert (event["status"], event["attempt_count"]) == ("retry_scheduled", 0)
    assert event["last_error"] is None
    assert 3 < event["wait"] <= 15

    _finish(sessions, running)
    _execute(engine, "UPDATE webhook_events SET next_attempt_at = now() WHERE id = :id", id=second)
    assert isinstance(_claim(sessions, second), DeliveryClaim)


@pytest.mark.parametrize(
    "url",
    [
        "https://s.example.com/r.example.com",
        "https://example.com/h",
        "https://[2606:4700::1111]:8443/h",
    ],
)
def test_other_hosts_are_not_held_up(
    engine: Engine, clean_database: str, sessions: sessionmaker[Session], url: str
) -> None:
    _claim(sessions, _seed(engine, clean_database, "https://r.example.com/h"))

    assert isinstance(_claim(sessions, _seed(engine, clean_database, url)), DeliveryClaim)


def test_ipv6_addresses_are_told_apart(
    engine: Engine, clean_database: str, sessions: sessionmaker[Session]
) -> None:
    urls = [
        "https://[2606:4700::1111]/h",
        "https://[2606:4700::1111]:8443/",
        "https://[2606:4700::1001]/h",
    ]
    first, same, other = (_seed(engine, clean_database, url) for url in urls)
    _claim(sessions, first)

    assert _claim(sessions, same) is ClaimRefusal.HOST_BUSY
    assert isinstance(_claim(sessions, other), DeliveryClaim)


def test_higher_limit_allows_more(
    engine: Engine, clean_database: str, sessions: sessionmaker[Session]
) -> None:
    events = [_seed(engine, clean_database, "https://r.example.com/h") for _ in range(3)]

    results = [_claim(sessions, event, limit=2) for event in events]

    assert [isinstance(r, DeliveryClaim) for r in results] == [True, True, False]


def test_crashed_delivery_does_not_block_the_host(
    engine: Engine, clean_database: str, sessions: sessionmaker[Session]
) -> None:
    first = _seed(engine, clean_database, "https://r.example.com/h")
    second = _seed(engine, clean_database, "https://r.example.com/h")
    _claim(sessions, first, lease=timedelta(seconds=-1))

    assert isinstance(_claim(sessions, second), DeliveryClaim)


@pytest.mark.parametrize("state", ["retry", "crashed"])
def test_events_that_were_tried_before_wait_too(
    engine: Engine, clean_database: str, sessions: sessionmaker[Session], state: str
) -> None:
    waiting = _seed(engine, clean_database, "https://r.example.com/h")
    _claim(sessions, waiting, lease=timedelta(seconds=-1))
    if state == "retry":
        _execute(
            engine,
            "UPDATE webhook_events SET status = 'retry_scheduled', claim_token = NULL,"
            " lease_expires_at = NULL, next_attempt_at = now(), last_error = 'http_503'",
        )
    _claim(sessions, _seed(engine, clean_database, "https://r.example.com/h"))

    assert _claim(sessions, waiting) is ClaimRefusal.HOST_BUSY

    event = _event(engine, waiting)
    assert (event["status"], event["attempt_count"]) == ("retry_scheduled", 1)
    assert event["last_error"] == ("http_503" if state == "retry" else "worker_lost")
    with engine.connect() as conn:
        attempts = conn.execute(
            text("SELECT status FROM delivery_attempts WHERE event_id = :id"), {"id": waiting}
        ).scalars()
        assert list(attempts) == ["started" if state == "retry" else "lost"]


def test_racing_workers_do_not_exceed_the_limit(
    engine: Engine, clean_database: str, sessions: sessionmaker[Session]
) -> None:
    events = [_seed(engine, clean_database, "https://r.example.com/h") for _ in range(6)]
    barrier = threading.Barrier(len(events), timeout=10)

    def race(event_id: uuid.UUID) -> DeliveryClaim | ClaimRefusal:
        barrier.wait()
        return _claim(sessions, event_id, limit=2)

    with ThreadPoolExecutor(len(events)) as pool:
        results = list(pool.map(race, events))

    assert sum(isinstance(r, DeliveryClaim) for r in results) == 2
    assert results.count(ClaimRefusal.HOST_BUSY) == 4


def test_waiting_event_frees_its_customers_place_and_comes_back(
    engine: Engine, clean_database: str, sessions: sessionmaker[Session], tmp_path: Any
) -> None:
    blocker = _seed(engine, clean_database, "https://r.example.com/h")
    first, second = seed_captures(clean_database, 2)  # the same host
    sent: list[uuid.UUID] = []

    def dispatch() -> list[uuid.UUID]:
        sent.clear()
        OutboxDispatcher(sessions, sent.append, tenant_limit=1).dispatch_once()
        return list(sent)

    assert set(dispatch()) == {blocker, first}
    running = _claim(sessions, blocker)
    assert _claim(sessions, first) is ClaimRefusal.HOST_BUSY
    assert dispatch() == [second]  # the first one's wait does not hold up the rest

    _finish(sessions, running)
    _finish(sessions, _claim(sessions, second))
    sweeper = Sweeper(sessions, heartbeat_path=tmp_path / "heartbeat")
    assert sweeper.sweep_once() == 0  # not due yet
    # Its message was sent before that.
    _execute(engine, "UPDATE outbox SET created_at = now() - interval '1 hour'")
    _execute(
        engine,
        "UPDATE outbox SET published_at = now() - interval '10 s' WHERE published_at IS NOT NULL",
    )
    _execute(engine, "UPDATE webhook_events SET next_attempt_at = now() WHERE id = :id", id=first)
    assert sweeper.sweep_once() == 1
    assert dispatch() == [first]
    assert isinstance(_claim(sessions, first), DeliveryClaim)
