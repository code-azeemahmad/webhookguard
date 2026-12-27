"""Figures over a tenant's webhooks (ADR-052)."""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Float, extract, func, select
from sqlalchemy.dialects.postgresql import array

from app.db.tenancy import TenantScopedRepository
from app.modules.events.models import EventStatus, WebhookEvent

_WAITING = (EventStatus.PENDING, EventStatus.PROCESSING, EventStatus.RETRY_SCHEDULED)


@dataclass(frozen=True)
class DeliveryFigures:
    received: int
    delivered: int
    dead: int
    waiting: int
    cancelled: int
    median_seconds: float | None  # None: nothing was delivered
    p95_seconds: float | None


class DeliveryFiguresRepository(TenantScopedRepository[WebhookEvent]):
    model = WebhookEvent

    async def since(self, received_from: datetime) -> DeliveryFigures:
        """Counts by current state, and the time from receipt to delivery.

        A replay starts long after the receipt, so replayed events have no meaningful time.
        """
        status = WebhookEvent.status
        count = func.count()
        # Never negative, although two clocks are involved: the API's and the database's.
        seconds = func.greatest(
            extract("epoch", WebhookEvent.delivered_at - WebhookEvent.received_at), 0
        ).cast(Float)
        percentiles = (
            func.percentile_cont(array([0.5, 0.95]))
            .within_group(seconds)
            .filter(status == EventStatus.DELIVERED, WebhookEvent.current_generation == 1)
        )
        row = (
            await self._session.execute(
                select(
                    count,
                    count.filter(status == EventStatus.DELIVERED),
                    count.filter(status == EventStatus.DEAD),
                    count.filter(status.in_(_WAITING)),
                    count.filter(status == EventStatus.CANCELLED),
                    percentiles,
                ).where(self._owned(), WebhookEvent.received_at >= received_from)
            )
        ).one()
        received, delivered, dead, waiting, cancelled, times = row
        median, p95 = times or (None, None)
        return DeliveryFigures(received, delivered, dead, waiting, cancelled, median, p95)
