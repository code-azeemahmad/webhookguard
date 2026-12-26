"""Dispatcher backoff and run loop (T025, ADR-024). DB behaviour: integration tests."""

import logging
import re
import threading
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.exc import OperationalError

from app.common.config import AppEnv, DispatcherSettings
from app.modules.outbox.claims import QUEUED_FOR
from app.workers.dispatcher import (
    BATCH_SIZE,
    HEARTBEAT_MAX_AGE,
    HEARTBEAT_PATH,
    LEASE,
    LEASE_USABLE_FRACTION,
    LIMITED_POLL_INTERVAL_SECONDS,
    MAX_BACKOFF,
    POLL_INTERVAL_SECONDS,
    SLOWEST_PUBLISH,
    BatchResult,
    OutboxDispatcher,
    publish_backoff,
)
from app.workers.process import MAX_DB_ERROR_WAIT_SECONDS
from app.workers.sweeper import RESEND_AFTER


@pytest.mark.parametrize(
    ("attempts", "expected"), [(1, 1), (2, 2), (3, 4), (6, 32), (7, 60), (100, 60)]
)
def test_backoff_doubles_and_caps(attempts: int, expected: float) -> None:
    assert publish_backoff(attempts, rng=lambda: 0.5) == timedelta(seconds=expected)


@pytest.mark.parametrize("attempts", [1, 3, 7, 1000])
def test_backoff_jitter_stays_within_bounds(attempts: int) -> None:
    low = publish_backoff(attempts, rng=lambda: 0.0)
    high = publish_backoff(attempts, rng=lambda: 1.0)
    assert timedelta(0) < low <= high <= MAX_BACKOFF


def test_backoff_rejects_non_positive_attempts() -> None:
    with pytest.raises(ValueError, match="attempts"):
        publish_backoff(0)


class ScriptedDispatcher(OutboxDispatcher):
    """Replaces dispatch_once with scripted results/exceptions; stops when the script ends."""

    def __init__(self, script: list[Any], stop: threading.Event, **kwargs: Any) -> None:
        super().__init__(lambda: None, lambda _: None, tenant_limit=1, stop=stop, **kwargs)  # type: ignore[arg-type]
        self.script = script
        self.waits: list[float] = []

    def dispatch_once(self) -> BatchResult:
        step = self.script.pop(0)
        if not self.script:
            self.stop.set()
        if isinstance(step, BaseException):
            raise step
        return step  # type: ignore[no-any-return]

    def wait(self, seconds: float) -> None:
        self.waits.append(seconds)


def _db_error() -> OperationalError:
    return OperationalError("SELECT 1", {}, Exception("connection refused"))


def test_idle_pass_waits_poll_interval_and_full_batch_does_not(tmp_path: Path) -> None:
    stop = threading.Event()
    dispatcher = ScriptedDispatcher(
        [BatchResult(BATCH_SIZE, BATCH_SIZE, False), BatchResult(0, 0, False)],
        stop,
        heartbeat_path=tmp_path / "hb",
    )

    dispatcher.run()

    assert dispatcher.waits == [POLL_INTERVAL_SECONDS]
    assert (tmp_path / "hb").exists()


def test_records_over_a_tenants_limit_are_polled_for_quickly(tmp_path: Path) -> None:
    # They become claimable when a delivery ends, which the dispatcher only sees by looking.
    dispatcher = ScriptedDispatcher(
        [BatchResult(0, 0, False, held_back=True), BatchResult(1, 1, False)],
        threading.Event(),
        heartbeat_path=tmp_path / "hb",
    )

    dispatcher.run()

    assert dispatcher.waits == [LIMITED_POLL_INTERVAL_SECONDS, POLL_INTERVAL_SECONDS]


def test_a_lost_message_gives_up_its_place_before_it_is_sent_again() -> None:
    assert QUEUED_FOR < RESEND_AFTER


def test_failed_passes_back_off_the_whole_process(tmp_path: Path) -> None:
    # Records captured during a broker outage are due at once (attempts 0); the process-wide
    # backoff must still grow, so the broker is not probed every poll interval.
    stop = threading.Event()
    failed = BatchResult(1, 0, True)
    dispatcher = ScriptedDispatcher(
        [
            failed,
            failed,
            failed,
            BatchResult(BATCH_SIZE, 3, True),
            failed,
            BatchResult(0, 0, False),
        ],
        stop,
        heartbeat_path=tmp_path / "hb",
        rng=lambda: 0.5,  # no jitter
    )

    dispatcher.run()

    # 1, 2, 4 s; a pass that published some records before failing resets the count
    # (1 s), and the next failure grows from there (2 s).
    assert dispatcher.waits == [1.0, 2.0, 4.0, 1.0, 2.0, POLL_INTERVAL_SECONDS]


def test_database_errors_are_logged_and_survived_without_heartbeat(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    stop = threading.Event()
    hb = tmp_path / "hb"
    dispatcher = ScriptedDispatcher([_db_error(), _db_error()], stop, heartbeat_path=hb)

    with caplog.at_level(logging.WARNING, logger="app.workers.dispatcher"):
        dispatcher.run()

    assert [r.msg for r in caplog.records] == ["outbox_dispatch_error"] * 2
    assert all(getattr(r, "error_type") == "OperationalError" for r in caplog.records)  # noqa: B009
    assert "connection refused" not in caplog.text
    assert dispatcher.waits[0] < dispatcher.waits[1]  # error backoff grows
    assert not hb.exists()  # unhealthy while the database is unreachable


def test_database_error_wait_stays_capped_through_a_long_outage(tmp_path: Path) -> None:
    stop = threading.Event()
    errors: list[Any] = [_db_error() for _ in range(1100)]  # 2.0 ** 1024 would overflow
    dispatcher = ScriptedDispatcher(errors, stop, heartbeat_path=tmp_path / "hb")

    dispatcher.run()

    assert len(dispatcher.waits) == 1100
    assert max(dispatcher.waits) == MAX_DB_ERROR_WAIT_SECONDS


def test_unexpected_errors_propagate(tmp_path: Path) -> None:
    stop = threading.Event()
    dispatcher = ScriptedDispatcher([RuntimeError("bug")], stop, heartbeat_path=tmp_path / "hb")

    with pytest.raises(RuntimeError, match="bug"):
        dispatcher.run()


def test_run_returns_immediately_when_stopped(tmp_path: Path) -> None:
    stop = threading.Event()
    stop.set()
    dispatcher = ScriptedDispatcher([BatchResult(0, 0, False)], stop, heartbeat_path=tmp_path / "h")

    dispatcher.run()

    assert dispatcher.script  # never called


def test_claim_token_is_fresh_per_pass() -> None:
    tokens = {OutboxDispatcher.new_claim_token() for _ in range(3)}
    assert len(tokens) == 3 and all(isinstance(t, uuid.UUID) for t in tokens)


def test_main_wires_settings_signals_and_shuts_down(monkeypatch: pytest.MonkeyPatch) -> None:
    import signal

    from app.workers import dispatcher as module

    # Deployed, without SECRET_KEY: the dispatcher never uses it (ADR-026).
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://wg.example.com")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@db/wg")
    monkeypatch.setenv("REDIS_URL", "redis://wg_dispatcher:pw@redis:6379/0")
    monkeypatch.setenv("TENANT_DELIVERY_LIMIT", "3")
    monkeypatch.setattr(module, "install_worker_logging", lambda _settings: None)
    saved = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}
    seen: dict[str, Any] = {}

    def fake_run(self: OutboxDispatcher) -> None:
        seen["dispatcher"] = self
        handler = signal.getsignal(signal.SIGTERM)
        assert callable(handler)
        handler(signal.SIGTERM, None)

    monkeypatch.setattr(OutboxDispatcher, "run", fake_run)
    try:
        module.main()
    finally:
        for sig, handler in saved.items():
            signal.signal(sig, handler)

    assert seen["dispatcher"]._tenant_limit == 3
    assert seen["dispatcher"].stop.wait(5)  # SIGTERM requests a graceful stop


def test_main_logs_a_crash_through_logging_and_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import signal

    from app.workers import dispatcher as module

    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@db/wg")
    monkeypatch.setenv("REDIS_URL", "redis://wg_dispatcher:pw@redis:6379/0")
    monkeypatch.setattr(module, "install_worker_logging", lambda _settings: None)
    saved = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}

    def crash(self: OutboxDispatcher) -> None:
        raise RuntimeError("bug")

    monkeypatch.setattr(OutboxDispatcher, "run", crash)
    try:
        with caplog.at_level(logging.INFO, logger="app.workers.dispatcher"):
            with pytest.raises(SystemExit) as exited:
                module.main()
    finally:
        for sig, handler in saved.items():
            signal.signal(sig, handler)

    assert exited.value.code == 1
    crashed = [r for r in caplog.records if r.msg == "outbox_dispatcher_crashed"]
    assert len(crashed) == 1 and crashed[0].exc_info is not None
    assert caplog.records[-1].msg == "outbox_dispatcher_stopped"


def test_lease_leaves_room_for_the_slowest_publish() -> None:
    # Publishing stops at LEASE * LEASE_USABLE_FRACTION; a publish started just before must
    # finish (each broker round trip is bounded by the socket timeout) before the lease ends.
    assert LEASE * (1 - LEASE_USABLE_FRACTION) >= SLOWEST_PUBLISH


def test_heartbeat_max_age_covers_backoff_and_slowest_publish() -> None:
    assert HEARTBEAT_MAX_AGE >= MAX_BACKOFF + SLOWEST_PUBLISH


def test_default_limit_leaves_a_worker_for_other_tenants(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TENANT_DELIVERY_LIMIT", raising=False)
    root = Path(__file__).parents[4]
    compose = (root / "docker-compose.yml").read_text()
    limit = DispatcherSettings(app_env=AppEnv.TEST).tenant_delivery_limit
    workers = re.search(r"WORKER_CONCURRENCY:-(\d+)", compose)

    assert workers and limit < int(workers.group(1))
    # The worker and the dispatcher must agree.
    assert compose.count(f"TENANT_DELIVERY_LIMIT: ${{TENANT_DELIVERY_LIMIT:-{limit}}}") == 2
    assert f"\nTENANT_DELIVERY_LIMIT={limit}\n" in (root / ".env.example").read_text()


def test_compose_health_check_matches_dispatcher_heartbeat() -> None:
    compose = (Path(__file__).parents[4] / "docker-compose.yml").read_text()
    match = re.search(
        r"\"--path\", \"(/tmp/dispatcher[^\"]*)\", \"--max-age\", \"(\d+)\"",
        compose,
    )
    assert match, "dispatcher health check not found in docker-compose.yml"
    assert match.group(1) == str(HEARTBEAT_PATH)
    assert int(match.group(2)) == HEARTBEAT_MAX_AGE.total_seconds()
