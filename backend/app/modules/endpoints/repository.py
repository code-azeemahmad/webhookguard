"""Tenant-scoped endpoint persistence (ADR-017)."""

from app.db.tenancy import TenantScopedRepository
from app.modules.endpoints.models import WebhookEndpoint


class EndpointRepository(TenantScopedRepository[WebhookEndpoint]):
    model = WebhookEndpoint

    async def count_live(self) -> int:
        """Endpoints that are not deleted (they count toward the per-user limit)."""
        return await self._count(WebhookEndpoint.deleted_at.is_(None))
