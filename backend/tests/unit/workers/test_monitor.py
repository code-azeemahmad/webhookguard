"""Monitor loop and what it exposes (T060, ADR-042)."""

import logging
import re
from datetime import timedelta
from pathlib import Path

import pytest
from prometheus_client import CollectorRegistry
from sqlalchemy.exc import OperationalError

from app.modules.monitoring.state import DeliverySnapshot
from app.workers import monitor as module
from app.workers.monitor import (
    HEARTBEAT_MAX_AGE,
    HEARTBEAT_PATH,
    POLL_INTERVAL_SECONDS,
    SNAPSHOT_MAX_AGE,
    Monitor,
    SnapshotCollector,
)

DB_DOWN = OperationalError("SELECT 1", {}, Exception("password=pw-zz9"))
SNAPSHOT = DeliverySnapshot(
    due={"pending": 3, "retry_scheduled": 2, "processing": 1},
    oldest_expired_lease_seconds=7.0,
    customers_waiting_long=1,
    scheduled=4,
    in_progress=5,
    dead=6,
    outbox_waiting=8,
    outbox_oldest_seconds=9.0,
    attempts={"succeeded": 10, "failed": 11, "lost": 0, "not_sent": 0},
    durations={"0.5": 0.2, "0.95": 1.5},
    last_attempt_seconds=12.0,
    database_connections=13,
    database_connections_max=100,
)


class ScriptedMonitor(Monitor):
    def __init__(self, passes: list[DeliverySnapshot | Exception], beat: Path) -> None:
        self.collector = SnapshotCollector()
        super().__init__(None, self.collector, heartbeat_path=beat)  # type: ignore[arg-type]
        self._passes = passes
        self.waits: list[float] = []

    def read(self) -> DeliverySnapshot:
        outcome = self._passes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def wait(self, seconds: float) -> None:
        self.waits.append(seconds)
        if not self._passes:
            self.stop.set()


def _registry(collector: SnapshotCollector) -> CollectorRegistry:
    registry = CollectorRegistry()
    registry.register(collector)
    return registry


def test_a_reading_is_exposed(tmp_path: Path) -> None:
    monitor = ScriptedMonitor([SNAPSHOT], tmp_path / "beat")
    monitor.run()

    value = _registry(monitor.collector).get_sample_value
    assert value("wg_events_due", {"state": "retry_scheduled"}) == 2
    assert value("wg_attempts_recent", {"outcome": "failed"}) == 11
    assert value("wg_attempt_duration_recent_seconds", {"quantile": "0.95"}) == 1.5
    assert value("wg_last_attempt_age_seconds") == 12
    assert (tmp_path / "beat").exists()
    assert monitor.waits == [POLL_INTERVAL_SECONDS]


def test_an_outage_backs_off_and_does_not_look_healthy(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    monitor = ScriptedMonitor([DB_DOWN, DB_DOWN], tmp_path / "beat")
    with caplog.at_level(logging.INFO):
        monitor.run()

    assert monitor.waits == [1, 2]
    assert not (tmp_path / "beat").exists()
    assert [r.message for r in caplog.records] == ["monitor_read_failed"] * 2
    assert "pw-zz9" not in caplog.text


def test_an_old_reading_is_not_shown_as_the_present() -> None:
    now = 1000.0
    collector = SnapshotCollector(monotonic=lambda: now)
    assert list(collector.collect()) == []

    collector.update(SNAPSHOT)
    assert list(collector.collect())

    now += SNAPSHOT_MAX_AGE.total_seconds() + 1
    assert list(collector.collect()) == []


def test_compose_health_check_and_timeout_fit_the_heartbeat() -> None:
    compose = (Path(__file__).parents[4] / "docker-compose.yml").read_text()
    [(path, age)] = re.findall(
        r"\"--path\", \"(/tmp/monitor[^\"]*)\", \"--max-age\", \"(\d+)\"", compose
    )
    assert path == str(HEARTBEAT_PATH)
    assert timedelta(seconds=int(age)) == HEARTBEAT_MAX_AGE


def test_crash_is_logged_and_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def crash(self: Monitor) -> None:
        raise RuntimeError("bug")

    # Deployed, with only a database: it is given no other secret.
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://wg.example.com")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@db/wg")
    monkeypatch.setattr(module, "install_worker_logging", lambda _settings: None)
    monkeypatch.setattr(module, "stop_on_signals", lambda: None)
    monkeypatch.setattr(Monitor, "run", crash)
    with caplog.at_level(logging.INFO), pytest.raises(SystemExit) as exited:
        module.main()

    assert exited.value.code == 1
    assert "monitor_crashed" in [r.message for r in caplog.records]
