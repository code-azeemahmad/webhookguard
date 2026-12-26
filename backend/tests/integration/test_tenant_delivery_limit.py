"""The limit on each tenant's deliveries in progress (T044, ADR-029)."""

import json
import threading
import uuid
from collections.abc import Callable, Iterator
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
from app.modules.outbox.claims import OutboxClaimer
from app.workers.dispatcher import OutboxDispatcher
from tests.integration.seeding import seed_captures

pytestmark = pytest.mark.integration

NO_HOST_LIMIT = 1000  # tested in test_destination_host_limit.py
LEASE = timedelta(seconds=60)
RETRY_DELAY = timedelta(minutes=5)
Dispatch = Callable[..., list[uuid.UUID]]


@pytest.fixture
def engine(clean_database: str) -> Iterator[Engine]:
    sync_engine = create_sync_db_engine(Settings(app_env=AppEnv.TEST, database_url=clean_database))
    yield sync_engine
    sync_engine.dispose()


@pytest.fixture
def sessions(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
def dispatch(sessions: sessionmaker[Session]) -> Dispatch:
    """One pass; returns the events it sent."""

    def run(limit: int = 1, **kwargs: Any) -> list[uuid.UUID]:
        sent: list[uuid.UUID] = []
        OutboxDispatcher(sessions, sent.append, tenant_limit=limit, **kwargs).dispatch_once()
        return sent

    return run


def _execute(engine: Engine, sql: str) -> None:
    with engine.begin() as conn:
        conn.execute(text(sql))


def _start(
    sessions: sessionmaker[Session], event_id: uuid.UUID, lease: timedelta = LEASE
) -> DeliveryClaim:
    with sessions() as session:
        claim = DeliveryClaimer(session).claim(event_id, uuid.uuid4(), lease, 1, NO_HOST_LIMIT)
        session.commit()
    assert isinstance(claim, DeliveryClaim)
    return claim


def _finish(
    sessions: sessionmaker[Session], claim: DeliveryClaim, error_type: str | None = None
) -> None:
    with sessions() as session:
        result = AttemptResult(duration_ms=1, error_type=error_type)
        assert DeliveryClaimer(session).settle(claim, result, RETRY_DELAY) is not None
        session.commit()


@pytest.mark.parametrize("error_type", [None, "timeout"])
def test_next_event_waits_until_the_delivery_ends(
    clean_database: str,
    sessions: sessionmaker[Session],
    dispatch: Dispatch,
    error_type: str | None,
) -> None:
    first, second, third = seed_captures(clean_database, 3)

    assert dispatch() == [first]
    assert dispatch() == []  # still in the queue
    claim = _start(sessions, first)
    assert dispatch() == []  # being delivered
    _finish(sessions, claim, error_type)
    assert dispatch() == [second]  # at once, also when the first will be retried later

    _finish(sessions, _start(sessions, second))
    assert dispatch() == [third]


def test_limit_counts_queued_and_running_deliveries_together(
    clean_database: str, sessions: sessionmaker[Session], dispatch: Dispatch
) -> None:
    events = seed_captures(clean_database, 5)

    assert dispatch(limit=2) == events[:2]
    _start(sessions, events[0])
    assert dispatch(limit=2) == []
    assert dispatch(limit=3) == [events[2]]


def test_backlog_of_one_tenant_does_not_delay_the_others(
    clean_database: str, dispatch: Dispatch
) -> None:
    busy = seed_captures(clean_database, 20)
    second = seed_captures(clean_database, 2)
    third = seed_captures(clean_database, 2)

    # Turn by turn, oldest first within a turn, even when the batch is small.
    assert dispatch(limit=5, batch_size=4) == [busy[0], second[0], third[0], busy[1]]
    assert dispatch(limit=2) == [second[1], third[1]]


def test_dispatcher_says_when_records_are_held_back(
    clean_database: str, sessions: sessionmaker[Session]
) -> None:
    first, _ = seed_captures(clean_database, 2)
    dispatcher = OutboxDispatcher(sessions, lambda _: None, tenant_limit=1)

    assert dispatcher.dispatch_once().held_back
    assert dispatcher.dispatch_once().held_back
    _finish(sessions, _start(sessions, first))
    assert not dispatcher.dispatch_once().held_back  # sent the last one


def test_racing_dispatchers_do_not_exceed_the_limit(
    clean_database: str, sessions: sessionmaker[Session]
) -> None:
    seed_captures(clean_database, 30)
    sent: list[uuid.UUID] = []
    barrier = threading.Barrier(4, timeout=10)

    def drain() -> None:
        dispatcher = OutboxDispatcher(sessions, sent.append, tenant_limit=3)
        barrier.wait()
        for _ in range(5):
            dispatcher.dispatch_once()

    with ThreadPoolExecutor(4) as pool:
        for future in [pool.submit(drain) for _ in range(4)]:
            future.result(timeout=30)

    assert len(sent) == 3


def test_dispatchers_that_would_pick_different_records_wait_for_each_other(
    engine: Engine, clean_database: str, sessions: sessionmaker[Session]
) -> None:
    # Row locks alone only stop two dispatchers from claiming the same record.
    first, second = seed_captures(clean_database, 2)

    def claim() -> int:
        with sessions() as session:
            claimed = OutboxClaimer(session).claim(uuid.uuid4(), 10, LEASE, 1)
            session.commit()
            return len(claimed)

    with ThreadPoolExecutor(1) as pool, sessions() as session:
        [record] = OutboxClaimer(session).claim(uuid.uuid4(), 10, LEASE, 1)
        assert record.event_id == first
        _execute(  # now the second is the oldest
            engine,
            "UPDATE outbox SET available_at = now() - interval '1 hour'"  # noqa: S608
            f" WHERE event_id = '{second}'",
        )
        racing = pool.submit(claim)
        with pytest.raises(TimeoutError):
            racing.result(timeout=0.5)
        session.commit()

        assert racing.result(timeout=10) == 0


def test_claimed_records_count_before_they_are_sent(
    clean_database: str, sessions: sessionmaker[Session], dispatch: Dispatch
) -> None:
    first, second = seed_captures(clean_database, 2)
    token = uuid.uuid4()
    with sessions() as session:
        [record] = OutboxClaimer(session).claim(token, 1, LEASE, 1)
        session.commit()
    assert record.event_id == first
    assert dispatch() == []

    with sessions() as session:  # its broker call failed: not in progress any more
        OutboxClaimer(session).record_failure(token, record.id, "TimeoutError", LEASE)
        session.commit()
    assert dispatch() == [second]


def test_crashed_delivery_frees_its_place_when_the_lease_ends(
    engine: Engine, clean_database: str, sessions: sessionmaker[Session], dispatch: Dispatch
) -> None:
    first, second = seed_captures(clean_database, 2)
    assert dispatch() == [first]
    _start(sessions, first)
    _execute(
        engine,
        "UPDATE webhook_events SET lease_expires_at = now() + interval '1 s'"
        " WHERE status = 'processing'",
    )
    assert dispatch() == []
    _execute(
        engine,
        "UPDATE webhook_events SET lease_expires_at = statement_timestamp()"
        " WHERE status = 'processing'",
    )

    assert dispatch() == [second]


@pytest.mark.parametrize(
    "due",
    [
        "status = 'retry_scheduled', next_attempt_at = now() - interval '1 min'",
        "status = 'processing', claim_token = gen_random_uuid(),"
        " lease_expires_at = now() - interval '1 min'",
    ],
)
def test_message_for_a_retry_counts_until_it_is_used(
    engine: Engine, clean_database: str, dispatch: Dispatch, due: str
) -> None:
    first, second = seed_captures(clean_database, 2)
    assert dispatch() == [first]
    _execute(engine, f"UPDATE webhook_events SET {due} WHERE id = '{first}'")  # noqa: S608
    assert dispatch() == []

    # Sent before the event became due, so it led to the previous attempt.
    _execute(engine, "UPDATE outbox SET created_at = now() - interval '1 hour'")
    _execute(
        engine,
        "UPDATE outbox SET published_at = now() - interval '30 s' WHERE published_at IS NOT NULL",
    )
    due_now = due.replace("1 min", "10 s")
    _execute(engine, f"UPDATE webhook_events SET {due_now} WHERE id = '{first}'")  # noqa: S608
    assert dispatch() == [second]


def test_lost_message_blocks_the_tenant_for_a_limited_time(
    engine: Engine, clean_database: str, dispatch: Dispatch
) -> None:
    first, second = seed_captures(clean_database, 2)
    assert dispatch() == [first]
    _execute(engine, "UPDATE outbox SET created_at = now() - interval '1 hour'")
    for ago, expected in (("50 s", []), ("61 s", [second])):
        _execute(
            engine,
            f"UPDATE outbox SET published_at = now() - interval '{ago}'"  # noqa: S608
            " WHERE published_at IS NOT NULL",
        )
        assert dispatch() == expected


def test_several_messages_for_one_event_count_once(
    engine: Engine, clean_database: str, sessions: sessionmaker[Session], dispatch: Dispatch
) -> None:
    first, second = seed_captures(clean_database, 2)
    assert dispatch() == [first]
    _execute(
        engine,
        "INSERT INTO outbox (id, user_id, event_id, published_at)"
        " SELECT gen_random_uuid(), user_id, event_id, now() + interval '1 s' FROM outbox"
        " WHERE published_at IS NOT NULL",
    )

    assert dispatch(limit=2) == [second]


@pytest.mark.parametrize(
    "hold",
    ["UPDATE webhook_endpoints SET paused_at = now()", "UPDATE users SET is_active = false"],
)
def test_held_events_do_not_use_up_the_limit(
    engine: Engine, clean_database: str, dispatch: Dispatch, hold: str
) -> None:
    # Workers refuse them without a trace, so they would block the tenant until counted as lost.
    events = seed_captures(clean_database, 2)
    _execute(engine, hold)

    assert [dispatch(), dispatch()] == [[events[0]], [events[1]]]


# --- the worker's own check -----------------------------------------------------------------


def _try_claim(
    sessions: sessionmaker[Session], event_id: uuid.UUID, limit: int
) -> DeliveryClaim | ClaimRefusal:
    with sessions() as session:
        result = DeliveryClaimer(session).claim(event_id, uuid.uuid4(), LEASE, limit, NO_HOST_LIMIT)
        session.commit()
    return result


def test_worker_refuses_a_delivery_over_the_limit(
    engine: Engine, clean_database: str, sessions: sessionmaker[Session]
) -> None:
    first, second = seed_captures(clean_database, 2)
    other_tenant = seed_captures(clean_database, 1)[0]
    running = _start(sessions, first)

    assert _try_claim(sessions, second, 1) is ClaimRefusal.TENANT_BUSY
    with engine.connect() as conn:
        event = text("SELECT status, attempt_count FROM webhook_events WHERE id = :id")
        assert tuple(conn.execute(event, {"id": second}).one()) == ("pending", 0)
    assert isinstance(_try_claim(sessions, other_tenant, 1), DeliveryClaim)

    _finish(sessions, running)
    assert isinstance(_try_claim(sessions, second, 1), DeliveryClaim)


def test_worker_does_not_count_a_crashed_delivery(
    clean_database: str, sessions: sessionmaker[Session]
) -> None:
    first, second = seed_captures(clean_database, 2)
    _start(sessions, first, lease=timedelta(seconds=-1))

    assert isinstance(_try_claim(sessions, second, 1), DeliveryClaim)


def test_racing_workers_do_not_exceed_the_limit(
    clean_database: str, sessions: sessionmaker[Session]
) -> None:
    events = seed_captures(clean_database, 8)
    barrier = threading.Barrier(len(events), timeout=10)

    def race(event_id: uuid.UUID) -> DeliveryClaim | ClaimRefusal:
        barrier.wait()
        return _try_claim(sessions, event_id, 3)

    with ThreadPoolExecutor(len(events)) as pool:
        results = list(pool.map(race, events))

    assert sum(isinstance(r, DeliveryClaim) for r in results) == 3
    assert results.count(ClaimRefusal.TENANT_BUSY) == 5


def test_resuming_an_endpoint_does_not_release_its_queued_messages_at_once(
    engine: Engine, clean_database: str, sessions: sessionmaker[Session], dispatch: Dispatch
) -> None:
    # While it is paused its messages are not counted, so they pile up if all workers are busy.
    events = seed_captures(clean_database, 5)
    _execute(engine, "UPDATE webhook_endpoints SET paused_at = now()")
    queued = [event for _ in events for event in dispatch()]
    assert queued == events
    _execute(engine, "UPDATE webhook_endpoints SET paused_at = NULL")

    results = [_try_claim(sessions, event, 1) for event in queued]

    assert isinstance(results[0], DeliveryClaim)
    assert results[1:] == [ClaimRefusal.TENANT_BUSY] * 4


# --- cost -----------------------------------------------------------------------------------


def _rows_read(plan: dict[str, Any]) -> float:
    """Rows of the two large tables that the plan fetched, including those it then discarded."""
    own = 0.0
    if plan.get("Relation Name") in ("outbox", "webhook_events") and "Scan" in plan["Node Type"]:
        read = plan["Actual Rows"] + plan.get("Rows Removed by Filter", 0)
        own = read * plan["Actual Loops"]
    return own + sum(_rows_read(child) for child in plan.get("Plans", []))


def test_claim_reads_neither_the_backlog_nor_the_history(
    engine: Engine, clean_database: str, sessions: sessionmaker[Session]
) -> None:
    for _ in range(3):
        event = seed_captures(clean_database, 1)[0]
        _execute(
            engine,
            "WITH history AS (INSERT INTO webhook_events (id, user_id, endpoint_id, method,"  # noqa: S608
            " query_string, headers, body, dedupe_outcome, status, delivered_at, received_at,"
            " created_at) SELECT gen_random_uuid(), user_id, endpoint_id, method, query_string,"
            " headers, body, dedupe_outcome, 'delivered', now(), received_at, created_at"
            f" FROM webhook_events, generate_series(1, 3000) WHERE id = '{event}'"
            " RETURNING id, user_id)"
            " INSERT INTO outbox (id, user_id, event_id, created_at, published_at)"
            " SELECT gen_random_uuid(), user_id, id, now() - interval '1 day',"
            # A few were sent within the last minute.
            " now() - row_number() OVER () * interval '5 s' FROM history"
            " UNION ALL SELECT gen_random_uuid(), user_id, id, now() - interval '1 day', NULL"
            f" FROM webhook_events, generate_series(1, 3000) WHERE id = '{event}'",
        )
    _execute(engine, "ANALYZE")

    with sessions() as session:
        statement = OutboxClaimer.statement(uuid.uuid4(), 100, LEASE, 1)
        compiled = statement.compile(engine, compile_kwargs={"render_postcompile": True})
        plan = (
            session.connection()
            .exec_driver_sql(f"EXPLAIN (ANALYZE, FORMAT JSON) {compiled}", compiled.params)
            .scalar_one()
        )
        session.rollback()

    assert _rows_read(plan[0]["Plan"]) < 200, json.dumps(plan, indent=1)
