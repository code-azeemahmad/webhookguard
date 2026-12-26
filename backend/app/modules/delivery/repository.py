"""Tenant-scoped reading of the attempt history (ADR-017). Workers write it: attempts.py."""

import uuid
from collections.abc import Sequence

from sqlalchemy import tuple_

from app.db.tenancy import TenantScopedRepository
from app.modules.delivery.models import DeliveryAttempt


class AttemptRepository(TenantScopedRepository[DeliveryAttempt]):
    model = DeliveryAttempt

    async def list_for_event(
        self, event_id: uuid.UUID, after: tuple[int, int] | None, limit: int
    ) -> Sequence[DeliveryAttempt]:
        """Oldest first, after the given generation and attempt number."""
        position = (DeliveryAttempt.generation, DeliveryAttempt.attempt_number)
        statement = self._select().where(DeliveryAttempt.event_id == event_id)
        if after is not None:
            statement = statement.where(tuple_(*position) > after)
        result = await self._session.execute(statement.order_by(*position).limit(limit))
        return result.scalars().all()
