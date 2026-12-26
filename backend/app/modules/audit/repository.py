"""Tenant-scoped audit persistence (ADR-017, ADR-019)."""

from collections.abc import Sequence

from app.db.tenancy import TenantScopedRepository
from app.modules.audit.models import AuditLog

RECENT_LIMIT = 100


class AuditRepository(TenantScopedRepository[AuditLog]):
    model = AuditLog

    async def list_recent(self, limit: int = RECENT_LIMIT) -> Sequence[AuditLog]:
        """Newest first. Used by tests now and by the dashboard audit view later."""
        result = await self._session.execute(
            self._select().order_by(AuditLog.created_at.desc(), AuditLog.id).limit(limit)
        )
        return result.scalars().all()
