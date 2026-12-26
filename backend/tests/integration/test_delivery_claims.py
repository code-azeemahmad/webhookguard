"""Atomic delivery claims on real PostgreSQL (T030, ADR-025)."""

import logging
import threading
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.common.config import AppEnv, Settings
from app.db.engine import create_sync_db_engine
from app.modules.delivery.claims import ClaimRefusal, DeliveryClaim, DeliveryClaimer
from app.workers.delivery import DeliveryProcessor
from tests.integration.seeding import seed_captures

pytestmark = pytest.mark.integration

LEASE = timedelta(seconds=60)
EXPIRED = timedelta(seconds=-1)  # a lease that has already run out: no sleeping
RACERS = 8
STATE_COLUMNS = (
    "status, current_generation, attempt_count, next_attempt_at, claim_token, lease_expires_at"
)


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


Claim = Callable[..., DeliveryClaim | ClaimRefusal]


@pytest.fixture
def claim(sessions: sessionmaker[Session], event_id: uuid.UUID) -> Claim:
    def run(lease: timedelta = LEASE, target: uuid.UUID = event_id) -> DeliveryClaim | ClaimRefusal:
        with sessions() as session:
            result = DeliveryClaimer(session).claim(target, uuid.uuid4(), lease)
            session.commit()
        return result

    return run


def _release(sessions: sessionmaker[Session], claim: DeliveryClaim) -> bool:
    with sessions() as session:
        released = DeliveryClaimer(session).release(claim)
        session.commit()
    return released


def _state(engine: Engine) -> dict[str, Any]:
    with engine.connect() as conn:
        row = conn.execute(text(f"SELECT {STATE_COLUMNS} FROM webhook_events")).one()  # noqa: S608
    return dict(row._mapping)


def _execute(engine: Engine, sql: str) -> None:
    with engine.begin() as conn:
        conn.execute(text(sql))


def _claimed(result: DeliveryClaim | ClaimRefusal) -> DeliveryClaim:
    assert isinstance(result, DeliveryClaim), result
    return result


# --- claiming -------------------------------------------------------------------------------


def test_new_event_is_claimed_with_tenant_from_the_row(
    engine: Engine, claim: Claim, event_id: uuid.UUID
) -> None:
    assert _state(engine) == {
        "status": "pending",
        "current_generation": 1,
        "attempt_count": 0,
        "next_attempt_at": None,
        "claim_token": None,
        "lease_expires_at": None,
    }

    claimed = _claimed(claim())

    with engine.connect() as conn:
        owner, lease_left = conn.execute(
            text(
                "SELECT user_id, extract(epoch FROM lease_expires_at - statement_timestamp())"
                " FROM webhook_events"
            )
        ).one()
    assert (claimed.event_id, claimed.tenant.tenant_id) == (event_id, owner)
    assert (claimed.generation, claimed.attempt_number) == (1, 1)
    assert 50 < lease_left <= 60
    state = _state(engine)
    assert (state["status"], state["attempt_count"]) == ("processing", 1)
    assert state["claim_token"] == claimed.token


@pytest.mark.parametrize("crashed_first", [False, True])
def test_racing_workers_produce_exactly_one_claim(
    engine: Engine, claim: Claim, crashed_first: bool
) -> None:
    if crashed_first:  # the path the sweeper (T035) will race workers on
        claim(EXPIRED)
    barrier = threading.Barrier(RACERS)

    def race(_: int) -> DeliveryClaim | ClaimRefusal:
        barrier.wait(10)
        return claim()

    with ThreadPoolExecutor(RACERS) as pool:
        results = list(pool.map(race, range(RACERS)))

    refused = [r for r in results if not isinstance(r, DeliveryClaim)]
    assert len(refused) == RACERS - 1
    # Locked by the winner, or already leased to it.
    assert set(refused) <= {ClaimRefusal.UNAVAILABLE, ClaimRefusal.LEASED}
    assert _state(engine)["attempt_count"] == (2 if crashed_first else 1)


def test_event_locked_by_another_transaction_is_skipped_without_waiting(
    engine: Engine, sessions: sessionmaker[Session], claim: Claim, event_id: uuid.UUID
) -> None:
    with sessions() as holder:
        DeliveryClaimer(holder).claim(event_id, uuid.uuid4(), LEASE)  # not committed
        with sessions() as session:
            # Waiting would hit this timeout and raise instead of returning.
            session.execute(text("SET LOCAL lock_timeout = '500ms'"))
            result = DeliveryClaimer(session).claim(event_id, uuid.uuid4(), LEASE)
        assert result is ClaimRefusal.UNAVAILABLE
        holder.rollback()  # the worker died before committing: nothing was consumed

    assert _state(engine)["attempt_count"] == 0
    assert _claimed(claim()).attempt_number == 1


def test_forged_event_id_changes_nothing(engine: Engine, claim: Claim) -> None:
    before = _state(engine)

    assert claim(target=uuid.uuid4()) is ClaimRefusal.UNAVAILABLE
    assert _state(engine) == before


def test_replayed_message_does_not_disturb_a_live_claim(engine: Engine, claim: Claim) -> None:
    claim()
    before = _state(engine)

    assert claim() is ClaimRefusal.LEASED
    assert _state(engine) == before


@pytest.mark.parametrize("status", ["delivered", "dead", "cancelled"])
def test_terminal_events_are_never_claimed(engine: Engine, claim: Claim, status: str) -> None:
    _execute(engine, f"UPDATE webhook_events SET status = '{status}'")  # noqa: S608
    _execute(engine, "UPDATE webhook_endpoints SET deleted_at = now()")
    before = _state(engine)

    assert claim() is ClaimRefusal.TERMINAL
    assert _state(engine) == before


def test_scheduled_retry_is_claimed_only_when_due(engine: Engine, claim: Claim) -> None:
    _execute(
        engine,
        "UPDATE webhook_events SET status = 'retry_scheduled', attempt_count = 1,"
        " next_attempt_at = now() + interval '1 hour'",
    )
    assert claim() is ClaimRefusal.NOT_DUE

    _execute(engine, "UPDATE webhook_events SET next_attempt_at = now() - interval '1 second'")

    assert _claimed(claim()).attempt_number == 2
    assert _state(engine)["next_attempt_at"] is None


# --- crashes and leases ---------------------------------------------------------------------


def test_expired_lease_is_reclaimed_and_the_stale_worker_changes_nothing(
    engine: Engine, sessions: sessionmaker[Session], claim: Claim
) -> None:
    crashed = _claimed(claim(EXPIRED))

    current = _claimed(claim())

    assert (current.generation, current.attempt_number) == (1, 2)
    assert current.token != crashed.token
    before = _state(engine)
    assert _release(sessions, crashed) is False
    assert _state(engine) == before


def test_repeated_crashes_end_in_dead(engine: Engine, claim: Claim) -> None:
    _execute(engine, "UPDATE webhook_endpoints SET max_attempts = 3")

    assert [_claimed(claim(EXPIRED)).attempt_number for _ in range(3)] == [1, 2, 3]

    assert claim() is ClaimRefusal.EXHAUSTED
    state = _state(engine)
    assert (state["status"], state["attempt_count"]) == ("dead", 3)
    assert state["claim_token"] is None and state["lease_expires_at"] is None
    assert claim() is ClaimRefusal.TERMINAL


# --- release --------------------------------------------------------------------------------


def test_release_refunds_the_attempt(
    engine: Engine, sessions: sessionmaker[Session], claim: Claim
) -> None:
    before = _state(engine)
    first = _claimed(claim())

    assert _release(sessions, first) is True
    assert _state(engine) == before
    assert _release(sessions, first) is False  # no longer the holder

    assert _claimed(claim()).attempt_number == 1


def test_release_from_an_older_generation_changes_nothing(
    engine: Engine, sessions: sessionmaker[Session], claim: Claim
) -> None:
    claimed = _claimed(claim())
    _execute(engine, "UPDATE webhook_events SET current_generation = 2")

    assert _release(sessions, claimed) is False
    assert _state(engine)["status"] == "processing"


# --- endpoint state -------------------------------------------------------------------------


@pytest.mark.parametrize("crashed_first", [False, True])
def test_paused_endpoint_holds_the_event_until_resume(
    engine: Engine, claim: Claim, crashed_first: bool
) -> None:
    if crashed_first:
        claim(EXPIRED)
    _execute(engine, "UPDATE webhook_endpoints SET paused_at = now()")
    before = _state(engine)

    assert claim() is ClaimRefusal.PAUSED
    assert _state(engine) == before

    _execute(engine, "UPDATE webhook_endpoints SET paused_at = NULL")
    assert _claimed(claim()).attempt_number == (2 if crashed_first else 1)


@pytest.mark.parametrize(
    "prepare",
    [
        "UPDATE webhook_events SET status = 'pending'",
        "UPDATE webhook_events SET status = 'retry_scheduled',"
        " next_attempt_at = now() + interval '1 hour'",
        "UPDATE webhook_events SET status = 'processing', claim_token = gen_random_uuid(),"
        " lease_expires_at = now() - interval '1 second'",
        # Deleted wins over paused: the event must not be held forever.
        "UPDATE webhook_endpoints SET paused_at = now()",
    ],
)
def test_deleted_endpoint_cancels_undelivered_events(
    engine: Engine, claim: Claim, prepare: str
) -> None:
    _execute(engine, prepare)
    _execute(engine, "UPDATE webhook_endpoints SET deleted_at = now()")

    assert claim() is ClaimRefusal.CANCELLED
    state = _state(engine)
    assert state["status"] == "cancelled"
    assert state["claim_token"] is None and state["next_attempt_at"] is None


@pytest.mark.parametrize("crashed_first", [False, True])
def test_deactivated_account_holds_the_event_until_reactivation(
    engine: Engine, claim: Claim, crashed_first: bool
) -> None:
    if crashed_first:
        claim(EXPIRED)
    _execute(engine, "UPDATE users SET is_active = false")
    before = _state(engine)

    assert claim() is ClaimRefusal.ACCOUNT_INACTIVE
    assert _state(engine) == before

    _execute(engine, "UPDATE users SET is_active = true")
    assert _claimed(claim()).attempt_number == (2 if crashed_first else 1)


def test_used_up_attempts_do_not_become_dead_while_the_account_is_inactive(
    engine: Engine, claim: Claim
) -> None:
    _execute(engine, "UPDATE webhook_endpoints SET max_attempts = 1")
    claim(EXPIRED)
    _execute(engine, "UPDATE users SET is_active = false")

    assert claim() is ClaimRefusal.ACCOUNT_INACTIVE
    assert _state(engine)["status"] == "processing"


def test_deleted_endpoint_is_cancelled_even_if_the_account_is_inactive(
    engine: Engine, claim: Claim
) -> None:
    _execute(engine, "UPDATE users SET is_active = false")
    _execute(engine, "UPDATE webhook_endpoints SET deleted_at = now()")

    assert claim() is ClaimRefusal.CANCELLED


def test_deleting_the_endpoint_does_not_interrupt_a_live_attempt(
    engine: Engine, claim: Claim
) -> None:
    claim()
    _execute(engine, "UPDATE webhook_endpoints SET deleted_at = now()")

    assert claim() is ClaimRefusal.LEASED
    assert _state(engine)["status"] == "processing"


# --- constraints ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("assignment", "constraint"),
    [
        ("status = 'unknown'", "status_known"),
        ("status = 'processing'", "claim_iff_processing"),
        ("claim_token = gen_random_uuid()", "claim_iff_processing"),
        ("lease_expires_at = now()", "claim_iff_processing"),
        ("status = 'processing', claim_token = gen_random_uuid()", "claim_iff_processing"),
        ("status = 'retry_scheduled'", "next_attempt_iff_scheduled"),
        ("next_attempt_at = now()", "next_attempt_iff_scheduled"),
        ("attempt_count = -1", "attempt_count_non_negative"),
        ("current_generation = 0", "generation_positive"),
    ],
)
def test_database_rejects_inconsistent_state(
    engine: Engine, event_id: uuid.UUID, assignment: str, constraint: str
) -> None:
    with pytest.raises(IntegrityError, match=f"ck_webhook_events_{constraint}"):
        _execute(engine, f"UPDATE webhook_events SET {assignment}")  # noqa: S608


# --- worker ---------------------------------------------------------------------------------


def test_worker_leaves_the_event_pending_until_there_is_a_transport(
    engine: Engine,
    sessions: sessionmaker[Session],
    event_id: uuid.UUID,
    caplog: pytest.LogCaptureFixture,
) -> None:
    before = _state(engine)

    with caplog.at_level(logging.INFO, logger="app.workers.delivery"):
        DeliveryProcessor(sessions)(event_id)

    # Without this, a processor that did nothing would pass too.
    assert [r.msg for r in caplog.records] == ["delivery_claimed", "delivery_released"]
    assert _state(engine) == before
