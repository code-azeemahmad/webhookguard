"""API key persistence. Every user-facing query is scoped to the owning user."""

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.api_keys.models import ApiKey
from app.modules.auth.models import User


class ApiKeyRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lock_owner(self, user_id: uuid.UUID) -> None:
        """Serialize key creation per user so the count-then-insert limit cannot be raced."""
        await self._session.execute(select(User.id).where(User.id == user_id).with_for_update())

    async def count_unrevoked(self, user_id: uuid.UUID) -> int:
        result = await self._session.execute(
            select(func.count())
            .select_from(ApiKey)
            .where(ApiKey.user_id == user_id, ApiKey.revoked_at.is_(None))
        )
        return result.scalar_one()

    async def list_unrevoked(self, user_id: uuid.UUID) -> Sequence[ApiKey]:
        result = await self._session.execute(
            select(ApiKey)
            .where(ApiKey.user_id == user_id, ApiKey.revoked_at.is_(None))
            .order_by(ApiKey.created_at.desc(), ApiKey.id)
        )
        return result.scalars().all()

    def add(self, api_key: ApiKey) -> None:
        self._session.add(api_key)

    async def revoke(self, user_id: uuid.UUID, key_id: uuid.UUID, now: datetime) -> bool:
        result = await self._session.execute(
            update(ApiKey)
            .where(ApiKey.id == key_id, ApiKey.user_id == user_id, ApiKey.revoked_at.is_(None))
            .values(revoked_at=now)
            .returning(ApiKey.id)
        )
        return result.first() is not None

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
