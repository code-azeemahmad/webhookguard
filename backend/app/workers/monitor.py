"""Monitor process: ``python -m app.workers.monitor`` (T060, ADR-042).

Reads the state of deliveries from PostgreSQL, the authority on it, and exposes it to Prometheus.
It changes nothing, and nothing depends on it.
"""

import logging
import threading
import time
from collections.abc import Callable, Iterable
from datetime import timedelta
from pathlib import Path

from prometheus_client import Metric
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.common.config import MonitorSettings
from app.common.metrics import add_heartbeat_age, new_registry, serve_metrics
from app.db.engine import create_sync_db_engine
from app.modules.monitoring.state import DeliverySnapshot, DeliveryStateReader
from app.workers.celery_app import install_worker_logging
from app.workers.heartbeat import touch
from app.workers.process import (
    db_error_level,
    db_error_wait,
    describe_db_error,
    stop_on_signals,
)

logger = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS = 15.0
HEARTBEAT_PATH = Path("/tmp/monitor-heartbeat")  # noqa: S108  # private tmpfs in the container
HEARTBEAT_MAX_AGE = timedelta(seconds=90)
# After this, no numbers are better than old ones: alerts on them would be wrong.
SNAPSHOT_MAX_AGE = timedelta(seconds=90)


class SnapshotCollector(Collector):
    """Exposes the latest reading while it is fresh."""

    def __init__(self, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._monotonic = monotonic
        self._latest: tuple[float, DeliverySnapshot] | None = None

    def update(self, snapshot: DeliverySnapshot) -> None:
        self._latest = (self._monotonic(), snapshot)

    def collect(self) -> Iterable[Metric]:
        latest = self._latest  # one read: the loop replaces it from another thread
        if latest is None or self._monotonic() - latest[0] > SNAPSHOT_MAX_AGE.total_seconds():
            return []
        return _metrics(latest[1])


def _metrics(s: DeliverySnapshot) -> list[Metric]:
    return [
        _by_label("wg_events_due", "Events waiting for a worker, not on hold", "state", s.due),
        _gauge("wg_events_scheduled", "Events whose next attempt lies ahead", s.scheduled),
        _gauge("wg_events_in_progress", "Events being delivered", s.in_progress),
        _gauge("wg_events_dead", "Events given up, until they are replayed", s.dead),
        _gauge(
            "wg_expired_lease_oldest_age_seconds",
            "How long the oldest unfinished delivery has waited to be queued again",
            s.oldest_expired_lease_seconds,
        ),
        _gauge(
            "wg_customers_waiting_long",
            "Customers with an event due for over 15 minutes",
            s.customers_waiting_long,
        ),
        _gauge("wg_outbox_waiting", "Outbox records not sent to the queue", s.outbox_waiting),
        _gauge(
            "wg_outbox_oldest_age_seconds",
            "Age of the oldest outbox record not sent",
            s.outbox_oldest_seconds,
        ),
        _by_label(
            "wg_attempts_recent",
            "Attempts finished within the last 5 minutes",
            "outcome",
            s.attempts,
        ),
        _by_label(
            "wg_attempt_duration_recent_seconds",
            "Duration of the requests sent within the last 5 minutes",
            "quantile",
            s.durations,
        ),
        _gauge(
            "wg_last_attempt_age_seconds",
            "Time since a request to a destination finished",
            s.last_attempt_seconds,
        ),
        _gauge("wg_database_connections", "Open database connections", s.database_connections),
        _gauge(
            "wg_database_connections_max",
            "Database connections PostgreSQL allows",
            s.database_connections_max,
        ),
    ]


def _gauge(name: str, description: str, value: float) -> Metric:
    return GaugeMetricFamily(name, description, value=value)


def _by_label(
    name: str, description: str, label: str, values: dict[str, int] | dict[str, float]
) -> Metric:
    family = GaugeMetricFamily(name, description, labels=[label])
    for key, value in values.items():
        family.add_metric([key], value)
    return family


class Monitor:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        collector: SnapshotCollector,
        *,
        stop: threading.Event | None = None,
        heartbeat_path: Path = HEARTBEAT_PATH,
    ) -> None:
        self._sessions = sessions
        self._collector = collector
        self.stop = stop or threading.Event()
        self._heartbeat_path = heartbeat_path

    def read(self) -> DeliverySnapshot:
        with self._sessions() as session:
            return DeliveryStateReader(session).read()

    def run(self) -> None:
        """Read until ``stop`` is set. Survives database outages; other errors propagate."""
        db_errors = 0
        while not self.stop.is_set():
            try:
                self._collector.update(self.read())
            except SQLAlchemyError as exc:
                db_errors += 1
                delay = db_error_wait(db_errors)
                logger.log(
                    db_error_level(exc),
                    "monitor_read_failed",
                    extra={**describe_db_error(exc), "retry_in_seconds": delay},
                )
                self.wait(delay)
                continue
            db_errors = 0
            touch(self._heartbeat_path)
            self.wait(POLL_INTERVAL_SECONDS)

    def wait(self, seconds: float) -> None:
        self.stop.wait(seconds)


def main() -> None:
    settings = MonitorSettings()
    install_worker_logging(settings)
    engine = create_sync_db_engine(settings)
    collector = SnapshotCollector()
    registry = new_registry()
    registry.register(collector)
    add_heartbeat_age(registry, HEARTBEAT_PATH)
    monitor = Monitor(
        sessionmaker(engine, expire_on_commit=False), collector, stop=stop_on_signals()
    )
    logger.info("monitor_started")
    try:
        serve_metrics(settings, registry)
        monitor.run()
    except Exception:
        # Through the JSON formatter, not Python's plain-text excepthook. Compose restarts it.
        logger.exception("monitor_crashed")
        raise SystemExit(1) from None
    finally:
        engine.dispose()
        logger.info("monitor_stopped")


if __name__ == "__main__":
    main()
