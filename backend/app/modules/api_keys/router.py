"""API key management endpoints (docs/api.md). Session-only (ADR-016)."""

import uuid
from http import HTTPStatus
from typing import Any

from fastapi import APIRouter, Depends

from app.api.principal import CurrentActor, SessionTenant
from app.common.envelope import success
from app.modules.api_keys.dependencies import ApiKeyServiceDep
from app.modules.api_keys.schemas import ApiKeyOut, CreateApiKeyRequest, CreatedApiKeyOut
from app.modules.auth.dependencies import no_store

router = APIRouter(prefix="/api-keys", tags=["api-keys"], dependencies=[Depends(no_store)])


@router.post("", status_code=HTTPStatus.CREATED)
async def create_api_key(
    body: CreateApiKeyRequest,
    tenant: SessionTenant,
    actor: CurrentActor,
    service: ApiKeyServiceDep,
) -> dict[str, Any]:
    created = await service.create(tenant, actor, body.name, body.expires_in_days)
    out = CreatedApiKeyOut.model_validate(
        {**ApiKeyOut.model_validate(created.api_key).model_dump(), "key": created.plaintext}
    )
    return success(out.model_dump(mode="json"))


@router.get("")
async def list_api_keys(tenant: SessionTenant, service: ApiKeyServiceDep) -> dict[str, Any]:
    keys = await service.list_keys(tenant)
    return success([ApiKeyOut.model_validate(k).model_dump(mode="json") for k in keys])


@router.delete("/{key_id}")
async def revoke_api_key(
    key_id: uuid.UUID, tenant: SessionTenant, actor: CurrentActor, service: ApiKeyServiceDep
) -> dict[str, Any]:
    await service.revoke(tenant, actor, key_id)
    return success(None)
