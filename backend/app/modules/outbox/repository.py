"""Tenant-scoped access to outbox records (ADR-017). The dispatcher's claim is T025."""

import uuid

from sqlalchemy import delete

from app.db.tenancy import TenantScopedRepository
from app.modules.outbox.models import OutboxRecord


class OutboxRepository(TenantScopedRepository[OutboxRecord]):
    model = OutboxRecord

    async def delete_for_event(self, event_id: uuid.UUID) -> None:
        await self._session.execute(
            delete(OutboxRecord).where(self._owned(), OutboxRecord.event_id == event_id)
        )
