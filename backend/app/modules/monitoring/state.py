"""Reads how deliveries are going, over all customers (T060, ADR-042).

``DeliveryStateReader`` is a named system-process class (ADR-017 category 3), allowlisted in the
tenant code guard. It only reads, and returns numbers without any ID. Its database role sees no
payloads, destinations or email addresses. Times come from the database clock.
"""

import math
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import (
    ColumnElement,
    Select,
    Subquery,
    and_,
    extract,
    func,
    literal,
    literal_column,
    select,
    text,
    true,
    tuple_,
    union_all,
)
from sqlalchemy.orm import Session

from app.modules.auth.models import User
from app.modules.delivery.models import AttemptStatus, DeliveryAttempt
from app.modules.endpoints.models import WebhookEndpoint
from app.modules.events.models import EventStatus, WebhookEvent, has_status
from app.modules.outbox.models import OutboxRecord

RECENT = timedelta(minutes=5)
LONG_WAIT = timedelta(minutes=15)
QUANTILES = (0.5, 0.95)
# What an event can wait for: its first attempt, its next one, or a worker that never finished.
DUE_STATES = (EventStatus.PENDING, EventStatus.RETRY_SCHEDULED, EventStatus.PROCESSING)
OUTCOMES = tuple(s for s in AttemptStatus if s is not AttemptStatus.STARTED)
SENT = (AttemptStatus.SUCCEEDED.value, AttemptStatus.FAILED.value)
# Not on hold (ADR-018, ADR-026). Events of deleted endpoints are only waiting to be cancelled.
_DELIVERABLE = and_(
    WebhookEndpoint.deleted_at.is_(None), WebhookEndpoint.paused_at.is_(None), User.is_active
)
# Counting stops here, so that one long backlog does not make the monitor too slow to report.
MAX_PENDING_PER_ENDPOINT = 10_000
MAX_OUTBOX = 100_000
_NOW = func.statement_timestamp()


@dataclass(frozen=True)
class DeliverySnapshot:
    due: dict[str, int]  # by event status; held events are not due
    oldest_expired_lease_seconds: float  # not queued again; 0: none
    customers_waiting_long: int
    scheduled: int  # retries whose time has not come
    in_progress: int
    dead: int
    outbox_waiting: int
    outbox_oldest_seconds: float  # 0: none waiting
    attempts: dict[str, int]  # finished within RECENT, by outcome
    durations: dict[str, float]  # seconds by quantile; empty if nothing was sent
    last_attempt_seconds: float  # since a request was last sent; infinite: never
    database_connections: int
    database_connections_max: int


def _age(moment: Any) -> ColumnElement[Any]:
    """In seconds."""
    return extract("epoch", _NOW - moment)


class DeliveryStateReader:
    """System process: counts events, attempts and outbox records, over all tenants."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def read(self) -> DeliverySnapshot:
        due, customers = self._due()
        waiting, waiting_oldest = self._outbox()
        attempts, durations = self._recent_attempts()
        connections, connections_max = self._session.execute(
            text(
                "SELECT count(*), current_setting('max_connections')::int FROM pg_stat_activity"
                " WHERE datname = current_database()"
            )
        ).one()
        return DeliverySnapshot(
            due=due,
            oldest_expired_lease_seconds=self._oldest_abandoned(),
            customers_waiting_long=customers,
            scheduled=self._count(
                has_status(EventStatus.RETRY_SCHEDULED), WebhookEvent.next_attempt_at > _NOW
            ),
            in_progress=self._count(
                has_status(EventStatus.PROCESSING), WebhookEvent.lease_expires_at > _NOW
            ),
            dead=self._count(has_status(EventStatus.DEAD)),
            outbox_waiting=waiting,
            outbox_oldest_seconds=waiting_oldest,
            attempts=attempts,
            durations=durations,
            last_attempt_seconds=self._last_attempt(),
            database_connections=connections,
            database_connections_max=connections_max,
        )

    def _outbox(self) -> tuple[int, float]:
        """How many records wait to be sent (up to MAX_OUTBOX), and the age of the oldest.
        Beyond MAX_OUTBOX, a record that keeps failing may be missed: its turn moves back."""
        records = (
            select(OutboxRecord.created_at)
            .where(OutboxRecord.published_at.is_(None))
            .order_by(OutboxRecord.available_at, OutboxRecord.id)
            .limit(MAX_OUTBOX)
            .subquery()
        )
        count, oldest = self._session.execute(
            select(func.count(), _age(func.min(records.c.created_at)))
        ).one()
        return count, _seconds(oldest)

    def _count(self, *conditions: ColumnElement[bool]) -> int:
        statement = select(func.count()).select_from(WebhookEvent).where(*conditions)
        return self._session.execute(statement).scalar_one()

    def _due(self) -> tuple[dict[str, int], int]:
        """Due events by status, and how many customers have waited for long."""
        events = self._due_events()
        long_waiting = func.count(events.c.user_id.distinct()).filter(
            events.c.since <= _NOW - LONG_WAIT
        )
        rows = self._session.execute(
            select(events.c.status, func.count(), long_waiting).group_by(
                func.grouping_sets(tuple_(events.c.status), tuple_())
            )
        ).all()
        by_status = {row[0]: row for row in rows}  # None: all of them together
        return (
            {s.value: by_status[s.value][1] if s.value in by_status else 0 for s in DUE_STATES},
            by_status[None][2],
        )

    def _oldest_abandoned(self) -> float:
        """How long ago the oldest lease ran out that nobody has queued again. One that is queued
        may rightly wait behind its customer's other events (ADR-029)."""
        queued = select(OutboxRecord.event_id).where(
            OutboxRecord.event_id == WebhookEvent.id, OutboxRecord.published_at.is_(None)
        )
        leases = self._overdue(EventStatus.PROCESSING, WebhookEvent.lease_expires_at)
        abandoned = leases.where(~queued.exists()).subquery()
        age = self._session.execute(select(_age(func.min(abandoned.c.since)))).scalar_one()
        return _seconds(age)

    def _due_events(self) -> Subquery:
        return union_all(
            self._pending(),
            self._overdue(EventStatus.RETRY_SCHEDULED, WebhookEvent.next_attempt_at),
            self._overdue(EventStatus.PROCESSING, WebhookEvent.lease_expires_at),
        ).subquery("due")

    @staticmethod
    def _pending() -> Select[Any]:
        """Looked up per endpoint, as the sweeper does: a held backlog, which a customer
        can grow at will, is never read."""
        events = (
            select(WebhookEvent.received_at.label("since"))
            .where(
                has_status(EventStatus.PENDING),
                WebhookEvent.endpoint_id == WebhookEndpoint.id,
                WebhookEvent.user_id == WebhookEndpoint.user_id,
            )
            .limit(MAX_PENDING_PER_ENDPOINT)
            .correlate(WebhookEndpoint)
            .lateral("pending")
        )
        return (
            select(
                literal(EventStatus.PENDING.value).label("status"),
                WebhookEndpoint.user_id.label("user_id"),
                events.c.since,
            )
            .join(User, User.id == WebhookEndpoint.user_id)
            .join(events, true())
            .where(_DELIVERABLE)
        )

    @staticmethod
    def _overdue(status: EventStatus, since: Any) -> Select[Any]:
        return (
            select(
                literal(status.value).label("status"),
                WebhookEvent.user_id.label("user_id"),
                since.label("since"),
            )
            .join(
                WebhookEndpoint,
                and_(
                    WebhookEndpoint.id == WebhookEvent.endpoint_id,
                    WebhookEndpoint.user_id == WebhookEvent.user_id,
                ),
            )
            .join(User, User.id == WebhookEvent.user_id)
            .where(has_status(status), since <= _NOW, _DELIVERABLE)
        )

    def _recent_attempts(self) -> tuple[dict[str, int], dict[str, float]]:
        recent = DeliveryAttempt.completed_at >= _NOW - RECENT
        counts = self._session.execute(
            select(DeliveryAttempt.status, func.count())
            .where(recent)
            .group_by(DeliveryAttempt.status)
        ).all()
        found = {status: count for status, count in counts}
        quantiles = self._session.execute(
            select(
                *(
                    func.percentile_cont(literal_column(str(q))).within_group(
                        DeliveryAttempt.duration_ms
                    )
                    for q in QUANTILES
                )
            ).where(recent, DeliveryAttempt.status.in_(SENT))
        ).one()
        return (
            {outcome.value: found.get(outcome.value, 0) for outcome in OUTCOMES},
            {str(q): v / 1000 for q, v in zip(QUANTILES, quantiles, strict=True) if v is not None},
        )

    def _last_attempt(self) -> float:
        age = self._session.execute(
            select(_age(DeliveryAttempt.completed_at))
            .where(DeliveryAttempt.completed_at.is_not(None), DeliveryAttempt.status.in_(SENT))
            .order_by(DeliveryAttempt.completed_at.desc())
            .limit(1)
        ).scalar_one_or_none()
        return math.inf if age is None else _seconds(age)


def _seconds(age: Any) -> float:
    """Never negative: times from another clock can lie slightly in the future."""
    return 0.0 if age is None else max(0.0, float(age))
