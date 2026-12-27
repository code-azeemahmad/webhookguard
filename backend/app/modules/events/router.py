"""Event routes (docs/api.md). Accept a session or an API key (ADR-016).

Only a session sees captured requests and destination answers (ADR-032).
"""

import uuid
from http import HTTPStatus
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from app.api.principal import CurrentActor, CurrentTenant, MayViewPayloads
from app.api.rate_limits import limited
from app.common.envelope import page, success
from app.common.rate_limits import EVENT_READS, REPLAYS
from app.modules.auth.dependencies import no_store
from app.modules.events.dependencies import EventServiceDep
from app.modules.events.repository import EventFilters
from app.modules.events.schemas import (
    AttemptOut,
    EventDetailOut,
    EventListQuery,
    EventOut,
    PageQuery,
    ReplayOut,
)

router = APIRouter(prefix="/events", tags=["events"], dependencies=[Depends(no_store)])
READ_LIMIT = [Depends(limited(EVENT_READS))]


# Principal parameters come first: credentials are checked before the service is built.
@router.get("", dependencies=READ_LIMIT)
async def list_events(
    tenant: CurrentTenant, service: EventServiceDep, query: Annotated[EventListQuery, Query()]
) -> dict[str, Any]:
    filters = EventFilters(
        status=query.status,
        endpoint_id=query.endpoint_id,
        received_from=query.received_from,
        received_to=query.received_to,
    )
    events = await service.list_events(tenant, filters, query.cursor, query.limit)
    items = [EventOut.model_validate(row).model_dump(mode="json") for row in events.items]
    return page(items, events.next_cursor)


@router.get("/{event_id}", dependencies=READ_LIMIT)
async def get_event(
    event_id: uuid.UUID,
    tenant: CurrentTenant,
    may_view_payloads: MayViewPayloads,
    service: EventServiceDep,
) -> dict[str, Any]:
    event = await service.get(tenant, event_id, with_payload=may_view_payloads)
    out = EventDetailOut.of(event, with_payload=may_view_payloads)
    return success(out.model_dump(mode="json"))


@router.get("/{event_id}/attempts", dependencies=READ_LIMIT)
async def list_attempts(
    event_id: uuid.UUID,
    tenant: CurrentTenant,
    may_view_payloads: MayViewPayloads,
    service: EventServiceDep,
    query: Annotated[PageQuery, Query()],
) -> dict[str, Any]:
    attempts, hidden_fields = await service.list_attempts(
        tenant, event_id, query.cursor, query.limit
    )
    items = [
        AttemptOut.of(attempt, hidden_fields, with_payload=may_view_payloads).model_dump(
            mode="json"
        )
        for attempt in attempts.items
    ]
    return page(items, attempts.next_cursor)


@router.post(
    "/{event_id}/replay",
    status_code=HTTPStatus.ACCEPTED,
    dependencies=[Depends(limited(REPLAYS))],
)
async def replay_event(
    event_id: uuid.UUID, tenant: CurrentTenant, actor: CurrentActor, service: EventServiceDep
) -> dict[str, Any]:
    replay = await service.replay(tenant, actor, event_id)
    return success(ReplayOut.model_validate(replay).model_dump(mode="json"))
