"""Tenant-scoped access to captured events (ADR-017)."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Row, Select, and_, func, inspect, select, tuple_
from sqlalchemy.dialects.postgresql import insert

from app.db.tenancy import TenantMismatchError, TenantScopedRepository
from app.modules.endpoints.models import WebhookEndpoint
from app.modules.events.cursors import EventCursor
from app.modules.events.models import EventStatus, WebhookEvent, has_status
from app.modules.events.payloads import BODY_PREVIEW_BYTES
from app.modules.events.states import REPLAYABLE_STATUSES

# Never whole rows: a body can be 1 MiB.
_SUMMARY: tuple[Any, ...] = (
    WebhookEvent.id,
    WebhookEvent.endpoint_id,
    WebhookEvent.status,
    WebhookEvent.current_generation.label("generation"),
    WebhookEvent.attempt_count,
    WebhookEvent.next_attempt_at,
    WebhookEvent.last_error,
    WebhookEvent.signature_verified,
    WebhookEvent.received_at,
    WebhookEvent.delivered_at,
)
_PAYLOAD: tuple[Any, ...] = (
    WebhookEvent.query_string,
    WebhookEvent.headers,
    func.substring(WebhookEvent.body, 1, BODY_PREVIEW_BYTES).label("body_preview"),
    func.octet_length(WebhookEvent.body).label("body_size"),
)

_ITS_ENDPOINT = and_(
    WebhookEndpoint.id == WebhookEvent.endpoint_id,
    WebhookEndpoint.user_id == WebhookEvent.user_id,
)


@dataclass(frozen=True)
class EventFilters:
    status: EventStatus | None = None
    endpoint_id: uuid.UUID | None = None
    received_from: datetime | None = None  # included
    received_to: datetime | None = None  # not included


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

    async def list_page(
        self, filters: EventFilters, after: EventCursor | None, limit: int
    ) -> Sequence[Row[Any]]:
        """Newest first, after the cursor's event. Equal times are ordered by ID."""
        statement = self.page_statement(filters, after, limit)
        rows: Sequence[Row[Any]] = (await self._session.execute(statement)).all()
        return rows

    def page_statement(
        self, filters: EventFilters, after: EventCursor | None, limit: int
    ) -> Select[Any]:
        position = (WebhookEvent.received_at, WebhookEvent.id)
        statement = select(*_SUMMARY).where(self._owned())
        if filters.status is not None:
            statement = statement.where(has_status(filters.status))
        if filters.endpoint_id is not None:
            statement = statement.where(WebhookEvent.endpoint_id == filters.endpoint_id)
        if filters.received_from is not None:
            statement = statement.where(WebhookEvent.received_at >= filters.received_from)
        if filters.received_to is not None:
            statement = statement.where(WebhookEvent.received_at < filters.received_to)
        if after is not None:
            statement = statement.where(tuple_(*position) < (after.received_at, after.id))
        return statement.order_by(*(column.desc() for column in position)).limit(limit)

    async def get_detail(self, event_id: uuid.UUID, *, with_payload: bool) -> Row[Any] | None:
        columns = (*_SUMMARY, WebhookEvent.method, WebhookEvent.content_type)
        statement = select(*columns).where(self._owned(), WebhookEvent.id == event_id)
        if with_payload:
            statement = statement.add_columns(*_PAYLOAD, WebhookEndpoint.hidden_fields).join(
                WebhookEndpoint, _ITS_ENDPOINT
            )
        return (await self._session.execute(statement)).one_or_none()

    async def hidden_fields(self, event_id: uuid.UUID) -> list[str] | None:
        """What the event's endpoint hides, also if it was deleted. None: no such event."""
        result = await self._session.execute(
            select(WebhookEndpoint.hidden_fields)
            .join(WebhookEvent, _ITS_ENDPOINT)
            .where(self._owned(), WebhookEvent.id == event_id)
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
