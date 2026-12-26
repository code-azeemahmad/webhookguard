"""Worker-side claim handling: outcomes, release, and database failures (T030, ADR-025)."""

import logging
import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy.exc import OperationalError, ProgrammingError

from app.common.config import AppEnv, Settings
from app.db.engine import create_sync_db_engine
from app.db.tenancy import TenantContext
from app.modules.delivery.claims import ClaimRefusal, DeliveryClaim
from app.workers import delivery
from app.workers.celery_app import TASK_TIME_LIMIT_SECONDS
from app.workers.delivery import DELIVERY_LEASE, DeliveryProcessor, check_database, lazy_sessions

EVENT_ID = uuid.UUID("0b5f4a5e-8f43-4c1b-9f0e-2d7a1c3b4e5f")
SECRET = "db-secret-zz9"  # noqa: S105 - fake


class FakeSession:
    def __init__(self, calls: list[str]) -> None:
        self.calls = calls

    def __enter__(self) -> "FakeSession":
        return self

    def __exit__(self, *_: object) -> None:
        self.calls.append("close")

    def commit(self) -> None:
        self.calls.append("commit")


def _install(
    monkeypatch: pytest.MonkeyPatch,
    calls: list[str],
    result: Any,
    released: bool | Exception = True,
) -> None:
    class FakeClaimer:
        def __init__(self, _: object) -> None: ...

        def claim(self, event_id: uuid.UUID, token: uuid.UUID, lease: timedelta) -> Any:
            calls.append("claim")
            if isinstance(result, Exception):
                raise result
            return result

        def release(self, claim: DeliveryClaim) -> bool:
            calls.append("release")
            if isinstance(released, Exception):
                raise released
            return released

    monkeypatch.setattr(delivery, "DeliveryClaimer", FakeClaimer)


def _claim() -> DeliveryClaim:
    return DeliveryClaim(EVENT_ID, TenantContext(uuid.uuid4()), 1, 3, uuid.uuid4())


def _run(calls: list[str], caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    with caplog.at_level(logging.INFO, logger="app.workers.delivery"):
        DeliveryProcessor(lambda: FakeSession(calls))(EVENT_ID)  # type: ignore[arg-type, return-value]
    return caplog.records


def test_lease_outlives_the_task_hard_limit() -> None:
    # Otherwise a second worker could claim an event whose first attempt is still running.
    assert DELIVERY_LEASE >= timedelta(seconds=TASK_TIME_LIMIT_SECONDS + 30)


def test_claim_commits_before_the_release_transaction(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[str] = []
    _install(monkeypatch, calls, _claim())

    records = _run(calls, caplog)

    assert calls == ["claim", "commit", "close", "release", "commit", "close"]
    assert [r.msg for r in records] == ["delivery_claimed", "delivery_released"]
    assert vars(records[0])["event_id"] == str(EVENT_ID)
    assert vars(records[0])["generation"] == 1
    assert vars(records[0])["attempt_number"] == 3


def test_lost_claim_is_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _install(monkeypatch, [], _claim(), released=False)

    assert [r.msg for r in _run([], caplog)] == ["delivery_claimed", "delivery_claim_lost"]


@pytest.mark.parametrize("refusal", list(ClaimRefusal))
def test_refusal_commits_and_logs_the_reason(
    refusal: ClaimRefusal, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[str] = []
    _install(monkeypatch, calls, refusal)

    [record] = _run(calls, caplog)

    # Committed even when refused: dead and cancelled are state changes.
    assert calls == ["claim", "commit", "close"]
    assert record.msg == "delivery_not_claimed"
    assert vars(record)["reason"] == refusal.value


def test_database_error_is_logged_by_type_and_never_raised(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _install(monkeypatch, [], OperationalError(SECRET, {}, Exception(SECRET)))

    [record] = _run([], caplog)

    assert record.msg == "delivery_claim_failed"
    assert vars(record)["error_type"] == "OperationalError"
    assert SECRET not in repr(vars(record))


def test_missing_grant_is_logged_as_an_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    denied = Exception(SECRET)
    denied.sqlstate = "42501"  # type: ignore[attr-defined]
    _install(monkeypatch, [], ProgrammingError(SECRET, {}, denied))

    [record] = _run([], caplog)

    assert (record.levelname, vars(record)["sqlstate"]) == ("ERROR", "42501")
    assert SECRET not in repr(vars(record))


def test_failed_release_is_not_reported_as_a_failed_claim(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _install(monkeypatch, [], _claim(), released=OperationalError(SECRET, {}, Exception(SECRET)))

    records = _run([], caplog)

    assert [r.msg for r in records] == ["delivery_claimed", "delivery_release_failed"]
    assert vars(records[1])["attempt_number"] == 3
    assert SECRET not in repr(vars(records[1]))


def test_worker_refuses_to_start_when_the_database_is_unreachable(
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = Settings(app_env=AppEnv.TEST, database_url=f"postgresql://u:{SECRET}@127.0.0.1:1/x")

    with pytest.raises(SystemExit) as exc_info:
        check_database(settings)

    assert exc_info.value.code == 1
    [record] = [r for r in caplog.records if r.msg == "worker_database_check_failed"]
    assert SECRET not in repr(vars(record))


def test_sessions_need_a_database_url() -> None:
    with pytest.raises(ValueError, match="DATABASE_URL"):
        lazy_sessions(Settings(app_env=AppEnv.TEST))


def test_engine_is_created_on_first_use_and_reused(monkeypatch: pytest.MonkeyPatch) -> None:
    # Prefork: the parent builds the app, so an eager engine would be shared across forks.
    created: list[object] = []

    def counting(settings: Settings) -> Any:
        created.append(settings)
        return create_sync_db_engine(settings)

    monkeypatch.setattr(delivery, "create_sync_db_engine", counting)
    sessions = lazy_sessions(Settings(app_env=AppEnv.TEST, database_url="postgresql://u:p@db/x"))
    assert created == []

    sessions().close()
    sessions().close()

    assert len(created) == 1
