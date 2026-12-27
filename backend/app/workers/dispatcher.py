"""Outbox dispatcher process: ``python -m app.workers.dispatcher`` (T025, ADR-024).

Relays committed outbox records to the broker. One pass:

1. claim up to ``BATCH_SIZE`` due records under a lease, and commit. Tenants take turns, and
   one that already has its limit of deliveries in progress gets none (ADR-029);
2. publish each event ID outside any transaction (ADR-023: a broker stall must not hold
   row locks), then mark that record published under the same claim token.

Delivery to the broker is at-least-once: a crash between publishing and marking leaves the
record claimed until the lease ends, and it is then published again. "Published" means
handed to Redis, not delivered (Redis keeps no persistence); the sweeper (T035) re-enqueues
events still unclaimed after a deadline. A failed publish is never given up: the record is
retried with capped exponential backoff, the rest of the batch is held back too, and the
process itself backs off over consecutive failed passes, because the broker is probably down.
"""

import logging
import random
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from pathlib import Path

from prometheus_client import CollectorRegistry, Counter
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.common.config import DispatcherSettings
from app.common.metrics import add_heartbeat_age, new_registry, serve_metrics
from app.db.engine import create_sync_db_engine
from app.modules.outbox.claims import ClaimedRecord, OutboxClaimer
from app.workers.celery_app import (
    BROKER_SOCKET_TIMEOUT_SECONDS,
    create_celery_app,
    install_worker_logging,
)
from app.workers.heartbeat import touch
from app.workers.process import db_error_wait, stop_on_signals
from app.workers.publisher import enqueue_delivery

logger = logging.getLogger(__name__)

BATCH_SIZE = 100
LEASE = timedelta(seconds=120)
# Stop starting publishes once this share of the lease has passed. The rest must cover the
# slowest publish that can still succeed, or another dispatcher re-claims the record mid-publish
# (a harmless duplicate, but avoidable).
LEASE_USABLE_FRACTION = 0.5
# Upper bound on sequential broker round trips in one publish (measured: connect, HELLO,
# CLIENT SETINFO x2, PING, LLEN, SADD x2, MULTI/LPUSH/EXEC), each bounded by the socket timeout.
PUBLISH_ROUND_TRIPS_BOUND = 10
SLOWEST_PUBLISH = timedelta(seconds=PUBLISH_ROUND_TRIPS_BOUND * BROKER_SOCKET_TIMEOUT_SECONDS)
POLL_INTERVAL_SECONDS = 1.0
# While records wait for their tenant's deliveries to finish. Adds to every such delivery, so it
# bounds the throughput of a tenant with a backlog.
LIMITED_POLL_INTERVAL_SECONDS = 0.05
FIRST_BACKOFF = timedelta(seconds=1)
MAX_BACKOFF = timedelta(seconds=60)
BACKOFF_JITTER = 0.2  # +/- 20 %
HEARTBEAT_PATH = Path("/tmp/dispatcher-heartbeat")  # noqa: S108  # private tmpfs in the container
# Longest gap between heartbeats while healthy: a full publish backoff followed by the slowest
# publish (the heartbeat is touched after every settled record and every pass). The Compose
# health check uses this value (pinned by a unit test).
HEARTBEAT_MAX_AGE = timedelta(seconds=120)

Publish = Callable[[uuid.UUID], None]


def publish_backoff(attempts: int, rng: Callable[[], float] = random.random) -> timedelta:
    """Delay before retrying a record that has failed ``attempts`` times: 1 s doubling,
    jittered by +/-20 % so failed records do not retry in lockstep, capped at 60 s."""
    if attempts < 1:
        raise ValueError("attempts must be at least 1")
    base: timedelta = min(MAX_BACKOFF, FIRST_BACKOFF * 2 ** min(attempts - 1, 32))
    jitter = 1 - BACKOFF_JITTER + 2 * BACKOFF_JITTER * rng()
    jittered: timedelta = base * jitter
    return min(MAX_BACKOFF, jittered)


@dataclass(frozen=True)
class BatchResult:
    claimed: int
    published: int
    failed: bool
    held_back: bool = False  # due records remain, over their tenant's limit


class DispatcherMetrics:
    """What only this process sees; the monitor reads the rest from PostgreSQL (ADR-042)."""

    def __init__(self, registry: CollectorRegistry) -> None:
        self.published = Counter(
            "wg_outbox_published", "Outbox records sent to the queue", registry=registry
        )
        self.publish_failures = Counter(
            "wg_outbox_publish_failures", "Failed tries to send a record", registry=registry
        )
        self.claims_lost = Counter(
            "wg_outbox_claims_lost",
            "Records another dispatcher took over, or deleted with their event",
            registry=registry,
        )


class OutboxDispatcher:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        publish: Publish,
        *,
        tenant_limit: int,
        batch_size: int = BATCH_SIZE,
        lease: timedelta = LEASE,
        stop: threading.Event | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        rng: Callable[[], float] = random.random,
        heartbeat_path: Path = HEARTBEAT_PATH,
        metrics: DispatcherMetrics | None = None,
    ) -> None:
        self._sessions = sessions
        self._publish = publish
        self._tenant_limit = tenant_limit
        self.batch_size = batch_size
        self._lease = lease
        self.stop = stop or threading.Event()
        self._monotonic = monotonic
        self._rng = rng
        self._heartbeat_path = heartbeat_path
        self._metrics = metrics or DispatcherMetrics(CollectorRegistry())

    @staticmethod
    def new_claim_token() -> uuid.UUID:
        return uuid.uuid4()

    def dispatch_once(self) -> BatchResult:
        token = self.new_claim_token()
        started = self._monotonic()
        with self._sessions() as session:
            claimer = OutboxClaimer(session)
            claimed = claimer.claim(token, self.batch_size, self._lease, self._tenant_limit)
            held_back = len(claimed) < self.batch_size and claimer.has_due()
            session.commit()
        deadline = started + self._lease.total_seconds() * LEASE_USABLE_FRACTION

        published = 0
        for index, record in enumerate(claimed):
            if self.stop.is_set() or self._monotonic() >= deadline:
                self._release(token, claimed[index:], timedelta(0))
                break
            try:
                self._publish(record.event_id)
            except Exception as exc:  # any broker error: retry later, never give up
                self._fail(token, record, exc, claimed[index + 1 :])
                return BatchResult(len(claimed), published, failed=True)
            if self._mark(token, record, claimed[index + 1 :]):
                published += 1
                self._metrics.published.inc()
            touch(self._heartbeat_path)  # alive: a long pass must not look stale

        if published:
            logger.info("outbox_published", extra={"count": published})
        return BatchResult(len(claimed), published, failed=False, held_back=held_back)

    def run(self) -> None:
        """Dispatch until ``stop`` is set. Survives database outages; other errors propagate."""
        db_errors = 0
        failed_passes = 0  # consecutive passes whose publish failed: the broker is down
        while not self.stop.is_set():
            try:
                result = self.dispatch_once()
            except SQLAlchemyError as exc:
                db_errors += 1
                delay = db_error_wait(db_errors)
                logger.warning(
                    "outbox_dispatch_error",
                    extra={"error_type": type(exc).__name__, "retry_in_seconds": delay},
                )
                self.wait(delay)
                continue
            db_errors = 0
            touch(self._heartbeat_path)  # healthy: the database answered this pass
            if result.published:
                failed_passes = 0
            if result.failed:
                # Back off the whole process, not only the failed record: records captured
                # meanwhile are due at once and would otherwise probe the broker every pass.
                failed_passes += 1
                self.wait(publish_backoff(failed_passes, self._rng).total_seconds())
            elif result.held_back:
                self.wait(LIMITED_POLL_INTERVAL_SECONDS)
            elif result.claimed < self.batch_size:
                self.wait(POLL_INTERVAL_SECONDS)

    def wait(self, seconds: float) -> None:
        self.stop.wait(seconds)

    def _mark(self, token: uuid.UUID, record: ClaimedRecord, rest: list[ClaimedRecord]) -> bool:
        """Mark ``record`` published. On a database error, release ``rest`` (best effort) so it
        is not stuck until the lease ends, and re-raise: ``record`` is published again later."""
        try:
            with self._sessions() as session:
                marked = OutboxClaimer(session).mark_published(token, record.id)
                session.commit()
        except SQLAlchemyError:
            logger.warning("outbox_mark_failed", extra=_ids(record))
            self._release_best_effort(token, rest)
            raise
        if not marked:  # re-claimed after its lease (a duplicate), or deleted with its old event
            self._metrics.claims_lost.inc()
            logger.warning("outbox_claim_lost", extra=_ids(record))
        return marked

    def _release_best_effort(self, token: uuid.UUID, records: list[ClaimedRecord]) -> None:
        try:
            self._release(token, records, timedelta(0))
        except SQLAlchemyError as exc:  # the lease still frees them
            logger.warning("outbox_release_failed", extra={"error_type": type(exc).__name__})

    def _fail(
        self,
        token: uuid.UUID,
        record: ClaimedRecord,
        exc: Exception,
        rest: list[ClaimedRecord],
    ) -> None:
        self._metrics.publish_failures.inc()
        attempts = record.publish_attempts + 1
        backoff = publish_backoff(attempts, self._rng)
        error_type = type(exc).__name__
        with self._sessions() as session:
            claimer = OutboxClaimer(session)
            recorded = claimer.record_failure(token, record.id, error_type, backoff)
            claimer.release(token, [r.id for r in rest], backoff)
            session.commit()
        if not recorded:
            self._metrics.claims_lost.inc()
            logger.warning("outbox_claim_lost", extra=_ids(record))
        # Never the exception message: broker errors can embed connection details.
        logger.warning(
            "outbox_publish_failed",
            extra={
                **_ids(record),
                "publish_attempts": attempts,
                "error_type": error_type,
                "retry_in_seconds": round(backoff.total_seconds(), 3),
                "held_back": len(rest),
            },
        )

    def _release(self, token: uuid.UUID, records: list[ClaimedRecord], delay: timedelta) -> None:
        with self._sessions() as session:
            OutboxClaimer(session).release(token, [r.id for r in records], delay)
            session.commit()


def _ids(record: ClaimedRecord) -> dict[str, str]:
    return {"outbox_id": str(record.id), "event_id": str(record.event_id)}


def main() -> None:
    settings = DispatcherSettings()
    install_worker_logging(settings)
    engine = create_sync_db_engine(settings)
    celery_app = create_celery_app(settings)
    registry = new_registry()
    add_heartbeat_age(registry, HEARTBEAT_PATH)
    dispatcher = OutboxDispatcher(
        sessionmaker(engine, expire_on_commit=False),
        partial(enqueue_delivery, celery_app),
        tenant_limit=settings.tenant_delivery_limit,
        stop=stop_on_signals(),
        metrics=DispatcherMetrics(registry),
    )
    logger.info("outbox_dispatcher_started")
    try:
        serve_metrics(settings, registry)
        dispatcher.run()
    except Exception:
        # Through the JSON formatter (which withholds exception messages in deployed
        # environments), not Python's plain-text excepthook. Compose restarts the process.
        logger.exception("outbox_dispatcher_crashed")
        raise SystemExit(1) from None
    finally:
        engine.dispose()
        logger.info("outbox_dispatcher_stopped")


if __name__ == "__main__":
    main()
