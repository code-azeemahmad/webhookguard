"""Tenant-scoped access to outbox records (ADR-017). The dispatcher's claim is T025."""

from app.db.tenancy import TenantScopedRepository
from app.modules.outbox.models import OutboxRecord


class OutboxRepository(TenantScopedRepository[OutboxRecord]):
    model = OutboxRecord
