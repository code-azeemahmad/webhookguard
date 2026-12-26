"""Worker-side delivery steps, with the database and network faked (T030, T032)."""

import logging
import re
import sys
import uuid
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from pydantic import SecretStr
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session

from app.common.config import AppEnv, Settings
from app.common.encryption import EncryptedValue, SecretCipher
from app.db.engine import create_sync_db_engine
from app.db.tenancy import TenantContext
from app.modules.delivery.claims import ClaimRefusal, DeliveryClaim
from app.modules.delivery.forwarding import AttemptResult, OutboundWebhook, StoredSigningSecret
from app.modules.delivery.transport import (
    FailureKind,
    OutboundError,
    OutboundResponse,
    OutboundTransport,
)
from app.modules.endpoints.models import MAX_TIMEOUT_SECONDS
from app.modules.events.models import EventStatus
from app.workers import delivery
from app.workers.celery_app import TASK_SOFT_TIME_LIMIT_SECONDS, TASK_TIME_LIMIT_SECONDS
from app.workers.delivery import (
    DELIVERY_LEASE,
    NOT_SENT_RETRY_DELAY,
    SETTLE_RETRY_SECONDS,
    DeliveryProcessor,
    check_database,
    lazy_sessions,
)

EVENT_ID = uuid.UUID("0b5f4a5e-8f43-4c1b-9f0e-2d7a1c3b4e5f")
TENANT_LIMIT, HOST_LIMIT = 3, 2
KEY = "eHh4" * 10 + "eHg="  # 32 bytes in base64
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


class FakeTransport:
    def __init__(self, calls: list[str], outcome: Any) -> None:
        self.calls = calls
        self.outcome = outcome

    def send(self, *_: object) -> OutboundResponse:
        self.calls.append("send")
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return cast(OutboundResponse, self.outcome)


delays: list[timedelta | None] = []  # given to the fake ``settle``
WEBHOOK = OutboundWebhook(f"https://r.example.com/{SECRET}", "", (), b"", 10)
OK = OutboundResponse(200, SECRET.encode(), truncated=False)


def _install(
    monkeypatch: pytest.MonkeyPatch,
    calls: list[str],
    result: Any,
    settled: Any = EventStatus.DELIVERED,
) -> list[AttemptResult]:
    """Fake database steps; returns the outcomes they are given."""
    outcomes: list[AttemptResult] = []
    delays.clear()

    class FakeClaimer:
        def __init__(self, _: object) -> None: ...

        def claim(
            self,
            event_id: uuid.UUID,
            token: uuid.UUID,
            lease: timedelta,
            tenant_limit: int,
            host_limit: int,
        ) -> Any:
            assert (tenant_limit, host_limit) == (TENANT_LIMIT, HOST_LIMIT)
            calls.append("claim")
            if isinstance(result, Exception):
                raise result
            return result

        def load_request(self, claim: DeliveryClaim) -> OutboundWebhook:
            calls.append("load")
            return WEBHOOK

        def settle(self, claim: DeliveryClaim, outcome: AttemptResult, delay: Any) -> Any:
            calls.append("settle")
            delays.append(delay)
            outcomes.append(outcome)
            now = settled.pop(0) if isinstance(settled, list) else settled
            if isinstance(now, Exception):
                raise now
            return now

        def release(self, claim: DeliveryClaim, error_type: str, delay: timedelta) -> Any:
            calls.append("release")
            assert delay == NOT_SENT_RETRY_DELAY
            if isinstance(settled, Exception):
                raise settled
            return settled

    monkeypatch.setattr(delivery, "DeliveryClaimer", FakeClaimer)
    monkeypatch.setattr("app.workers.delivery.time.sleep", lambda _: calls.append("wait"))
    return outcomes


def _claim() -> DeliveryClaim:
    return DeliveryClaim(EVENT_ID, TenantContext(uuid.uuid4()), 1, 3, uuid.uuid4(), 8)


def _run(
    calls: list[str],
    caplog: pytest.LogCaptureFixture,
    outcome: Any = OK,
    cipher: SecretCipher | None = None,
) -> list[logging.LogRecord]:
    transport = cast(OutboundTransport, FakeTransport(calls, outcome))
    with caplog.at_level(logging.INFO, logger="app.workers.delivery"):
        sessions = lambda: cast(Session, FakeSession(calls))  # noqa: E731
        DeliveryProcessor(sessions, transport, TENANT_LIMIT, HOST_LIMIT, cipher)(EVENT_ID)
    for record in caplog.records:
        assert SECRET not in repr(vars(record))
    return caplog.records


def test_lease_outlives_the_task_hard_limit() -> None:
    # Otherwise a second worker could claim an event whose first attempt is still running.
    assert DELIVERY_LEASE >= timedelta(seconds=TASK_TIME_LIMIT_SECONDS + 30)


def test_longest_request_ends_well_before_the_task_soft_limit() -> None:
    # The rest is for the database: normally milliseconds, but tries and waits add up.
    assert MAX_TIMEOUT_SECONDS + sum(SETTLE_RETRY_SECONDS) <= TASK_SOFT_TIME_LIMIT_SECONDS / 2


def test_deploy_waits_for_a_running_task() -> None:
    compose = (Path(__file__).parents[4] / "docker-compose.yml").read_text()
    [grace] = re.findall(r"stop_grace_period: (\d+)s", compose)
    assert int(grace) > TASK_TIME_LIMIT_SECONDS


def test_event_that_we_sent_ourselves_is_not_sent_again(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(sys.modules[__name__], "WEBHOOK", replace(WEBHOOK, loops=True))
    outcomes = _install(monkeypatch, calls, _claim(), EventStatus.RETRY_SCHEDULED)

    _run(calls, caplog)

    assert "send" not in calls
    assert [o.error_type for o in outcomes] == ["loop_detected"]


def test_outcome_is_saved_after_a_short_database_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[str] = []
    down = OperationalError(SECRET, {}, Exception(SECRET))
    _install(monkeypatch, calls, _claim(), [down, EventStatus.DELIVERED])

    records = _run(calls, caplog)

    assert calls.count("send") == 1
    assert [r.msg for r in records] == [
        "delivery_claimed",
        "delivery_settle_failed",
        "delivery_attempt_finished",
    ]


def test_soft_time_limit_while_saving_is_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _install(monkeypatch, [], _claim(), SoftTimeLimitExceeded())

    assert _run([], caplog)[-1].msg == "delivery_settle_interrupted"


def test_no_transaction_is_open_while_sending(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[str] = []
    _install(monkeypatch, calls, _claim())

    records = _run(calls, caplog)

    assert calls == [
        *("claim", "load", "commit", "close"),
        "send",
        *("settle", "commit", "close"),
    ]
    assert [r.msg for r in records] == ["delivery_claimed", "delivery_attempt_finished"]
    assert vars(records[0])["event_id"] == str(EVENT_ID)
    assert vars(records[0])["generation"] == 1
    assert vars(records[0])["attempt_number"] == 3
    assert (vars(records[1])["status"], vars(records[1])["error"]) == ("delivered", "none")


@pytest.mark.parametrize("kind", [k for k in FailureKind if k is not FailureKind.PROXY_UNAVAILABLE])
def test_failed_request_uses_the_attempt(
    kind: FailureKind, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[str] = []
    outcomes = _install(monkeypatch, calls, _claim(), EventStatus.RETRY_SCHEDULED)

    records = _run(calls, caplog, OutboundError(kind))

    assert [o.error_type for o in outcomes] == [kind.value]
    assert "release" not in calls
    assert vars(records[-1])["error"] == kind.value


def test_wait_follows_the_destination_and_is_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _install(monkeypatch, [], _claim(), EventStatus.RETRY_SCHEDULED)
    busy = OutboundResponse(503, b"", truncated=False, headers=(("retry-after", "3600"),))

    records = _run([], caplog, busy)

    assert delays == [timedelta(hours=1)]
    assert vars(records[-1])["retry_in_seconds"] == 3600


def test_every_try_to_save_uses_the_same_delay(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    down = OperationalError(SECRET, {}, Exception(SECRET))
    _install(monkeypatch, [], _claim(), [down, EventStatus.RETRY_SCHEDULED])

    _run([], caplog, OutboundError(FailureKind.TIMEOUT))

    assert len(delays) == 2 and delays[0] is not None and delays[0] == delays[1]


def test_permanent_failure_is_not_scheduled(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _install(monkeypatch, [], _claim(), EventStatus.DEAD)

    records = _run([], caplog, OutboundError(FailureKind.BLOCKED))

    assert delays == [None]
    assert "retry_in_seconds" not in vars(records[-1])
    assert records[-1].levelname == "WARNING"


def test_unavailable_proxy_releases_the_claim_and_is_an_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[str] = []
    _install(monkeypatch, calls, _claim(), True)

    records = _run(calls, caplog, OutboundError(FailureKind.PROXY_UNAVAILABLE))

    assert "release" in calls and "settle" not in calls
    assert (records[-1].msg, records[-1].levelname) == ("delivery_not_sent", "ERROR")


@pytest.mark.parametrize("cipher", [None, SecretCipher.from_keys(SecretStr("other:" + KEY))])
def test_undecryptable_secret_never_sends_unsigned(
    cipher: SecretCipher | None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[str] = []
    _install(monkeypatch, calls, _claim(), True)
    secret = StoredSigningSecret(EncryptedValue("k1", b"\x00" * 60), b"context")
    monkeypatch.setattr(
        sys.modules[__name__], "WEBHOOK", replace(WEBHOOK, signing_secrets=(secret,))
    )

    records = _run(calls, caplog, OK, cipher)

    assert "release" in calls and "send" not in calls and "settle" not in calls
    assert (records[-1].msg, records[-1].levelname) == ("delivery_not_sent", "ERROR")
    assert vars(records[-1])["error"] == "signing_unavailable"


def test_soft_time_limit_while_sending_is_recorded_as_a_timeout(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    outcomes = _install(monkeypatch, [], _claim(), EventStatus.RETRY_SCHEDULED)

    _run([], caplog, SoftTimeLimitExceeded())

    assert [o.error_type for o in outcomes] == ["timeout"]


@pytest.mark.parametrize(
    ("outcome", "lost"), [(OK, None), (OutboundError(FailureKind.PROXY_UNAVAILABLE), False)]
)
def test_lost_claim_is_logged(
    outcome: Any,
    lost: bool | None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _install(monkeypatch, [], _claim(), lost)

    records = _run([], caplog, outcome)

    assert [r.msg for r in records] == ["delivery_claimed", "delivery_claim_lost"]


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


@pytest.mark.parametrize(
    ("outcome", "messages"),
    [
        (OK, ["delivery_settle_failed"] * 3),
        (OutboundError(FailureKind.PROXY_UNAVAILABLE), ["delivery_release_failed"]),
    ],
)
def test_failed_write_is_not_reported_as_a_failed_claim(
    outcome: Any,
    messages: list[str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _install(monkeypatch, [], _claim(), OperationalError(SECRET, {}, Exception(SECRET)))

    records = _run([], caplog, outcome)

    assert [r.msg for r in records] == ["delivery_claimed", *messages]
    assert vars(records[1])["attempt_number"] == 3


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
