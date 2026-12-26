"""Tenant-scoped access to captured events (ADR-017)."""

import uuid
from dataclasses import dataclass

from sqlalchemy import inspect, select
from sqlalchemy.dialects.postgresql import insert

from app.db.tenancy import TenantMismatchError, TenantScopedRepository
from app.modules.events.models import EventStatus, WebhookEvent
from app.modules.events.states import REPLAYABLE_STATUSES


@dataclass(frozen=True)
class DeliveryState:
    """An event's delivery state, without the captured request (up to 1 MiB)."""

    endpoint_id: uuid.UUID
    status: EventStatus
    generation: int


class EventRepository(TenantScopedRepository[WebhookEvent]):
    model = WebhookEvent

    async def insert_unless_duplicate(self, event: WebhookEvent) -> bool:
        """Insert ``event`` for this tenant; False if its dedupe key is already taken.

        ON CONFLICT on the partial unique index: a concurrent capture with the same key
        waits for the first to commit or roll back, so exactly one event is stored (ADR-022).
        """
        # Same ownership rules as add(): new objects only, never another tenant's.
        if not inspect(event).transient:
            raise TenantMismatchError("insert_unless_duplicate() accepts only new objects")
        if event.user_id is not None and event.user_id != self._tenant.tenant_id:
            raise TenantMismatchError("WebhookEvent belongs to a different tenant")
        values = {
            attr.key: getattr(event, attr.key)
            for attr in inspect(WebhookEvent).column_attrs
            if attr.key != "user_id"
        }
        result = await self._session.execute(
            insert(WebhookEvent)
            .values(**values, user_id=self._tenant.tenant_id)
            .on_conflict_do_nothing(
                index_elements=["endpoint_id", "dedupe_key"],
                index_where=WebhookEvent.dedupe_key.is_not(None),
            )
            .returning(WebhookEvent.id)
        )
        return result.first() is not None

    async def find_by_dedupe_key(self, endpoint_id: uuid.UUID, key: str) -> uuid.UUID | None:
        result = await self._session.execute(
            select(WebhookEvent.id).where(
                self._owned(),
                WebhookEvent.endpoint_id == endpoint_id,
                WebhookEvent.dedupe_key == key,
            )
        )
        return result.scalar_one_or_none()

    async def lock_state(self, event_id: uuid.UUID) -> DeliveryState | None:
        """Lock the event until the transaction ends, as a worker's claim does."""
        result = await self._session.execute(
            select(WebhookEvent.endpoint_id, WebhookEvent.status, WebhookEvent.current_generation)
            .where(self._owned(), WebhookEvent.id == event_id)
            .with_for_update(key_share=True)
        )
        row = result.one_or_none()
        if row is None:
            return None
        return DeliveryState(row.endpoint_id, EventStatus(row.status), row.current_generation)

    async def start_generation(self, event_id: uuid.UUID, generation: int) -> None:
        """Make a delivered or dead event pending again, with no attempts. Lock it first."""
        started = await self._update_one(
            event_id,
            WebhookEvent.status.in_(REPLAYABLE_STATUSES),
            WebhookEvent.current_generation == generation - 1,
            values={
                "status": EventStatus.PENDING,
                "current_generation": generation,
                "attempt_count": 0,
                "delivered_at": None,
                "last_error": None,
            },
        )
        if not started:
            raise RuntimeError("only a delivered or dead event can start its next generation")
