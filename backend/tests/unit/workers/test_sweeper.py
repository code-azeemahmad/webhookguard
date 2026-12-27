"""Sweeper loop: waits, database outages, health and shutdown (T035, ADR-027)."""

import logging
import re
import signal
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.exc import OperationalError, ProgrammingError

from app.common.config import DEFAULT_DB_STATEMENT_TIMEOUT_MS
from app.workers import sweeper as module
from app.workers.sweeper import (
    HEARTBEAT_MAX_AGE,
    HEARTBEAT_PATH,
    POLL_INTERVAL_SECONDS,
    RESEND_AFTER,
    Sweeper,
)

DB_DOWN = OperationalError("SELECT 1", {}, Exception("password=pw-zz9"))


class ScriptedSweeper(Sweeper):
    """Runs scripted passes, records waits, and stops after the last one."""

    def __init__(
        self,
        passes: list[int | Exception],
        heartbeat_path: Path,
        purges: list[int | Exception] | None = None,
    ) -> None:
        super().__init__(None, heartbeat_path=heartbeat_path)  # type: ignore[arg-type]
        self._passes = iter(passes)
        self._left = len(passes)
        self._purges = iter(purges or [])
        self.purge_calls = 0
        self.clean_ups = 0
        self.waits: list[float] = []

    def sweep_once(self) -> int:
        self._left -= 1
        outcome = next(self._passes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def purge(self) -> int:
        self.purge_calls += 1
        outcome = next(self._purges, 0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def clean_up(self) -> None:
        self.clean_ups += 1

    def wait(self, seconds: float) -> None:
        self.waits.append(seconds)
        if self._left == 0:
            self.stop.set()


def test_waits_between_passes_even_when_a_batch_is_full(tmp_path: Path) -> None:
    # The pause bounds how fast duplicates can reach a queue that is already behind.
    sweeper = ScriptedSweeper([0, module.BATCH_SIZE, 1], tmp_path / "beat")

    sweeper.run()

    assert sweeper.waits == [POLL_INTERVAL_SECONDS] * 3
    assert (tmp_path / "beat").exists()


def test_database_outage_backs_off_and_does_not_look_healthy(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    sweeper = ScriptedSweeper([DB_DOWN, DB_DOWN, DB_DOWN], tmp_path / "beat")

    with caplog.at_level(logging.INFO):
        sweeper.run()

    assert sweeper.waits == [1, 2, 4]
    assert not (tmp_path / "beat").exists()
    assert [r.message for r in caplog.records] == ["sweep_failed"] * 3
    assert "pw-zz9" not in caplog.text


def test_missing_grant_is_an_error_not_an_outage(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    class Denied(Exception):
        sqlstate = "42501"

    sweeper = ScriptedSweeper([ProgrammingError("SELECT 1", {}, Denied())], tmp_path / "beat")

    sweeper.run()

    [record] = caplog.records
    assert (record.levelname, record.message) == ("ERROR", "sweep_failed")
    assert record.sqlstate == "42501"  # type: ignore[attr-defined]


def test_recovery_resets_the_backoff(tmp_path: Path) -> None:
    sweeper = ScriptedSweeper([DB_DOWN, DB_DOWN, 0, DB_DOWN], tmp_path / "beat")

    sweeper.run()

    assert sweeper.waits == [1, 2, POLL_INTERVAL_SECONDS, 1]


def test_failing_deletion_delays_neither_retries_nor_the_heartbeat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    clock = [1000.0]
    monkeypatch.setattr("app.workers.sweeper.time.monotonic", lambda: clock[0])
    sweeper = ScriptedSweeper([1, 1, 1], tmp_path / "beat", purges=[DB_DOWN])

    sweeper.run()

    assert sweeper.waits == [POLL_INTERVAL_SECONDS] * 3
    assert (tmp_path / "beat").exists()
    assert sweeper.purge_calls == 1  # not tried again in every round
    assert [r.message for r in caplog.records] == ["purge_failed"]
    assert "pw-zz9" not in caplog.text

    clock[0] += module.PURGE_RETRY_SECONDS
    sweeper.purge_if_due()
    assert (sweeper.purge_calls, sweeper.clean_ups) == (2, 1)


def test_other_errors_are_not_swallowed(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError):
        ScriptedSweeper([RuntimeError("bug")], tmp_path / "beat").run()


def test_heartbeat_allows_the_slowest_healthy_pass() -> None:
    slowest = POLL_INTERVAL_SECONDS + DEFAULT_DB_STATEMENT_TIMEOUT_MS / 1000
    assert HEARTBEAT_MAX_AGE.total_seconds() > slowest


def test_message_is_not_resent_while_a_worker_may_hold_it() -> None:
    from app.workers.delivery import DELIVERY_LEASE

    assert RESEND_AFTER > DELIVERY_LEASE


def test_compose_health_check_matches_the_heartbeat() -> None:
    compose = (Path(__file__).parents[4] / "docker-compose.yml").read_text()
    [(path, age)] = re.findall(
        r"\"--path\", \"(/tmp/sweeper[^\"]*)\", \"--max-age\", \"(\d+)\"", compose
    )
    assert path == str(HEARTBEAT_PATH)
    assert int(age) == HEARTBEAT_MAX_AGE.total_seconds()


# --- process --------------------------------------------------------------------------------


@pytest.fixture
def environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    # Deployed, with no Redis URL, SECRET_KEY or proxy: the sweeper uses only PostgreSQL.
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://wg.example.com")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@db/wg")
    monkeypatch.setattr(module, "install_worker_logging", lambda _settings: None)
    saved = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}
    yield
    for sig, handler in saved.items():
        signal.signal(sig, handler)


@pytest.mark.usefixtures("environment")
def test_sigterm_stops_the_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Sweeper] = []

    def fake_run(self: Sweeper) -> None:
        seen.append(self)
        handler: Any = signal.getsignal(signal.SIGTERM)
        assert isinstance(handler, Callable)  # type: ignore[arg-type]
        handler(signal.SIGTERM, None)

    monkeypatch.setattr(Sweeper, "run", fake_run)
    module.main()

    assert seen[0].stop.wait(5)


@pytest.mark.usefixtures("environment")
def test_crash_is_logged_and_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def crash(self: Sweeper) -> None:
        raise RuntimeError("bug")

    monkeypatch.setattr(Sweeper, "run", crash)
    with caplog.at_level(logging.INFO), pytest.raises(SystemExit) as exited:
        module.main()

    assert exited.value.code == 1
    assert [r.message for r in caplog.records] == [
        "sweeper_started",
        "sweeper_crashed",
        "sweeper_stopped",
    ]
