"""Audit log table (docs/database.md, ADR-019). Append-only for the application role."""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, Index, String, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.tenancy import TenantOwned
from app.modules.api_keys.models import KEY_PREFIX_MAX_LENGTH


class ActorType(StrEnum):
    SESSION = "session"
    API_KEY = "api_key"


class AuditAction(StrEnum):
    """``<resource_type>.<verb>``; the resource type is the part before the dot."""

    ENDPOINT_CREATED = "endpoint.created"
    ENDPOINT_UPDATED = "endpoint.updated"
    ENDPOINT_DELETED = "endpoint.deleted"
    ENDPOINT_PAUSED = "endpoint.paused"
    ENDPOINT_RESUMED = "endpoint.resumed"
    ENDPOINT_TOKEN_ROTATED = "endpoint.token_rotated"  # noqa: S105 - action name
    ENDPOINT_SIGNING_SECRET_CREATED = "endpoint.signing_secret_created"  # noqa: S105
    ENDPOINT_SIGNING_SECRET_ROTATED = "endpoint.signing_secret_rotated"  # noqa: S105
    ENDPOINT_SIGNING_SECRET_REMOVED = "endpoint.signing_secret_removed"  # noqa: S105
    ENDPOINT_VERIFICATION_ENABLED = "endpoint.verification_enabled"
    ENDPOINT_VERIFICATION_SECRET_REPLACED = "endpoint.verification_secret_replaced"  # noqa: S105
    ENDPOINT_VERIFICATION_DISABLED = "endpoint.verification_disabled"
    API_KEY_CREATED = "api_key.created"
    API_KEY_REVOKED = "api_key.revoked"
    EVENT_REPLAYED = "event.replayed"
    SESSION_CREATED = "session.created"  # login
    SESSION_REVOKED = (
        "session.revoked"  # logout, replaced by a new login, or ended from another session
    )
    USER_PASSWORD_CHANGED = "user.password_changed"  # noqa: S105 - action name

    @property
    def resource_type(self) -> str:
        return self.value.split(".", 1)[0]


def _sql_values(values: type[StrEnum]) -> str:
    return ", ".join(f"'{member.value}'" for member in values)


class AuditLog(TenantOwned, Base):
    __tablename__ = "audit_logs"
    __table_args__ = (
        # Alembic does not compare CHECK text: a test pins the database to ActorType.
        CheckConstraint(f"actor_type IN ({_sql_values(ActorType)})", name="actor_type_known"),
        CheckConstraint(
            "(actor_type = 'api_key') = (actor_api_key_id IS NOT NULL)",
            name="api_key_actor_has_key",
        ),
        Index("ix_audit_logs_user_id_created_at", "user_id", "created_at"),
        Index("ix_audit_logs_created_at", "created_at"),  # to delete old records (ADR-051)
    )

    # id and user_id (tenant owner) come from TenantOwned.
    action: Mapped[str] = mapped_column(String(64))
    resource_type: Mapped[str] = mapped_column(String(32))
    # No FK: the record outlives (soft- or hard-) deleted resources.
    resource_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    actor_type: Mapped[str] = mapped_column(String(16))
    actor_api_key_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, default=None)
    actor_api_key_prefix: Mapped[str | None] = mapped_column(
        String(KEY_PREFIX_MAX_LENGTH), default=None
    )
    # Never secrets or destination URL values (ADR-019).
    details: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
