"""What endpoint responses say about an endpoint's secrets (ADR-034, ADR-036)."""

import uuid
from collections.abc import Callable
from dataclasses import dataclass

from app.db.tenancy import TenantContext
from app.modules.signing.service import NOT_SIGNING, SigningInfo, SigningService
from app.modules.verification.service import NOT_VERIFYING, VerificationInfo, VerificationService


@dataclass(frozen=True)
class SecretsInfo:
    signing: SigningInfo = NOT_SIGNING
    verification: VerificationInfo = NOT_VERIFYING


NO_SECRETS = SecretsInfo()


class SecretsInfoReader:
    def __init__(self, signing: SigningService, verification: VerificationService) -> None:
        self._signing = signing
        self._verification = verification

    async def one(self, tenant: TenantContext, endpoint_id: uuid.UUID) -> SecretsInfo:
        return SecretsInfo(
            await self._signing.info(tenant, endpoint_id),
            await self._verification.info(tenant, endpoint_id),
        )

    async def by_endpoint(self, tenant: TenantContext) -> Callable[[uuid.UUID], SecretsInfo]:
        """A lookup for all of the tenant's endpoints, with one query per kind of secret."""
        signing = await self._signing.info_by_endpoint(tenant)
        verification = await self._verification.info_by_endpoint(tenant)
        return lambda endpoint_id: SecretsInfo(
            signing.get(endpoint_id, NOT_SIGNING), verification.get(endpoint_id, NOT_VERIFYING)
        )
