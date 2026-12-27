"""Old webhooks, audit records and ended sessions are deleted (ADR-050, ADR-051)."""

import json
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from prometheus_client import CollectorRegistry
from sqlalchemy import Engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.common.config import AppEnv, Settings
from app.db.engine import create_sync_db_engine
from app.modules.events.retention import ExpiredEventPurger
from app.workers.sweeper import Sweeper, SweeperMetrics
from tests.integration.seeding import seed_captures

pytestmark = pytest.mark.integration

KEEP = timedelta(days=30)
BEING_SENT = (
    "status = 'processing', attempt_count = 1, claim_token = gen_random_uuid(),"
    " lease_expires_at = now() + interval '1 minute'"
)


@pytest.fixture
def engine(clean_database: str) -> Iterator[Engine]:
    sync_engine = create_sync_db_engine(Settings(app_env=AppEnv.TEST, database_url=clean_database))
    yield sync_engine
    sync_engine.dispose()


def _received(engine: Engine, event_id: uuid.UUID, days_ago: float, changes: str = "") -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE webhook_events SET received_at = now() - make_interval(secs => :s)"  # noqa: S608
                f"{', ' + changes if changes else ''} WHERE id = :id"
            ),
            {"s": days_ago * 86_400, "id": event_id},
        )


def _purge(engine: Engine, limit: int = 100) -> int:
    with Session(engine) as session:
        deleted = ExpiredEventPurger(session).purge(KEEP, limit)
        session.commit()
    return deleted.total()


def _left(engine: Engine, table: str = "webhook_events", column: str = "id") -> set[uuid.UUID]:
    with engine.connect() as conn:
        return set(conn.execute(text(f"SELECT {column} FROM {table}")).scalars())  # noqa: S608


def test_deletes_events_older_than_the_period_and_keeps_the_others(
    engine: Engine, clean_database: str
) -> None:
    old, recent = seed_captures(clean_database, 2)
    _received(engine, old, 30.01)
    _received(engine, recent, 29.99)

    assert _purge(engine) == 1
    assert _left(engine) == {recent}
    assert _left(engine, "outbox", "event_id") == {recent}


def test_attempts_go_with_their_event(engine: Engine, clean_database: str) -> None:
    old, recent = seed_captures(clean_database, 2)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO delivery_attempts (id, user_id, event_id, generation, attempt_number,"
                " status, started_at) SELECT gen_random_uuid(), user_id, id, 1, 1, 'started', now()"
                " FROM webhook_events"
            )
        )
    _received(engine, old, 31)

    _purge(engine)

    assert _left(engine, "delivery_attempts", "event_id") == {recent}


@pytest.mark.parametrize(
    "state",
    [
        "status = 'pending'",  # for example, held because the endpoint is paused
        "status = 'dead'",
        "status = 'delivered', delivered_at = now()",
        "status = 'retry_scheduled', next_attempt_at = now() + interval '1 hour'",
        BEING_SENT.replace("+ interval '1 minute'", "- interval '1 second'"),  # worker crashed
    ],
)
def test_the_period_holds_for_every_state(engine: Engine, clean_database: str, state: str) -> None:
    _received(engine, seed_captures(clean_database, 1)[0], 31, state)

    assert _purge(engine) == 1


def test_an_event_that_is_being_sent_waits(engine: Engine, clean_database: str) -> None:
    event_id = seed_captures(clean_database, 1)[0]
    _received(engine, event_id, 31, BEING_SENT)

    assert _purge(engine) == 0
    assert _left(engine) == {event_id}


def test_an_event_claimed_during_the_deletion_stays(engine: Engine, clean_database: str) -> None:
    event_id = seed_captures(clean_database, 1)[0]
    _received(engine, event_id, 31)
    waiting = text("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'")

    with ThreadPoolExecutor(1) as pool, engine.connect() as worker, engine.connect() as observer:
        worker.execute(text(f"UPDATE webhook_events SET {BEING_SENT}"))  # noqa: S608
        purge = pool.submit(_purge, engine)  # has found the event, and waits for its lock
        deadline = time.monotonic() + 10
        while not observer.execute(waiting).scalar_one() and time.monotonic() < deadline:
            observer.rollback()
            time.sleep(0.05)
        assert not purge.done()
        worker.commit()
        assert purge.result(timeout=10) == 0

    assert _left(engine) == {event_id}


def test_deletes_the_oldest_first_and_not_more_than_the_limit(
    engine: Engine, clean_database: str
) -> None:
    events = seed_captures(clean_database, 3)
    for days, event_id in enumerate(events, start=31):
        _received(engine, event_id, days)

    assert _purge(engine, limit=2) == 2
    assert _left(engine) == {events[0]}


def test_the_sweeper_deletes_several_batches_in_one_round(
    engine: Engine,
    clean_database: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr("app.workers.sweeper.PURGE_BATCH_SIZE", 2)
    *old, recent = seed_captures(clean_database, 6)
    for event_id in old:
        _received(engine, event_id, 31)
    sweeper = Sweeper(sessionmaker(engine), keep_events=KEEP, heartbeat_path=tmp_path / "beat")

    with caplog.at_level("INFO"):
        assert sweeper.purge() == 5

    assert _left(engine) == {recent}
    logged = [record for record in caplog.records if record.message == "events_deleted"]
    assert [record.count for record in logged] == [5]  # type: ignore[attr-defined]
    assert str(old[0]) not in json.dumps([record.getMessage() for record in caplog.records])


def test_counts_what_was_deleted_by_state_also_when_a_later_batch_fails(
    engine: Engine,
    clean_database: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr("app.workers.sweeper.PURGE_BATCH_SIZE", 2)
    dead, waiting, remaining = seed_captures(clean_database, 3)
    _received(engine, dead, 33, "status = 'dead'")
    _received(engine, waiting, 32)
    _received(engine, remaining, 31)
    real, calls = ExpiredEventPurger.purge, []

    def fail_second(self: ExpiredEventPurger, keep: timedelta, limit: int) -> object:
        calls.append(limit)
        if len(calls) == 2:
            raise OperationalError("DELETE", {}, Exception("timeout"))
        return real(self, keep, limit)

    monkeypatch.setattr(ExpiredEventPurger, "purge", fail_second)
    registry = CollectorRegistry()
    beat = tmp_path / "beat"
    sweeper = Sweeper(
        sessionmaker(engine),
        keep_events=KEEP,
        heartbeat_path=beat,
        metrics=SweeperMetrics(registry),
    )

    def counted(status: str) -> float | None:
        return registry.get_sample_value("wg_events_deleted_total", {"status": status})

    assert counted("dead") == 0  # there from the start, or the first ones would be missed
    with caplog.at_level("INFO"), pytest.raises(OperationalError):
        sweeper.purge()

    assert (counted("dead"), counted("pending"), counted("delivered")) == (1, 1, 0)
    assert [r.count for r in caplog.records if r.message == "events_deleted"] == [2]  # type: ignore[attr-defined]
    assert _left(engine) == {remaining}
    assert beat.exists()  # each batch is work done


def test_uses_the_index_and_not_the_whole_table(engine: Engine, clean_database: str) -> None:
    seed_captures(clean_database, 1)
    with Session(engine) as session:
        session.execute(text("SET LOCAL enable_seqscan = off"))
        statement = ExpiredEventPurger(session).statement(KEEP, 100)
        compiled = statement.compile(engine, compile_kwargs={"literal_binds": True})
        plan = "\n".join(session.execute(text(f"EXPLAIN {compiled}")).scalars())
    assert "ix_webhook_events_received_at" in plan


def _user(engine: Engine) -> uuid.UUID:
    with engine.begin() as conn:
        user_id: uuid.UUID = conn.execute(
            text(
                "INSERT INTO users (id, email, password_hash, created_at) VALUES"
                " (gen_random_uuid(), gen_random_uuid() || '@example.com', 'x', now())"
                " RETURNING id"
            )
        ).scalar_one()
    return user_id


def _audit_record(engine: Engine, user_id: uuid.UUID, age: str) -> uuid.UUID:
    with engine.begin() as conn:
        record_id: uuid.UUID = conn.execute(
            text(
                "INSERT INTO audit_logs (id, user_id, action, resource_type, resource_id,"
                " actor_type, details, created_at) VALUES (gen_random_uuid(), :u,"
                " 'endpoint.created', 'endpoint', gen_random_uuid(), 'session', '{}',"
                " now() - CAST(:age AS interval)) RETURNING id"
            ),
            {"u": user_id, "age": age},
        ).scalar_one()
    return record_id


def _session(engine: Engine, user_id: uuid.UUID, ended: str, revoked: str = "NULL") -> uuid.UUID:
    with engine.begin() as conn:
        session_id: uuid.UUID = conn.execute(
            text(
                "INSERT INTO user_sessions (id, user_id, token_hash, created_at, last_seen_at,"  # noqa: S608
                " expires_at, revoked_at) VALUES (gen_random_uuid(), :u,"
                " sha256(gen_random_uuid()::text::bytea), now() - interval '30 days', now(),"
                f" now() - CAST(:ended AS interval), {revoked}) RETURNING id"
            ),
            {"u": user_id, "ended": ended},
        ).scalar_one()
    return session_id


def test_audit_records_are_kept_for_one_year(engine: Engine, tmp_path: Path) -> None:
    user_id = _user(engine)
    _audit_record(engine, user_id, "1 year 1 hour")
    kept = {
        _audit_record(engine, user_id, "1 year -1 hour"),
        _audit_record(engine, user_id, "0 days"),
    }

    Sweeper(sessionmaker(engine), heartbeat_path=tmp_path / "beat").clean_up()

    assert _left(engine, "audit_logs") == kept


def _api_key(engine: Engine, user_id: uuid.UUID, revoked_ago: str | None) -> uuid.UUID:
    with engine.begin() as conn:
        key_id: uuid.UUID = conn.execute(
            text(
                "INSERT INTO api_keys (id, user_id, name, key_prefix, key_hash, created_at,"
                " expires_at, revoked_at) VALUES (gen_random_uuid(), :u, 'k', 'wgk_12345678',"
                " sha256(gen_random_uuid()::text::bytea), now() - interval '3 years',"
                " now() - interval '2 years', now() - CAST(:ago AS interval)) RETURNING id"
            ),
            {"u": user_id, "ago": revoked_ago},
        ).scalar_one()
    return key_id


def test_api_keys_are_deleted_a_year_after_they_were_revoked(
    engine: Engine, tmp_path: Path
) -> None:
    user_id = _user(engine)
    _api_key(engine, user_id, "1 year 1 hour")
    kept = {
        _api_key(engine, user_id, "1 year -1 hour"),
        _api_key(engine, user_id, None),  # expired long ago, but still in its owner's list
    }

    Sweeper(sessionmaker(engine), heartbeat_path=tmp_path / "beat").clean_up()

    assert _left(engine, "api_keys") == kept


def test_sessions_are_deleted_a_day_after_they_expired(
    engine: Engine, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    user_id = _user(engine)
    _session(engine, user_id, "25 hours")
    _session(engine, user_id, "25 hours", revoked="now()")
    kept = {
        _session(engine, user_id, "23 hours"),
        _session(engine, user_id, "-1 hour"),  # still in use
        _session(engine, user_id, "-1 hour", revoked="now()"),
    }

    with caplog.at_level("INFO"):
        Sweeper(sessionmaker(engine), heartbeat_path=tmp_path / "beat").clean_up()

    assert _left(engine, "user_sessions") == kept
    [record] = [r for r in caplog.records if r.message == "old_records_deleted"]
    assert (record.kind, record.count) == ("sessions", 2)  # type: ignore[attr-defined]


def test_audit_records_are_deleted_in_batches_the_oldest_first(engine: Engine) -> None:
    user_id = _user(engine)
    newest, *_older = [_audit_record(engine, user_id, f"{years} years") for years in (2, 3, 4)]

    with engine.begin() as conn:
        assert conn.execute(text("SELECT delete_old_audit_logs(2)")).scalar_one() == 2

    assert _left(engine, "audit_logs") == {newest}


def _zone_that_moves_yesterday_into_the_future(engine: Engine) -> str:
    """PostgreSQL accepts invented zones. One that jumps by two weeks distorts "1 day ago"."""
    today = datetime.now(UTC).timetuple().tm_yday - 1
    with engine.connect() as conn:
        for shift in range(-9, 10):
            begin = (today + shift) % 365
            zone = f"<A>-167<B>167,{begin}/0,{(begin + 180) % 365}/0"
            conn.execute(text("SELECT set_config('TimeZone', :z, false)"), {"z": zone})
            # Hours, unlike days, have the same length in every zone.
            moved = text("SELECT now() - interval '1 day' > now() + interval '48 hours'")
            if conn.execute(moved).scalar_one():
                conn.invalidate()  # do not give the zone back to the pool
                return zone
        conn.invalidate()
    raise AssertionError("no such zone: this test proves nothing")


def test_the_callers_time_zone_does_not_move_the_periods(engine: Engine) -> None:
    user_id = _user(engine)
    in_use = _session(engine, user_id, "-1 day")
    recent = _audit_record(engine, user_id, "1 year -1 day")
    key = _api_key(engine, user_id, "1 year -1 day")
    zone = _zone_that_moves_yesterday_into_the_future(engine)

    with engine.connect() as conn:
        conn.execute(text("SELECT set_config('TimeZone', :z, true)"), {"z": zone})
        for function in ("delete_ended_sessions", "delete_old_audit_logs", "delete_revoked_keys"):
            conn.execute(text(f"SELECT {function}(100)"))
        conn.commit()

    assert _left(engine, "user_sessions") == {in_use}
    assert _left(engine, "audit_logs") == {recent}
    assert _left(engine, "api_keys") == {key}
