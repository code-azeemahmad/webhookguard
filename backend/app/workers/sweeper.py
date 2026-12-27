"""Sweeper process: ``python -m app.workers.sweeper`` (T035, ADR-027, ADR-050).

Queues again every event that is due but has no message on its way: its message was lost
(Redis keeps nothing across a restart), its worker crashed, its retry is due, or its endpoint
or account was on hold. It works only in PostgreSQL; the dispatcher does the sending.

It also deletes webhooks and audit records whose retention period is over, ended
sessions and revoked API keys (ADR-051).
"""

import logging
import threading
import time
from datetime import timedelta
from pathlib import Path

from prometheus_client import CollectorRegistry, Counter
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.common.config import DEFAULT_EVENT_RETENTION_DAYS, SweeperSettings
from app.common.metrics import add_heartbeat_age, new_registry, serve_metrics
from app.db.engine import create_sync_db_engine
from app.modules.delivery.recovery import StalledEventRequeuer
from app.modules.events.models import EventStatus
from app.modules.events.retention import ExpiredEventPurger
from app.workers.celery_app import install_worker_logging
from app.workers.heartbeat import touch
from app.workers.process import (
    db_error_level,
    db_error_wait,
    describe_db_error,
    stop_on_signals,
)

logger = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS = 5.0
# With the poll interval, at most 40 events a second, shared by all tenants in turn.
BATCH_SIZE = 200
# How long a sent message may wait in the queue before it counts as lost. It doubles with
# each message sent, up to the maximum: Redis is small, and a slow queue must not fill it.
RESEND_AFTER = timedelta(minutes=5)
RESEND_MAX = timedelta(hours=1)
# Small transactions, one after the other, but not for so long that due retries wait.
PURGE_BATCH_SIZE = 200
PURGE_MAX_SECONDS = 3.0
# After a failed deletion. Sweeping goes on meanwhile.
PURGE_RETRY_SECONDS = 60.0
# Database functions that know the periods: this process may not delete from these tables itself.
CLEAN_UP_FUNCTIONS = {
    "audit_records": func.delete_old_audit_logs,
    "sessions": func.delete_ended_sessions,
    "api_keys": func.delete_revoked_keys,
}
HEARTBEAT_PATH = Path("/tmp/sweeper-heartbeat")  # noqa: S108  # private tmpfs in the container
# More than one wait plus the slowest statement (DB_STATEMENT_TIMEOUT_MS, 30 s).
HEARTBEAT_MAX_AGE = timedelta(seconds=60)


class SweeperMetrics:
    def __init__(self, registry: CollectorRegistry) -> None:
        self.requeued = Counter(
            "wg_events_requeued", "Stalled events and due retries queued again", registry=registry
        )
        self.deleted = Counter(
            "wg_events_deleted",
            "Webhooks deleted after their retention period",
            ["status"],
            registry=registry,
        )
        for status in EventStatus:  # at 0 from the start, or increase() misses the first ones
            self.deleted.labels(status.value)
        self.purge_failures = Counter(
            "wg_event_purge_failures", "Failed tries to delete old data", registry=registry
        )


class Sweeper:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        *,
        keep_events: timedelta = timedelta(days=DEFAULT_EVENT_RETENTION_DAYS),
        stop: threading.Event | None = None,
        heartbeat_path: Path = HEARTBEAT_PATH,
        metrics: SweeperMetrics | None = None,
    ) -> None:
        self._sessions = sessions
        self._keep_events = keep_events
        self.stop = stop or threading.Event()
        self._heartbeat_path = heartbeat_path
        self._metrics = metrics or SweeperMetrics(CollectorRegistry())
        self._purge_not_before = 0.0

    def sweep_once(self) -> int:
        with self._sessions() as session:
            count = StalledEventRequeuer(session).requeue(BATCH_SIZE, RESEND_AFTER, RESEND_MAX)
            session.commit()
        self._metrics.requeued.inc(count)
        if count:
            logger.info("events_requeued", extra={"count": count})
        return count

    def purge(self) -> int:
        """Delete expired webhooks until none are left or the time for one round is up."""
        deadline = time.monotonic() + PURGE_MAX_SECONDS
        total = 0
        try:
            while not self.stop.is_set():
                with self._sessions() as session:
                    deleted = ExpiredEventPurger(session).purge(self._keep_events, PURGE_BATCH_SIZE)
                    session.commit()
                touch(self._heartbeat_path)
                for status, count in deleted.items():
                    self._metrics.deleted.labels(status.value).inc(count)
                total += deleted.total()
                if deleted.total() < PURGE_BATCH_SIZE or time.monotonic() >= deadline:
                    break
        finally:  # earlier batches are gone, also when a later one fails
            if total:
                logger.info("events_deleted", extra={"count": total})
        return total

    def clean_up(self) -> None:
        """Delete one batch each of old audit records, ended sessions and revoked API keys."""
        for kind, delete in CLEAN_UP_FUNCTIONS.items():
            with self._sessions() as session:
                count = session.execute(select(delete(PURGE_BATCH_SIZE))).scalar_one()
                session.commit()
            touch(self._heartbeat_path)
            if count:
                logger.info("old_records_deleted", extra={"kind": kind, "count": count})

    def purge_if_due(self) -> None:
        """Delete old data, unless that failed just now. An error must not hold up due retries."""
        if time.monotonic() < self._purge_not_before:
            return
        try:
            self.purge()
            self.clean_up()
        except SQLAlchemyError as exc:
            self._purge_not_before = time.monotonic() + PURGE_RETRY_SECONDS
            self._metrics.purge_failures.inc()
            logger.log(
                db_error_level(exc),
                "purge_failed",
                extra={**describe_db_error(exc), "retry_in_seconds": PURGE_RETRY_SECONDS},
            )

    def run(self) -> None:
        """Sweep until ``stop`` is set. Survives database outages; other errors propagate."""
        db_errors = 0
        while not self.stop.is_set():
            try:
                self.sweep_once()
            except SQLAlchemyError as exc:
                db_errors += 1
                delay = db_error_wait(db_errors)
                logger.log(
                    db_error_level(exc),
                    "sweep_failed",
                    extra={**describe_db_error(exc), "retry_in_seconds": delay},
                )
                self.wait(delay)
                continue
            db_errors = 0
            touch(self._heartbeat_path)
            self.purge_if_due()
            self.wait(POLL_INTERVAL_SECONDS)

    def wait(self, seconds: float) -> None:
        self.stop.wait(seconds)


def main() -> None:
    settings = SweeperSettings()
    install_worker_logging(settings)
    engine = create_sync_db_engine(settings)
    registry = new_registry()
    add_heartbeat_age(registry, HEARTBEAT_PATH)
    sweeper = Sweeper(
        sessionmaker(engine, expire_on_commit=False),
        keep_events=timedelta(days=settings.event_retention_days),
        stop=stop_on_signals(),
        metrics=SweeperMetrics(registry),
    )
    logger.info("sweeper_started")
    try:
        serve_metrics(settings, registry)
        sweeper.run()
    except Exception:
        # Through the JSON formatter, not Python's plain-text excepthook. Compose restarts it.
        logger.exception("sweeper_crashed")
        raise SystemExit(1) from None
    finally:
        engine.dispose()
        logger.info("sweeper_stopped")


if __name__ == "__main__":
    main()
