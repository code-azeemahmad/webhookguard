"""Sweeper: stalled events get back to a worker through the outbox (T035, ADR-027)."""

import json
import threading
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.common.config import AppEnv, Settings
from app.db.engine import create_sync_db_engine
from app.modules.delivery.claims import ClaimRefusal, DeliveryClaim, DeliveryClaimer
from app.modules.delivery.recovery import StalledEventRequeuer
from app.workers.dispatcher import OutboxDispatcher
from app.workers.sweeper import BATCH_SIZE, RESEND_AFTER, RESEND_MAX, Sweeper
from tests.integration.seeding import seed_captures

pytestmark = pytest.mark.integration

RACERS = 6
LIVE_CLAIM = (
    "status = 'processing', attempt_count = 1, claim_token = gen_random_uuid(),"
    " lease_expires_at = now() + interval '1 minute'"
)
CRASHED_CLAIM = LIVE_CLAIM.replace("+ interval '1 minute'", "- interval '1 second'")
DUE_RETRY = "status = 'retry_scheduled', next_attempt_at = now() - interval '1 second'"
LATER_RETRY = "status = 'retry_scheduled', next_attempt_at = now() + interval '1 hour'"


@pytest.fixture
def engine(clean_database: str) -> Iterator[Engine]:
    sync_engine = create_sync_db_engine(
        Settings(app_env=AppEnv.TEST, database_url=clean_database, db_pool_size=RACERS)
    )
    yield sync_engine
    sync_engine.dispose()


@pytest.fixture
def sessions(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
def event_id(clean_database: str) -> uuid.UUID:
    return seed_captures(clean_database, 1)[0]


Requeue = Callable[..., int]


@pytest.fixture
def requeue(sessions: sessionmaker[Session]) -> Requeue:
    def run(limit: int = BATCH_SIZE) -> int:
        with sessions() as session:
            count = StalledEventRequeuer(session).requeue(limit, RESEND_AFTER, RESEND_MAX)
            session.commit()
        return count

    return run


def _execute(engine: Engine, sql: str) -> None:
    with engine.begin() as conn:
        conn.execute(text(sql))


def _published(engine: Engine, ago: timedelta) -> None:
    """Every outbox record was handed to the broker ``ago``."""
    seconds = ago.total_seconds()
    _execute(
        engine,
        f"UPDATE outbox SET published_at = now() - interval '{seconds} seconds',"  # noqa: S608
        f" created_at = now() - interval '{seconds + 1} seconds'",
    )


def _waiting(engine: Engine) -> list[uuid.UUID]:
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT event_id FROM outbox WHERE published_at IS NULL"))
        return list(rows.scalars())


LONG_AGO = RESEND_AFTER + timedelta(seconds=30)
JUST_NOW = timedelta(seconds=0)


# --- which events ---------------------------------------------------------------------------


def test_lost_message_is_sent_again_after_the_deadline(
    engine: Engine, requeue: Requeue, event_id: uuid.UUID
) -> None:
    assert requeue() == 0  # not handed to the broker yet: the dispatcher will do it

    _published(engine, RESEND_AFTER - timedelta(seconds=30))
    assert requeue() == 0  # probably still queued

    _published(engine, LONG_AGO)
    assert requeue() == 1
    assert _waiting(engine) == [event_id]
    assert requeue() == 0  # one record at a time


def test_new_record_belongs_to_the_event_owner_and_is_due_now(
    engine: Engine, requeue: Requeue, event_id: uuid.UUID
) -> None:
    _published(engine, LONG_AGO)
    requeue()

    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT o.user_id = e.user_id, o.available_at <= now(), o.publish_attempts,"
                " o.claim_token IS NULL FROM outbox o JOIN webhook_events e ON e.id = o.event_id"
                " WHERE o.published_at IS NULL"
            )
        ).one()
    assert tuple(row) == (True, True, 0, True)


@pytest.mark.parametrize(
    ("state", "requeued"),
    [
        (CRASHED_CLAIM, 1),
        (DUE_RETRY, 1),
        (LIVE_CLAIM, 0),
        (LATER_RETRY, 0),
        ("status = 'delivered', delivered_at = now()", 0),
        ("status = 'dead'", 0),
        ("status = 'cancelled'", 0),
    ],
)
def test_state_decides_whether_an_event_is_stalled(
    engine: Engine, requeue: Requeue, event_id: uuid.UUID, state: str, requeued: int
) -> None:
    _published(engine, LONG_AGO)
    _execute(engine, f"UPDATE webhook_events SET {state}")  # noqa: S608

    assert requeue() == requeued


def _add_published(engine: Engine, ago: timedelta, copies: int) -> None:
    """More records of each event, all sent ``ago``."""
    seconds = ago.total_seconds()
    _execute(
        engine,
        "INSERT INTO outbox (id, user_id, event_id, created_at, available_at, published_at)"  # noqa: S608
        f" SELECT gen_random_uuid(), user_id, id, now() - interval '{seconds + 1} seconds', now(),"
        f" now() - interval '{seconds} seconds' FROM webhook_events, generate_series(1, {copies})",
    )


@pytest.mark.parametrize(
    ("already_sent", "wait"),
    [
        (1, RESEND_AFTER),
        (2, RESEND_AFTER * 2),
        (3, RESEND_AFTER * 4),
        (5, RESEND_MAX),
        (2000, RESEND_MAX),  # no overflow
    ],
)
def test_each_resend_waits_twice_as_long_up_to_a_limit(
    engine: Engine, requeue: Requeue, event_id: uuid.UUID, already_sent: int, wait: timedelta
) -> None:
    # A queue that is only slow must not fill up with duplicates.
    _execute(engine, "DELETE FROM outbox")
    _add_published(engine, wait - timedelta(seconds=30), already_sent)
    assert requeue() == 0

    _published(engine, wait + timedelta(seconds=30))
    assert requeue() == 1


def test_messages_of_earlier_attempts_do_not_lengthen_the_wait(
    engine: Engine, requeue: Requeue, event_id: uuid.UUID
) -> None:
    _execute(engine, "DELETE FROM outbox")
    _add_published(engine, timedelta(hours=2), 6)  # before the retry became due
    _execute(
        engine,
        "UPDATE webhook_events SET status = 'retry_scheduled',"
        " next_attempt_at = now() - interval '1 hour'",
    )
    _add_published(engine, LONG_AGO, 1)  # since then

    assert requeue() == 1


@pytest.mark.parametrize("state", [CRASHED_CLAIM, DUE_RETRY])
def test_message_sent_before_the_event_became_due_does_not_delay_it(
    engine: Engine, requeue: Requeue, event_id: uuid.UUID, state: str
) -> None:
    # The message that led to the crash or the failed attempt is recent, but already used.
    _published(engine, timedelta(seconds=10))
    _execute(engine, f"UPDATE webhook_events SET {state}")  # noqa: S608
    assert requeue() == 1

    _published(engine, JUST_NOW)  # one sent since then counts
    assert requeue() == 0


@pytest.mark.parametrize(
    ("hold", "resume"),
    [
        ("UPDATE webhook_endpoints SET paused_at = now()", "SET paused_at = NULL"),
        ("UPDATE users SET is_active = false", "SET is_active = true"),
    ],
)
@pytest.mark.parametrize("state", ["status = 'pending'", CRASHED_CLAIM, DUE_RETRY])
def test_held_events_wait_and_then_continue(
    engine: Engine, requeue: Requeue, event_id: uuid.UUID, hold: str, resume: str, state: str
) -> None:
    _published(engine, LONG_AGO)
    _execute(engine, f"UPDATE webhook_events SET {state}")  # noqa: S608
    _execute(engine, hold)
    assert requeue() == 0

    _execute(engine, hold.split(" SET ")[0] + " " + resume)
    assert requeue() == 1


@pytest.mark.parametrize("also", ["paused_at = now()", "paused_at = NULL"])
def test_events_of_deleted_endpoints_are_sent_on_to_be_cancelled(
    engine: Engine, requeue: Requeue, event_id: uuid.UUID, also: str
) -> None:
    _published(engine, LONG_AGO)
    _execute(engine, f"UPDATE webhook_endpoints SET deleted_at = now(), {also}")  # noqa: S608
    _execute(engine, "UPDATE users SET is_active = false")

    assert requeue() == 1


def test_event_whose_outbox_records_were_purged_is_still_found(
    engine: Engine, requeue: Requeue, event_id: uuid.UUID
) -> None:
    _execute(engine, "DELETE FROM outbox")

    assert requeue() == 1


def test_batch_is_bounded_and_held_events_do_not_block_others(
    engine: Engine, clean_database: str, requeue: Requeue
) -> None:
    held = seed_captures(clean_database, 3)
    _execute(engine, "UPDATE webhook_endpoints SET paused_at = now()")
    stalled = seed_captures(clean_database, 3)
    _published(engine, LONG_AGO)

    assert [requeue(limit=2), requeue(limit=2), requeue(limit=2)] == [2, 1, 0]
    assert sorted(_waiting(engine)) == sorted(stalled)
    assert not set(held) & set(_waiting(engine))


def _add_events(engine: Engine, like: uuid.UUID, state: str, count: int) -> None:
    """``count`` more events of the same endpoint, with no outbox record."""
    _execute(
        engine,
        "INSERT INTO webhook_events (id, user_id, endpoint_id, method, query_string, headers,"  # noqa: S608
        " body, dedupe_outcome, status, next_attempt_at, delivered_at, received_at, created_at)"
        " SELECT gen_random_uuid(), user_id, endpoint_id, method, query_string, headers, body,"
        f" dedupe_outcome, {state}, received_at, created_at"
        f" FROM webhook_events, generate_series(1, {count}) WHERE id = '{like}'",
    )


PENDING_ROW = "'pending', NULL, NULL"
DELIVERED_ROW = "'delivered', NULL, now()"
DUE_RETRY_ROW = "'retry_scheduled', now() - interval '1 day', NULL"


@pytest.mark.parametrize("backlog", [PENDING_ROW, DUE_RETRY_ROW])
@pytest.mark.parametrize("state", ["status = 'pending'", CRASHED_CLAIM, DUE_RETRY])
def test_one_tenants_backlog_does_not_delay_another(
    engine: Engine, clean_database: str, requeue: Requeue, backlog: str, state: str
) -> None:
    busy = seed_captures(clean_database, 1)[0]
    _add_events(engine, busy, backlog, 30)
    other = seed_captures(clean_database, 1)[0]
    _published(engine, LONG_AGO)
    _execute(engine, f"UPDATE webhook_events SET {state} WHERE id = '{other}'")  # noqa: S608

    assert requeue(limit=2) == 2
    assert other in _waiting(engine)


def test_due_work_goes_before_a_pending_backlog_of_the_same_tenant(
    engine: Engine, clean_database: str, requeue: Requeue
) -> None:
    due = seed_captures(clean_database, 5)
    _published(engine, LONG_AGO)
    _execute(engine, f"UPDATE webhook_events SET {DUE_RETRY}")  # noqa: S608
    _add_events(engine, due[0], PENDING_ROW, 30)

    assert requeue(limit=5) == 5
    assert sorted(_waiting(engine)) == sorted(due)


def test_parallel_sweepers_add_one_record(
    engine: Engine, requeue: Requeue, event_id: uuid.UUID
) -> None:
    _published(engine, LONG_AGO)
    barrier = threading.Barrier(RACERS)

    def race(_: int) -> int:
        barrier.wait(10)
        return requeue()

    with ThreadPoolExecutor(RACERS) as pool:
        assert sum(pool.map(race, range(RACERS))) == 1
    assert _waiting(engine) == [event_id]


def test_only_one_sweeper_works_at_a_time(
    engine: Engine, sessions: sessionmaker[Session], requeue: Requeue, event_id: uuid.UUID
) -> None:
    _published(engine, LONG_AGO)

    with sessions() as session:
        uncommitted = StalledEventRequeuer(session)
        assert uncommitted.requeue(BATCH_SIZE, RESEND_AFTER, RESEND_MAX) == 1
        assert requeue() == 0  # it cannot see the first one's record yet
        session.rollback()
    assert requeue() == 1  # the lock ended with the transaction


def test_sweep_changes_no_event(engine: Engine, requeue: Requeue, event_id: uuid.UUID) -> None:
    _published(engine, LONG_AGO)
    _execute(engine, f"UPDATE webhook_events SET {CRASHED_CLAIM}")  # noqa: S608

    def snapshot() -> str:
        with engine.connect() as conn:
            row = conn.execute(text("SELECT e::text FROM webhook_events e")).scalar_one()
        return str(row)

    before = snapshot()
    assert requeue() == 1
    assert snapshot() == before


def _event_rows_read(plan: dict[str, Any]) -> float:
    """Rows of webhook_events that the plan fetched, including those it then discarded."""
    own = 0.0
    if plan.get("Relation Name") == "webhook_events":
        read = plan["Actual Rows"] + plan.get("Rows Removed by Filter", 0)
        own = read * plan["Actual Loops"]
    return own + sum(_event_rows_read(child) for child in plan.get("Plans", []))


def test_sweep_does_not_read_held_or_finished_events(engine: Engine, clean_database: str) -> None:
    held = seed_captures(clean_database, 1)[0]
    _add_events(engine, held, PENDING_ROW, 5000)
    _execute(engine, "UPDATE webhook_endpoints SET paused_at = now()")
    active = seed_captures(clean_database, 1)[0]
    _add_events(engine, active, DELIVERED_ROW, 5000)
    _add_events(engine, active, PENDING_ROW, 5)
    _add_events(engine, active, DUE_RETRY_ROW, 5)
    _execute(engine, "ANALYZE")

    with Session(engine) as session:
        statement = StalledEventRequeuer(session).statement(BATCH_SIZE, RESEND_AFTER, RESEND_MAX)
        compiled = statement.compile(engine, compile_kwargs={"render_postcompile": True})
        plan = (
            session.connection()
            .exec_driver_sql(f"EXPLAIN (ANALYZE, FORMAT JSON) {compiled}", compiled.params)
            .scalar_one()
        )
        session.rollback()

    for status in ("pending", "retry_scheduled", "processing"):
        # EXPLAIN always knows the parameters. A reused plan does not, and can use a partial
        # index only if the query repeats its condition as a constant.
        assert f"status = '{status}'" in str(compiled)
    assert _event_rows_read(plan[0]["Plan"]) < 100, json.dumps(plan, indent=1)


# --- the whole recovery ---------------------------------------------------------------------


def test_crashed_attempt_recovers_through_the_normal_claim(
    engine: Engine, sessions: sessionmaker[Session], event_id: uuid.UUID, tmp_path: Path
) -> None:
    results: list[DeliveryClaim | ClaimRefusal] = []

    def deliver(target: uuid.UUID) -> None:
        with sessions() as session:
            claimer = DeliveryClaimer(session)
            results.append(claimer.claim(target, uuid.uuid4(), timedelta(seconds=60), 1, 1))
            session.commit()

    dispatcher = OutboxDispatcher(
        sessions, deliver, heartbeat_path=tmp_path / "dispatcher", tenant_limit=1
    )
    sweeper = Sweeper(sessions, heartbeat_path=tmp_path / "sweeper")

    dispatcher.dispatch_once()  # the worker claims, then dies
    deliver(event_id)  # Celery redelivers at once, but the lease is still live
    assert sweeper.sweep_once() == 0
    assert dispatcher.dispatch_once().published == 0

    _execute(engine, "UPDATE webhook_events SET lease_expires_at = now()")
    assert sweeper.sweep_once() == 1
    assert dispatcher.dispatch_once().published == 1

    first, redelivered, recovered = results
    assert isinstance(first, DeliveryClaim) and first.attempt_number == 1
    assert redelivered is ClaimRefusal.LEASED
    assert isinstance(recovered, DeliveryClaim) and recovered.attempt_number == 2


def test_event_that_keeps_crashing_ends_dead_and_is_left_alone(
    engine: Engine, sessions: sessionmaker[Session], event_id: uuid.UUID, tmp_path: Path
) -> None:
    _execute(engine, "UPDATE webhook_endpoints SET max_attempts = 2")

    def crash(target: uuid.UUID) -> None:
        with sessions() as session:
            DeliveryClaimer(session).claim(target, uuid.uuid4(), timedelta(seconds=-1), 1, 1)
            session.commit()

    dispatcher = OutboxDispatcher(
        sessions, crash, heartbeat_path=tmp_path / "dispatcher", tenant_limit=1
    )
    sweeper = Sweeper(sessions, heartbeat_path=tmp_path / "sweeper")
    dispatcher.dispatch_once()

    sweeps = []
    for _ in range(4):
        # The lease of a crashed attempt ends after its message was sent.
        _execute(
            engine,
            "UPDATE webhook_events SET lease_expires_at = clock_timestamp()"
            " WHERE status = 'processing'",
        )
        sweeps.append(sweeper.sweep_once())
        dispatcher.dispatch_once()

    assert sweeps == [1, 1, 0, 0]
    with engine.connect() as conn:
        state = conn.execute(text("SELECT status, attempt_count FROM webhook_events")).one()
    assert tuple(state) == ("dead", 2)
