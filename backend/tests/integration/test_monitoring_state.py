"""What the monitor reads from PostgreSQL (T060, ADR-042)."""

import uuid
from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from app.common.config import AppEnv, Settings
from app.db.engine import create_sync_db_engine
from app.modules.monitoring import state
from app.modules.monitoring.state import DeliverySnapshot, DeliveryStateReader
from tests.integration.seeding import seed_captures

pytestmark = pytest.mark.integration

DUE_RETRY = "status = 'retry_scheduled', next_attempt_at = now() - interval '20 minutes'"
LATER_RETRY = "status = 'retry_scheduled', next_attempt_at = now() + interval '1 hour'"
CLAIMED = "status = 'processing', attempt_count = 1, claim_token = gen_random_uuid()"
LIVE = f"{CLAIMED}, lease_expires_at = now() + interval '1 minute'"
CRASHED = f"{CLAIMED}, lease_expires_at = now() - interval '10 minutes'"


@pytest.fixture
def engine(clean_database: str) -> Iterator[Engine]:
    sync_engine = create_sync_db_engine(Settings(app_env=AppEnv.TEST, database_url=clean_database))
    yield sync_engine
    sync_engine.dispose()


def _execute(engine: Engine, sql: str, **values: object) -> None:
    with engine.begin() as conn:
        conn.execute(text(sql), values)


def _set(engine: Engine, event_id: uuid.UUID, state: str) -> None:
    _execute(engine, f"UPDATE webhook_events SET {state} WHERE id = :id", id=event_id)  # noqa: S608


def _read(engine: Engine) -> DeliverySnapshot:
    with Session(engine) as session:
        return DeliveryStateReader(session).read()


def test_an_empty_system(engine: Engine) -> None:
    snapshot = _read(engine)

    assert snapshot.due == {"pending": 0, "retry_scheduled": 0, "processing": 0}
    assert snapshot.attempts == {"succeeded": 0, "failed": 0, "lost": 0, "not_sent": 0}
    assert snapshot.durations == {}
    assert snapshot.last_attempt_seconds == float("inf")  # none ever: "no delivery" can alert
    assert (snapshot.outbox_waiting, snapshot.outbox_oldest_seconds) == (0, 0)
    assert 0 < snapshot.database_connections < snapshot.database_connections_max


def test_events_are_counted_by_what_they_wait_for(engine: Engine, clean_database: str) -> None:
    ids = seed_captures(clean_database, 7)
    states = [DUE_RETRY, LATER_RETRY, LIVE, CRASHED, "status = 'dead'"]
    for event_id, wanted in zip(ids, states, strict=False):
        _set(engine, event_id, wanted)

    snapshot = _read(engine)

    assert snapshot.due == {"pending": 2, "retry_scheduled": 1, "processing": 1}
    assert (snapshot.scheduled, snapshot.in_progress, snapshot.dead) == (1, 1, 1)
    assert snapshot.outbox_waiting == 7
    # Queued again: it waits for its turn, which is no fault of ours.
    assert snapshot.oldest_expired_lease_seconds == 0

    _execute(engine, "UPDATE outbox SET published_at = now() + interval '1 second'")
    assert 599 < _read(engine).oldest_expired_lease_seconds < 660


@pytest.mark.parametrize(
    "hold",
    [
        "UPDATE webhook_endpoints SET paused_at = now()",
        "UPDATE webhook_endpoints SET deleted_at = now()",
        "UPDATE users SET is_active = false",
    ],
)
def test_held_events_are_not_due(engine: Engine, clean_database: str, hold: str) -> None:
    ids = seed_captures(clean_database, 3)
    _set(engine, ids[0], DUE_RETRY)
    _set(engine, ids[1], CRASHED)
    _execute(engine, "UPDATE outbox SET published_at = now() + interval '1 second'")
    _execute(engine, hold)

    snapshot = _read(engine)

    assert sum(snapshot.due.values()) == 0
    assert snapshot.oldest_expired_lease_seconds == 0
    assert snapshot.customers_waiting_long == 0


def test_customers_are_counted_once_however_long_their_queue(
    engine: Engine, clean_database: str
) -> None:
    waiting, _recent = seed_captures(clean_database, 3), seed_captures(clean_database, 2)
    _set(engine, waiting[0], DUE_RETRY)
    for event_id in waiting[1:]:
        _set(engine, event_id, "received_at = now() - interval '16 minutes'")

    assert _read(engine).customers_waiting_long == 1


def test_recent_attempts(engine: Engine, clean_database: str) -> None:
    [event_id] = seed_captures(clean_database, 1)
    insert = (
        "INSERT INTO delivery_attempts (id, user_id, event_id, generation, attempt_number, status,"
        " started_at, completed_at, duration_ms) SELECT gen_random_uuid(), user_id, id, 1, :n,"
        " :status, now() - interval '1 hour', now() - make_interval(secs => :ago), :ms"
        " FROM webhook_events WHERE id = :id"
    )
    rows = [("succeeded", 60, 100), ("failed", 30, 300), ("not_sent", 1, None), ("lost", 1, None)]
    for n, (status, ago, ms) in enumerate([*rows, ("succeeded", 400, 9000)], start=1):
        _execute(engine, insert, n=n, status=status, ago=ago, ms=ms, id=event_id)

    snapshot = _read(engine)

    assert snapshot.attempts == {"succeeded": 1, "failed": 1, "lost": 1, "not_sent": 1}
    assert snapshot.durations["0.5"] == pytest.approx(0.2)
    # Requests that were sent: our own failures do not count as deliveries.
    assert 29 < snapshot.last_attempt_seconds < 60


def test_a_long_backlog_is_cut_short_and_a_held_one_never_read(
    engine: Engine, clean_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy.dialects import postgresql

    monkeypatch.setattr(state, "MAX_PENDING_PER_ENDPOINT", 2)
    monkeypatch.setattr(state, "MAX_OUTBOX", 3)
    seed_captures(clean_database, 4)

    snapshot = _read(engine)
    assert (snapshot.due["pending"], snapshot.outbox_waiting) == (2, 3)

    _execute(engine, "UPDATE webhook_endpoints SET paused_at = now()")
    with Session(engine) as session:
        query = DeliveryStateReader._pending().compile(
            dialect=postgresql.dialect(),  # type: ignore[no-untyped-call]
            compile_kwargs={"literal_binds": True},
        )
        session.execute(text("SET LOCAL enable_seqscan = off"))
        plan = "\n".join(session.execute(text(f"EXPLAIN ANALYZE {query}")).scalars())
    [scan] = [line for line in plan.splitlines() if "on webhook_events" in line]
    assert "never executed" in scan, plan
