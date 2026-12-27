"""Figures over a tenant's webhooks (ADR-052, ADR-053)."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, Integer, Subquery, and_, case, func, or_, select
from sqlalchemy.dialects.postgresql import array

from app.db.tenancy import TenantScopedRepository
from app.modules.events.models import EventStatus, WebhookEvent

_WAITING = (EventStatus.PENDING, EventStatus.PROCESSING, EventStatus.RETRY_SCHEDULED)


@dataclass(frozen=True)
class DeliveryFigures:
    received: int = 0
    delivered: int = 0
    dead: int = 0
    waiting: int = 0
    cancelled: int = 0
    retried: int = 0
    median_seconds: float | None = None  # None: nothing was delivered
    p95_seconds: float | None = None


@dataclass(frozen=True)
class Report:
    buckets: dict[int, DeliveryFigures]  # by position, without the empty ones
    endpoints: dict[uuid.UUID, DeliveryFigures]


def _seconds(later: Any, earlier: Any) -> ColumnElement[float]:
    # Not extract(): it calculates with "numeric", which took twice as long for all of this.
    return func.date_part("epoch", later - earlier)


class DeliveryFiguresRepository(TenantScopedRepository[WebhookEvent]):
    model = WebhookEvent

    async def since(self, received_from: datetime) -> DeliveryFigures:
        """Counts by current state, and the time from receipt to delivery."""
        events = self.events_since(received_from)
        return _figures((await self._session.execute(select(*_columns(events)))).one())

    async def report(
        self,
        received_from: datetime,
        bucket: timedelta,
        bucket_count: int,
        endpoint_id: uuid.UUID | None,
    ) -> Report:
        """The same figures for each part of the period and for each endpoint, read only once."""
        events = self.events_since(received_from, endpoint_id)
        position = func.floor(events.c.age / bucket.total_seconds()).cast(Integer)
        # A webhook that arrived after the period was calculated belongs to the last part.
        split = select(events, func.least(position, bucket_count - 1).label("position")).subquery()
        rows = await self._session.execute(
            select(split.c.position, split.c.endpoint_id, *_columns(split)).group_by(
                func.grouping_sets(split.c.position, split.c.endpoint_id)
            )
        )
        buckets, endpoints = {}, {}
        for in_position, of_endpoint, *values in rows:
            if of_endpoint is None:
                buckets[in_position] = _figures(values)
            else:
                endpoints[of_endpoint] = _figures(values)
        return Report(buckets, endpoints)

    def events_since(
        self, received_from: datetime, endpoint_id: uuid.UUID | None = None
    ) -> Subquery:
        """Reads only columns of the index ix_webhook_events_figures, so not the webhooks."""
        event = WebhookEvent
        # A replay starts long after the receipt, so replayed events have no meaningful time.
        timed = and_(event.status == EventStatus.DELIVERED, event.current_generation == 1)
        # Never negative, although two clocks are involved: the API's and the database's.
        took = func.greatest(_seconds(event.delivered_at, event.received_at), 0.0)
        statement = select(
            event.endpoint_id,
            event.status,
            or_(event.attempt_count > 1, event.status == EventStatus.RETRY_SCHEDULED).label(
                "retried"
            ),
            _seconds(event.received_at, received_from).label("age"),
            case((timed, took)).label("took"),
        ).where(self._owned(), event.received_at >= received_from)
        if endpoint_id is not None:
            statement = statement.where(event.endpoint_id == endpoint_id)
        return statement.subquery()


def _columns(events: Subquery) -> list[ColumnElement[Any]]:
    """In the order of DeliveryFigures."""
    count, status = func.count(), events.c.status
    return [
        count,
        count.filter(status == EventStatus.DELIVERED),
        count.filter(status == EventStatus.DEAD),
        count.filter(status.in_(_WAITING)),
        count.filter(status == EventStatus.CANCELLED),
        count.filter(events.c.retried),
        func.percentile_cont(array([0.5, 0.95])).within_group(events.c.took),
    ]


def _figures(values: Sequence[Any]) -> DeliveryFigures:
    *counts, times = values
    return DeliveryFigures(*counts, *(times or (None, None)))
