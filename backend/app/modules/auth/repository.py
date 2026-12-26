"""Persistence for users and sessions (async, API side; ADR-010)."""

import uuid
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.models import User, UserSession


class UserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_email(self, email: str) -> User | None:
        result = await self._session.execute(select(User).where(User.email == email))
        return result.scalar_one_or_none()

    def add(self, user: User) -> None:
        self._session.add(user)


class SessionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_with_user(self, token_hash: bytes) -> tuple[UserSession, User] | None:
        result = await self._session.execute(
            select(UserSession, User)
            .join(User, User.id == UserSession.user_id)
            .where(UserSession.token_hash == token_hash)
        )
        row = result.one_or_none()
        return None if row is None else (row[0], row[1])

    def add(self, user_session: UserSession) -> None:
        self._session.add(user_session)

    async def revoke(self, token_hash: bytes, now: datetime) -> tuple[uuid.UUID, uuid.UUID] | None:
        """The IDs of the session and its user, or None if there was nothing to revoke."""
        result = await self._session.execute(
            update(UserSession)
            .where(UserSession.token_hash == token_hash, UserSession.revoked_at.is_(None))
            .values(revoked_at=now)
            .returning(UserSession.id, UserSession.user_id)
        )
        row = result.one_or_none()
        return None if row is None else (row[0], row[1])

    async def touch(self, user_session: UserSession, now: datetime) -> None:
        # Targeted UPDATE: changes only this row's last_seen_at.
        await self._session.execute(
            update(UserSession).where(UserSession.id == user_session.id).values(last_seen_at=now)
        )
