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
    tuple_,
    union_all,
)
from sqlalchemy.orm import Session

from app.modules.auth.models import User
from app.modules.delivery.models import AttemptStatus, DeliveryAttempt
from app.modules.delivery.recovery import claimable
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
_NOW = func.statement_timestamp()


@dataclass(frozen=True)
class DeliverySnapshot:
    due: dict[str, int]  # by event status; held events are not due
    oldest_expired_lease_seconds: float  # 0: none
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
        due, oldest, customers = self._due()
        waiting, waiting_oldest = self._session.execute(
            select(func.count(), _age(func.min(OutboxRecord.created_at))).where(
                OutboxRecord.published_at.is_(None)
            )
        ).one()
        attempts, durations = self._recent_attempts()
        connections, connections_max = self._session.execute(
            text(
                "SELECT count(*), current_setting('max_connections')::int FROM pg_stat_activity"
                " WHERE backend_type = 'client backend' OR backend_type IS NULL"
            )
        ).one()
        return DeliverySnapshot(
            due=due,
            oldest_expired_lease_seconds=oldest,
            customers_waiting_long=customers,
            scheduled=self._count(
                has_status(EventStatus.RETRY_SCHEDULED), WebhookEvent.next_attempt_at > _NOW
            ),
            in_progress=self._count(
                has_status(EventStatus.PROCESSING), WebhookEvent.lease_expires_at > _NOW
            ),
            dead=self._count(has_status(EventStatus.DEAD)),
            outbox_waiting=waiting,
            outbox_oldest_seconds=_seconds(waiting_oldest),
            attempts=attempts,
            durations=durations,
            last_attempt_seconds=self._last_attempt(),
            database_connections=connections,
            database_connections_max=connections_max,
        )

    def _count(self, *conditions: ColumnElement[bool]) -> int:
        statement = select(func.count()).select_from(WebhookEvent).where(*conditions)
        return self._session.execute(statement).scalar_one()

    def _due(self) -> tuple[dict[str, int], float, int]:
        """Due events by status, the age of the oldest expired lease, and how many customers have
        waited for long."""
        events = self._due_events()
        long_waiting = func.count(events.c.user_id.distinct()).filter(
            events.c.since <= _NOW - LONG_WAIT
        )
        rows = self._session.execute(
            select(
                events.c.status, func.count(), _age(func.min(events.c.since)), long_waiting
            ).group_by(func.grouping_sets(tuple_(events.c.status), tuple_()))
        ).all()
        by_status = {row[0]: row for row in rows}  # None: all of them together
        expired = by_status.get(EventStatus.PROCESSING.value)
        return (
            {s.value: by_status[s.value][1] if s.value in by_status else 0 for s in DUE_STATES},
            _seconds(expired[2]) if expired else 0.0,
            by_status[None][3],
        )

    def _due_events(self) -> Subquery:
        since = {
            EventStatus.PENDING: WebhookEvent.received_at,
            EventStatus.RETRY_SCHEDULED: WebhookEvent.next_attempt_at,
            EventStatus.PROCESSING: WebhookEvent.lease_expires_at,
        }
        return union_all(*(self._due_in(s, since[s]) for s in DUE_STATES)).subquery("due")

    @staticmethod
    def _due_in(status: EventStatus, since: Any) -> Select[Any]:
        statement = (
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
            .where(has_status(status), claimable())
        )
        return statement if status is EventStatus.PENDING else statement.where(since <= _NOW)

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
