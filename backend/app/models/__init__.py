"""Model registry: import every ORM model module here so Alembic autogenerate sees it."""

from app.db.base import Base
from app.modules.api_keys.models import ApiKey
from app.modules.audit.models import AuditLog
from app.modules.auth.models import User, UserSession
from app.modules.delivery.models import DeliveryAttempt
from app.modules.endpoints.models import WebhookEndpoint
from app.modules.events.models import WebhookEvent
from app.modules.outbox.models import OutboxRecord

__all__ = [
    "ApiKey",
    "AuditLog",
    "Base",
    "DeliveryAttempt",
    "OutboxRecord",
    "User",
    "UserSession",
    "WebhookEndpoint",
    "WebhookEvent",
]
