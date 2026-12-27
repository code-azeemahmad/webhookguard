"""Deletes webhooks after their retention period (T065, ADR-050).

``ExpiredEventPurger`` is a named system-process class (ADR-017 category 3), allowlisted in the
tenant code guard. The database deletes an event's attempts and outbox records with it. Times
come from the database clock. Callers own the transaction.
"""

from collections import Counter
from datetime import timedelta

from sqlalchemy import and_, delete, func, not_, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.dml import ReturningDelete

from app.modules.events.models import EventStatus, WebhookEvent

_NOW = func.statement_timestamp()


class ExpiredEventPurger:
    """System process: deletes events of all tenants that are older than the period."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def purge(self, keep: timedelta, limit: int) -> Counter[EventStatus]:
        """Delete up to ``limit`` events, the oldest first; return how many in each state."""
        statuses = self._session.execute(self.statement(keep, limit)).scalars()
        return Counter(EventStatus(status) for status in statuses)

    def statement(self, keep: timedelta, limit: int) -> ReturningDelete[EventStatus]:
        # A request on its way still gets its result recorded; the event goes in a later round.
        being_sent = and_(
            WebhookEvent.status == EventStatus.PROCESSING, WebhookEvent.lease_expires_at > _NOW
        )
        expired = (
            select(WebhookEvent.id)
            .where(WebhookEvent.received_at < _NOW - keep, not_(being_sent))
            .order_by(WebhookEvent.received_at)
            .limit(limit)
        )
        # Repeats the condition: a worker may claim an event between the search and the deletion,
        # and PostgreSQL then checks only this part again.
        return (
            delete(WebhookEvent)
            .where(WebhookEvent.id.in_(expired), not_(being_sent))
            .returning(WebhookEvent.status)
        )
