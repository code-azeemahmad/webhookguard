"""Model registry: import every ORM model module here so Alembic autogenerate sees it."""

from app.db.base import Base
from app.modules.api_keys.models import ApiKey
from app.modules.audit.models import AuditLog
from app.modules.auth.models import User, UserSession
from app.modules.delivery.models import DeliveryAttempt
from app.modules.endpoints.models import WebhookEndpoint
from app.modules.events.models import WebhookEvent
from app.modules.outbox.models import OutboxRecord
from app.modules.signing.models import EndpointSigningSecret
from app.modules.usage.models import DailyUsage
from app.modules.verification.models import EndpointVerificationSecret

__all__ = [
    "ApiKey",
    "AuditLog",
    "Base",
    "DailyUsage",
    "DeliveryAttempt",
    "EndpointSigningSecret",
    "EndpointVerificationSecret",
    "OutboxRecord",
    "User",
    "UserSession",
    "WebhookEndpoint",
    "WebhookEvent",
]
