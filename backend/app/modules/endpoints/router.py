"""Endpoint routes (docs/api.md, ADR-018). Accept a session or an API key (ADR-016).

Responses are never cached: they carry destination URLs, and creation/rotation responses
carry the capture token.
"""

import uuid
from http import HTTPStatus
from typing import Any

from fastapi import APIRouter, Depends

from app.api.principal import CurrentActor, CurrentTenant
from app.api.rate_limits import limited
from app.common.envelope import success
from app.common.rate_limits import CHANGES
from app.modules.auth.dependencies import no_store
from app.modules.endpoints.dependencies import EndpointServiceDep
from app.modules.endpoints.models import WebhookEndpoint
from app.modules.endpoints.schemas import (
    CreateEndpointRequest,
    EndpointOut,
    IssuedEndpointOut,
    UpdateEndpointRequest,
)
from app.modules.endpoints.service import EndpointUpdate, IssuedEndpoint

router = APIRouter(prefix="/endpoints", tags=["endpoints"], dependencies=[Depends(no_store)])
CHANGE_LIMIT = [Depends(limited(CHANGES))]


def _out(endpoint: WebhookEndpoint) -> dict[str, Any]:
    return EndpointOut.model_validate(endpoint).model_dump(mode="json")


def _issued_out(issued: IssuedEndpoint) -> dict[str, Any]:
    endpoint = EndpointOut.model_validate(issued.endpoint)
    out = IssuedEndpointOut(
        **endpoint.model_dump(exclude={"status"}),  # computed again by the subclass
        capture_token=issued.capture_token,
        capture_url=issued.capture_url,
    )
    return out.model_dump(mode="json")


# Principal parameters come first: credentials are checked before the service is built.
@router.post("", status_code=HTTPStatus.CREATED, dependencies=CHANGE_LIMIT)
async def create_endpoint(
    body: CreateEndpointRequest,
    tenant: CurrentTenant,
    actor: CurrentActor,
    service: EndpointServiceDep,
) -> dict[str, Any]:
    issued = await service.create(
        tenant,
        actor,
        body.name,
        body.destination_url,
        body.max_attempts,
        body.timeout_seconds,
        dedupe=body.dedupe,
    )
    return success(_issued_out(issued))


@router.get("")
async def list_endpoints(tenant: CurrentTenant, service: EndpointServiceDep) -> dict[str, Any]:
    return success([_out(e) for e in await service.list_endpoints(tenant)])


@router.get("/{endpoint_id}")
async def get_endpoint(
    endpoint_id: uuid.UUID, tenant: CurrentTenant, service: EndpointServiceDep
) -> dict[str, Any]:
    return success(_out(await service.get(tenant, endpoint_id)))


@router.patch("/{endpoint_id}", dependencies=CHANGE_LIMIT)
async def update_endpoint(
    endpoint_id: uuid.UUID,
    body: UpdateEndpointRequest,
    tenant: CurrentTenant,
    actor: CurrentActor,
    service: EndpointServiceDep,
) -> dict[str, Any]:
    fields = body.model_dump(exclude_unset=True, exclude={"dedupe_strategy", "dedupe_header"})
    update = EndpointUpdate(**fields, dedupe=body.dedupe)
    return success(_out(await service.update(tenant, actor, endpoint_id, update)))


@router.delete("/{endpoint_id}", dependencies=CHANGE_LIMIT)
async def delete_endpoint(
    endpoint_id: uuid.UUID,
    tenant: CurrentTenant,
    actor: CurrentActor,
    service: EndpointServiceDep,
) -> dict[str, Any]:
    await service.delete(tenant, actor, endpoint_id)
    return success(None)


@router.post("/{endpoint_id}/pause", dependencies=CHANGE_LIMIT)
async def pause_endpoint(
    endpoint_id: uuid.UUID,
    tenant: CurrentTenant,
    actor: CurrentActor,
    service: EndpointServiceDep,
) -> dict[str, Any]:
    return success(_out(await service.pause(tenant, actor, endpoint_id)))


@router.post("/{endpoint_id}/resume", dependencies=CHANGE_LIMIT)
async def resume_endpoint(
    endpoint_id: uuid.UUID,
    tenant: CurrentTenant,
    actor: CurrentActor,
    service: EndpointServiceDep,
) -> dict[str, Any]:
    return success(_out(await service.resume(tenant, actor, endpoint_id)))


@router.post("/{endpoint_id}/rotate-token", dependencies=CHANGE_LIMIT)
async def rotate_capture_token(
    endpoint_id: uuid.UUID,
    tenant: CurrentTenant,
    actor: CurrentActor,
    service: EndpointServiceDep,
) -> dict[str, Any]:
    return success(_issued_out(await service.rotate_token(tenant, actor, endpoint_id)))
