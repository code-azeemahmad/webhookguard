"""Endpoint routes (docs/api.md, ADR-018). Accept a session or an API key (ADR-016),
except where a route or the service asks for a session.

Responses are never cached: they carry destination URLs, and creation/rotation responses
carry the capture token or the signing secret.
"""

import uuid
from http import HTTPStatus
from typing import Any

from fastapi import APIRouter, Depends

from app.api.principal import CurrentActor, CurrentTenant, SessionTenant
from app.api.rate_limits import limited
from app.common.envelope import success
from app.common.rate_limits import CHANGES
from app.modules.auth.dependencies import no_store
from app.modules.endpoints.dependencies import EndpointServiceDep, SigningServiceDep
from app.modules.endpoints.models import WebhookEndpoint
from app.modules.endpoints.schemas import (
    CreateEndpointRequest,
    CreateSigningSecretRequest,
    EndpointOut,
    IssuedEndpointOut,
    IssuedSigningSecretOut,
    SigningOut,
    UpdateEndpointRequest,
)
from app.modules.endpoints.service import EndpointUpdate, IssuedEndpoint
from app.modules.signing.service import NOT_SIGNING, SigningInfo

router = APIRouter(prefix="/endpoints", tags=["endpoints"], dependencies=[Depends(no_store)])
CHANGE_LIMIT = [Depends(limited(CHANGES))]


def _with_signing(out: dict[str, Any], signing: SigningInfo) -> dict[str, Any]:
    return {**out, "signing": SigningOut.model_validate(signing).model_dump(mode="json")}


def _out(endpoint: WebhookEndpoint, signing: SigningInfo) -> dict[str, Any]:
    out = EndpointOut.model_validate(endpoint).model_dump(mode="json")
    return _with_signing(out, signing)


def _issued_out(issued: IssuedEndpoint, signing: SigningInfo) -> dict[str, Any]:
    endpoint = EndpointOut.model_validate(issued.endpoint)
    out = IssuedEndpointOut(
        **endpoint.model_dump(exclude={"status"}),  # computed again by the subclass
        capture_token=issued.capture_token,
        capture_url=issued.capture_url,
    )
    return _with_signing(out.model_dump(mode="json"), signing)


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
    return success(_issued_out(issued, NOT_SIGNING))


@router.get("")
async def list_endpoints(
    tenant: CurrentTenant, service: EndpointServiceDep, signing: SigningServiceDep
) -> dict[str, Any]:
    endpoints = await service.list_endpoints(tenant)
    info = await signing.info_by_endpoint(tenant)
    return success([_out(e, info.get(e.id, NOT_SIGNING)) for e in endpoints])


@router.get("/{endpoint_id}")
async def get_endpoint(
    endpoint_id: uuid.UUID,
    tenant: CurrentTenant,
    service: EndpointServiceDep,
    signing: SigningServiceDep,
) -> dict[str, Any]:
    endpoint = await service.get(tenant, endpoint_id)
    return success(_out(endpoint, await signing.info(tenant, endpoint_id)))


@router.patch("/{endpoint_id}", dependencies=CHANGE_LIMIT)
async def update_endpoint(
    endpoint_id: uuid.UUID,
    body: UpdateEndpointRequest,
    tenant: CurrentTenant,
    actor: CurrentActor,
    service: EndpointServiceDep,
    signing: SigningServiceDep,
) -> dict[str, Any]:
    fields = body.model_dump(exclude_unset=True, exclude={"dedupe_strategy", "dedupe_header"})
    update = EndpointUpdate(**fields, dedupe=body.dedupe)
    endpoint = await service.update(tenant, actor, endpoint_id, update)
    return success(_out(endpoint, await signing.info(tenant, endpoint_id)))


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
    signing: SigningServiceDep,
) -> dict[str, Any]:
    endpoint = await service.pause(tenant, actor, endpoint_id)
    return success(_out(endpoint, await signing.info(tenant, endpoint_id)))


@router.post("/{endpoint_id}/resume", dependencies=CHANGE_LIMIT)
async def resume_endpoint(
    endpoint_id: uuid.UUID,
    tenant: CurrentTenant,
    actor: CurrentActor,
    service: EndpointServiceDep,
    signing: SigningServiceDep,
) -> dict[str, Any]:
    endpoint = await service.resume(tenant, actor, endpoint_id)
    return success(_out(endpoint, await signing.info(tenant, endpoint_id)))


# A session only (ADR-035): with a new capture URL, a leaked key could have its own events
# signed and delivered.
@router.post("/{endpoint_id}/rotate-token", dependencies=CHANGE_LIMIT)
async def rotate_capture_token(
    endpoint_id: uuid.UUID,
    tenant: SessionTenant,
    actor: CurrentActor,
    service: EndpointServiceDep,
    signing: SigningServiceDep,
) -> dict[str, Any]:
    issued = await service.rotate_token(tenant, actor, endpoint_id)
    return success(_issued_out(issued, await signing.info(tenant, endpoint_id)))


# A session only (ADR-034): with a new secret, a leaked key could forge requests to the receiver.
@router.post(
    "/{endpoint_id}/signing-secret", status_code=HTTPStatus.CREATED, dependencies=CHANGE_LIMIT
)
async def create_signing_secret(
    endpoint_id: uuid.UUID,
    tenant: SessionTenant,
    actor: CurrentActor,
    signing: SigningServiceDep,
    body: CreateSigningSecretRequest | None = None,
) -> dict[str, Any]:
    expire_old_now = body is not None and body.expire_old_now
    issued = await signing.issue(tenant, actor, endpoint_id, expire_old_now)
    out = IssuedSigningSecretOut(
        signing_secret=issued.secret, signing=SigningOut.model_validate(issued.info)
    )
    return success(out.model_dump(mode="json"))


@router.delete("/{endpoint_id}/signing-secret", dependencies=CHANGE_LIMIT)
async def delete_signing_secret(
    endpoint_id: uuid.UUID,
    tenant: SessionTenant,
    actor: CurrentActor,
    signing: SigningServiceDep,
) -> dict[str, Any]:
    await signing.remove(tenant, actor, endpoint_id)
    return success(None)
