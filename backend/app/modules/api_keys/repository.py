"""API key persistence.

``ApiKeyRepository`` is tenant-scoped (ADR-017) and serves key management.
``ApiKeyCredentialLookup`` is the single unscoped path: resolving a presented key by its
hash during authentication, before any tenant is known.
"""

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.tenancy import TenantScopedRepository
from app.modules.api_keys.models import ApiKey
from app.modules.auth.models import User


class ApiKeyRepository(TenantScopedRepository[ApiKey]):
    model = ApiKey

    async def count_unrevoked(self) -> int:
        return await self._count(ApiKey.revoked_at.is_(None))

    async def list_unrevoked(self) -> Sequence[ApiKey]:
        return await self._all(
            ApiKey.revoked_at.is_(None), order_by=(ApiKey.created_at.desc(), ApiKey.id)
        )

    async def revoke(self, key_id: uuid.UUID, now: datetime) -> ApiKey | None:
        """Revoke an unrevoked key of this tenant; None if there is none."""
        key = await self._get_for_update(key_id, ApiKey.revoked_at.is_(None))
        if key is not None:
            key.revoked_at = now
        return key


class ApiKeyCredentialLookup:
    """Unscoped by design: authentication finds the tenant from the key (ADR-017)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_with_user(self, key_hash: bytes) -> tuple[ApiKey, User] | None:
        result = await self._session.execute(
            select(ApiKey, User)
            .join(User, User.id == ApiKey.user_id)
            .where(ApiKey.key_hash == key_hash)
        )
        row = result.one_or_none()
        return None if row is None else (row[0], row[1])

    async def touch(self, key_id: uuid.UUID, now: datetime) -> None:
        await self._session.execute(
            update(ApiKey).where(ApiKey.id == key_id).values(last_used_at=now)
        )
