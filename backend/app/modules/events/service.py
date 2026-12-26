"""Event use cases. Services commit before returning (ADR-012)."""

import uuid
from dataclasses import dataclass
from http import HTTPStatus

from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.clock import Clock, utc_now
from app.common.errors import AppError
from app.db.tenancy import TenantContext
from app.modules.audit.models import AuditAction
from app.modules.audit.trail import Actor, AuditTrail
from app.modules.endpoints.repository import EndpointRepository
from app.modules.events.models import EventStatus
from app.modules.events.repository import EventRepository
from app.modules.events.states import TERMINAL_STATUSES
from app.modules.outbox.models import OutboxRecord
from app.modules.outbox.repository import OutboxRepository


@dataclass(frozen=True)
class Replay:
    id: uuid.UUID
    status: EventStatus
    generation: int


def event_not_found() -> AppError:
    return AppError("EVENT_NOT_FOUND", "Event not found.", HTTPStatus.NOT_FOUND)


def event_in_progress() -> AppError:
    return AppError(
        "EVENT_IN_PROGRESS",
        "This event is still being delivered. It can be replayed once it has finished.",
        HTTPStatus.CONFLICT,
    )


def endpoint_deleted() -> AppError:
    return AppError(
        "ENDPOINT_DELETED", "The endpoint of this event was deleted.", HTTPStatus.CONFLICT
    )


class EventService:
    def __init__(self, session: AsyncSession, clock: Clock = utc_now) -> None:
        self._session = session
        self._clock = clock

    async def replay(self, tenant: TenantContext, actor: Actor, event_id: uuid.UUID) -> Replay:
        """Deliver a finished event again, as its next generation (ADR-031).

        The new state, its outbox record and the audit record commit together. A second replay
        waits for the row lock, then finds the event in progress.
        """
        events = EventRepository(self._session, tenant)
        state = await events.lock_state(event_id)
        if state is None:
            raise event_not_found()
        if state.status not in TERMINAL_STATUSES:
            raise event_in_progress()  # lock released by session teardown
        # Read without a lock: if it is deleted just after this, the worker cancels the event.
        if await EndpointRepository(self._session, tenant).get_live(state.endpoint_id) is None:
            raise endpoint_deleted()

        now = self._clock()
        generation = state.generation + 1
        await events.start_generation(event_id, generation)
        outbox = OutboxRepository(self._session, tenant)
        # The sweeper waits longer with every message sent for an event (ADR-027). Those of
        # earlier generations must not count.
        await outbox.delete_for_event(event_id)
        outbox.add(
            OutboxRecord(
                event_id=event_id,
                created_at=now,
                available_at=func.statement_timestamp(),  # the dispatcher's clock
            )
        )
        AuditTrail(self._session, tenant).record(
            actor,
            AuditAction.EVENT_REPLAYED,
            event_id,
            now,
            {"generation": generation, "previous_status": state.status.value},
        )
        await self._session.commit()
        return Replay(event_id, EventStatus.PENDING, generation)
