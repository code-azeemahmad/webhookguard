"""Recording audit entries inside the caller's transaction (ADR-019).

Services call ``record`` before committing their change, so the change and its record
commit (or roll back) together.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.tenancy import TenantContext
from app.modules.audit.models import ActorType, AuditAction, AuditLog
from app.modules.audit.repository import AuditRepository


@dataclass(frozen=True)
class Actor:
    """Who acted for the tenant: its dashboard session, or one of its API keys."""

    type: ActorType
    api_key_id: uuid.UUID | None = None
    api_key_prefix: str | None = None

    @classmethod
    def session(cls) -> "Actor":
        return cls(ActorType.SESSION)

    @classmethod
    def api_key(cls, key_id: uuid.UUID, prefix: str) -> "Actor":
        return cls(ActorType.API_KEY, key_id, prefix)


class AuditTrail:
    def __init__(self, session: AsyncSession, tenant: TenantContext) -> None:
        self._records = AuditRepository(session, tenant)

    def record(
        self,
        actor: Actor,
        action: AuditAction,
        resource_id: uuid.UUID,
        at: datetime,
        details: dict[str, Any] | None = None,
    ) -> None:
        self._records.add(
            AuditLog(
                action=action.value,
                resource_type=action.resource_type,
                resource_id=resource_id,
                actor_type=actor.type.value,
                actor_api_key_id=actor.api_key_id,
                actor_api_key_prefix=actor.api_key_prefix,
                details=details or {},
                created_at=at,
            )
        )
