"""Tenant-scoped endpoint persistence (ADR-017). Deleted endpoints are invisible here."""

import uuid
from collections.abc import Sequence

from sqlalchemy import func, select

from app.db.tenancy import TenantScopedRepository
from app.modules.endpoints.capture import queue_keys
from app.modules.endpoints.models import WebhookEndpoint

_LIVE = WebhookEndpoint.deleted_at.is_(None)


class EndpointRepository(TenantScopedRepository[WebhookEndpoint]):
    model = WebhookEndpoint

    async def count_live(self) -> int:
        """Endpoints that are not deleted (they count toward the per-user limit)."""
        return await self._count(_LIVE)

    async def list_live(self) -> Sequence[WebhookEndpoint]:
        return await self._all(
            _LIVE, order_by=(WebhookEndpoint.created_at.desc(), WebhookEndpoint.id)
        )

    async def get_live(self, endpoint_id: uuid.UUID) -> WebhookEndpoint | None:
        result = await self._session.execute(
            self._select().where(WebhookEndpoint.id == endpoint_id, _LIVE)
        )
        return result.scalar_one_or_none()

    async def get_live_for_update(self, endpoint_id: uuid.UUID) -> WebhookEndpoint | None:
        """Waits for the captures that have begun; later ones wait for this (``queue_keys``)."""
        result = await self._session.execute(
            select(WebhookEndpoint.capture_token_hash).where(
                self._owned(), WebhookEndpoint.id == endpoint_id, _LIVE
            )
        )
        token_hash = result.scalar_one_or_none()
        if token_hash is None:
            return None
        await self._session.execute(select(func.pg_advisory_xact_lock(*queue_keys(token_hash))))
        return await self._get_for_update(endpoint_id, _LIVE)
