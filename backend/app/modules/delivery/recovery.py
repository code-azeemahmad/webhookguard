"""Finds events that nobody is working on and queues them again (T035, ADR-027).

``StalledEventRequeuer`` is a named system-process class (ADR-017 category 3), allowlisted in
the tenant code guard. It never changes an event: it adds an outbox record, the dispatcher
sends the event ID, and a worker decides through ``DeliveryClaimer``. A needless message is
therefore harmless, and there is still one path into ``processing`` (ADR-006). The new
record copies the event's owner in the same statement, so it cannot cross tenants.

Times come from the database clock. Callers own the transaction.
"""

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import (
    ColumnElement,
    DateTime,
    Interval,
    Select,
    and_,
    bindparam,
    false,
    func,
    insert,
    literal,
    null,
    or_,
    select,
    true,
    union_all,
)
from sqlalchemy.orm import Session
from sqlalchemy.sql.dml import ReturningInsert

from app.modules.auth.models import User
from app.modules.endpoints.models import WebhookEndpoint
from app.modules.events.models import EventStatus, WebhookEvent
from app.modules.outbox.models import OutboxRecord

_NOW = func.statement_timestamp()
# Arbitrary, but unique among this application's advisory locks (see migrations/locking.py).
SWEEP_LOCK_ID = 7_035_001
_MAX_DOUBLINGS = 20  # keeps the resend interval from overflowing


def _has_status(status: EventStatus) -> Any:
    # A constant in the SQL text, not a parameter: PostgreSQL uses a partial index only if
    # the query visibly repeats its condition.
    return WebhookEvent.status == bindparam(None, status.value, literal_execute=True)


def _claimable() -> ColumnElement[bool]:
    """Not held (ADR-018, ADR-026). A deleted endpoint's events count: the claim cancels them."""
    return or_(
        WebhookEndpoint.deleted_at.is_not(None),
        and_(WebhookEndpoint.paused_at.is_(None), User.is_active),
    )


class StalledEventRequeuer:
    """System process: queues stalled events again, across tenants."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def requeue(self, limit: int, resend_after: timedelta, resend_max: timedelta) -> int:
        """Add an outbox record for up to ``limit`` stalled events; return how many.

        A message counts as lost after ``resend_after``, doubling with each one sent, up to
        ``resend_max``. Returns 0 while another sweeper is at work. The lock lasts until the
        transaction ends, so the next sweeper sees these records and does not add them twice.
        """
        locked = self._session.execute(select(func.pg_try_advisory_xact_lock(SWEEP_LOCK_ID)))
        if not locked.scalar_one():
            return 0
        statement = self.statement(limit, resend_after, resend_max)
        return len(self._session.execute(statement).all())

    def statement(
        self, limit: int, resend_after: timedelta, resend_max: timedelta
    ) -> ReturningInsert[tuple[uuid.UUID]]:
        stalled = union_all(
            self._due(
                EventStatus.RETRY_SCHEDULED,
                WebhookEvent.next_attempt_at,
                resend_after,
                resend_max,
            ),
            self._due(
                EventStatus.PROCESSING, WebhookEvent.lease_expires_at, resend_after, resend_max
            ),
            self._pending(limit, resend_after, resend_max),
        ).subquery("stalled")
        # Tenants take turns, so one tenant's backlog cannot hold up the others. Due retries
        # and expired leases go before pending events, which have no due time.
        due_first = stalled.c.due_at.asc().nulls_last()
        turn = func.row_number().over(partition_by=stalled.c.user_id, order_by=due_first)
        batch = (
            select(func.gen_random_uuid(), stalled.c.user_id, stalled.c.event_id, _NOW, _NOW)
            .order_by(turn, due_first)
            .limit(limit)
        )
        columns = ["id", "user_id", "event_id", "created_at", "available_at"]
        # The database fills in the rest; Python-side defaults would need more column grants.
        new_records = insert(OutboxRecord).from_select(columns, batch, include_defaults=False)
        return new_records.returning(OutboxRecord.event_id)

    def _due(
        self, status: EventStatus, due_at: Any, resend_after: timedelta, resend_max: timedelta
    ) -> Select[Any]:
        """Events in ``status`` whose time ``due_at`` has come."""
        return (
            select(WebhookEvent.user_id, WebhookEvent.id.label("event_id"), due_at.label("due_at"))
            .join(
                WebhookEndpoint,
                and_(
                    WebhookEndpoint.id == WebhookEvent.endpoint_id,
                    WebhookEndpoint.user_id == WebhookEvent.user_id,
                ),
            )
            .join(User, User.id == WebhookEvent.user_id)
            .where(
                _has_status(status),
                due_at <= _NOW,
                _claimable(),
                ~self._on_its_way(resend_after, resend_max, OutboxRecord.published_at >= due_at),
            )
        )

    def _pending(self, limit: int, resend_after: timedelta, resend_max: timedelta) -> Select[Any]:
        """Pending events, looked up per claimable endpoint: a held backlog is never read."""
        events = (
            select(WebhookEvent.id.label("event_id"))
            .where(
                _has_status(EventStatus.PENDING),
                WebhookEvent.endpoint_id == WebhookEndpoint.id,
                WebhookEvent.user_id == WebhookEndpoint.user_id,
                ~self._on_its_way(resend_after, resend_max, true()),
            )
            .limit(limit)
            .correlate(WebhookEndpoint)
            .lateral("pending")
        )
        return (
            select(
                WebhookEndpoint.user_id,
                events.c.event_id,
                null().cast(DateTime(timezone=True)).label("due_at"),
            )
            .join(User, User.id == WebhookEndpoint.user_id)
            .join(events, true())
            .where(_claimable())
        )

    @staticmethod
    def _on_its_way(
        resend_after: timedelta, resend_max: timedelta, sent_since_due: ColumnElement[bool]
    ) -> ColumnElement[bool]:
        """Whether a message for the event is unsent, or was sent recently enough to wait for.

        Only messages sent since the event became due count: the one that led to a crash or a
        failed attempt is used up. The wait doubles with each, so a queue that is only slow
        does not fill up with duplicates.
        """
        doublings = func.least(func.count(OutboxRecord.published_at), _MAX_DOUBLINGS) - 1
        times = literal(resend_after).op("*", return_type=Interval())
        wait = func.least(times(func.power(2, doublings)), resend_max)
        waiting = or_(
            func.bool_or(OutboxRecord.published_at.is_(None)),
            func.max(OutboxRecord.published_at) >= _NOW - wait,
        )
        return (
            # No records at all: both conditions are NULL.
            select(func.coalesce(waiting, false()))
            .where(
                OutboxRecord.event_id == WebhookEvent.id,
                or_(OutboxRecord.published_at.is_(None), sent_since_due),
            )
            .correlate(WebhookEvent)
            .scalar_subquery()
        )
