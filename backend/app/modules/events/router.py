"""Event routes (docs/api.md). Accept a session or an API key (ADR-016)."""

import uuid
from http import HTTPStatus
from typing import Any

from fastapi import APIRouter, Depends

from app.api.principal import CurrentActor, CurrentTenant
from app.common.envelope import success
from app.modules.auth.dependencies import no_store
from app.modules.events.dependencies import EventServiceDep
from app.modules.events.schemas import ReplayOut

router = APIRouter(prefix="/events", tags=["events"], dependencies=[Depends(no_store)])


# Principal parameters come first: credentials are checked before the service is built.
@router.post("/{event_id}/replay", status_code=HTTPStatus.ACCEPTED)
async def replay_event(
    event_id: uuid.UUID, tenant: CurrentTenant, actor: CurrentActor, service: EventServiceDep
) -> dict[str, Any]:
    replay = await service.replay(tenant, actor, event_id)
    return success(ReplayOut.model_validate(replay).model_dump(mode="json"))
