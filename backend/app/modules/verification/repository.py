"""Tenant-scoped verification secrets (ADR-017). Lock the endpoint before changing them."""

import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta

from sqlalchemy import delete, or_

from app.db.tenancy import TenantScopedRepository
from app.modules.security.signatures import SignatureOutcome
from app.modules.verification.models import EndpointVerificationSecret


class VerificationSecretRepository(TenantScopedRepository[EndpointVerificationSecret]):
    model = EndpointVerificationSecret

    async def list_all(self) -> Sequence[EndpointVerificationSecret]:
        return await self._all()

    async def list_for(self, endpoint_id: uuid.UUID) -> Sequence[EndpointVerificationSecret]:
        return await self._all(EndpointVerificationSecret.endpoint_id == endpoint_id)

    async def delete_for(self, endpoint_id: uuid.UUID, keep: uuid.UUID | None = None) -> bool:
        """Delete the endpoint's secrets, except ``keep``. Whether there were any."""
        statement = delete(self.model).where(
            self._owned(), EndpointVerificationSecret.endpoint_id == endpoint_id
        )
        if keep is not None:
            statement = statement.where(EndpointVerificationSecret.id != keep)
        result = await self._session.execute(statement.returning(EndpointVerificationSecret.id))
        return bool(result.all())

    async def note_rejection(
        self, secret_id: uuid.UUID, reason: SignatureOutcome, at: datetime, interval: timedelta
    ) -> None:
        """Unless one was noted less than ``interval`` before."""
        last = EndpointVerificationSecret.last_rejected_at
        await self._update_one(
            secret_id,
            or_(last.is_(None), last <= at - interval),
            values={"last_rejected_at": at, "last_rejection_reason": reason.value},
        )
