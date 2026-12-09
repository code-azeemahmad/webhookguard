"""Tenant-scoped access to captured events (ADR-017)."""

from app.db.tenancy import TenantScopedRepository
from app.modules.events.models import WebhookEvent


class EventRepository(TenantScopedRepository[WebhookEvent]):
    model = WebhookEvent
