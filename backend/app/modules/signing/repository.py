"""Tenant-scoped signing secrets (ADR-017). Lock the endpoint before changing them."""

import uuid
from collections.abc import Sequence

from sqlalchemy import delete

from app.db.tenancy import TenantScopedRepository
from app.modules.signing.models import EndpointSigningSecret


class SigningSecretRepository(TenantScopedRepository[EndpointSigningSecret]):
    model = EndpointSigningSecret

    async def list_all(self) -> Sequence[EndpointSigningSecret]:
        return await self._all()

    async def list_for(self, endpoint_id: uuid.UUID) -> Sequence[EndpointSigningSecret]:
        return await self._all(EndpointSigningSecret.endpoint_id == endpoint_id)

    async def delete_for(self, endpoint_id: uuid.UUID, keep: uuid.UUID | None = None) -> bool:
        """Delete the endpoint's secrets, except ``keep``. Whether there were any."""
        statement = delete(self.model).where(
            self._owned(), EndpointSigningSecret.endpoint_id == endpoint_id
        )
        if keep is not None:
            statement = statement.where(EndpointSigningSecret.id != keep)
        result = await self._session.execute(statement.returning(EndpointSigningSecret.id))
        return bool(result.all())
