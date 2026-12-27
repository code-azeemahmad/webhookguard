"""Persistence for users and sessions (async, API side; ADR-010)."""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import ColumnElement, and_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.models import User, UserSession

MAX_LISTED = 100


@dataclass(frozen=True)
class OpenSession:
    id: uuid.UUID
    token_hash: bytes
    created_at: datetime
    last_seen_at: datetime


class UserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_email(self, email: str) -> User | None:
        result = await self._session.execute(select(User).where(User.email == email))
        return result.scalar_one_or_none()

    async def lock(self, user_id: uuid.UUID, timeout_ms: int) -> str:
        """Until the end of the transaction; captures do not wait for it. Returns the password hash,
        which cannot change from now on."""
        # An int from a constant, so not a bind parameter (SET does not accept them).
        await self._session.execute(text(f"SET LOCAL lock_timeout = {timeout_ms:d}"))
        result = await self._session.execute(
            select(User.password_hash).where(User.id == user_id).with_for_update(key_share=True)
        )
        return result.scalar_one()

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

    async def list_open(
        self, user_id: uuid.UUID, now: datetime, seen_after: datetime
    ) -> list[OpenSession]:
        """The most recently used first."""
        rows = await self._session.execute(
            select(
                UserSession.id,
                UserSession.token_hash,
                UserSession.created_at,
                UserSession.last_seen_at,
            )
            .where(_is_open(user_id, now, seen_after))
            .order_by(UserSession.last_seen_at.desc(), UserSession.id)
            .limit(MAX_LISTED)
        )
        return [OpenSession(*row) for row in rows]

    async def is_open(
        self, user_id: uuid.UUID, token_hash: bytes, now: datetime, seen_after: datetime
    ) -> bool:
        found = await self._session.scalar(
            select(UserSession.id).where(
                _is_open(user_id, now, seen_after), UserSession.token_hash == token_hash
            )
        )
        return found is not None

    async def revoke_all(
        self, user_id: uuid.UUID, now: datetime, except_token_hash: bytes | None = None
    ) -> list[tuple[uuid.UUID, datetime]]:
        """The IDs and times of last use. Includes sessions that have been idle for too long: a
        request at the same moment could still find one open and prolong it."""
        others = [] if except_token_hash is None else [UserSession.token_hash != except_token_hash]
        result = await self._session.execute(
            update(UserSession)
            .where(
                UserSession.user_id == user_id,
                UserSession.revoked_at.is_(None),
                UserSession.expires_at > now,
                *others,
            )
            .values(revoked_at=now)
            .returning(UserSession.id, UserSession.last_seen_at)
        )
        return [(row[0], row[1]) for row in result]

    async def touch(self, user_session: UserSession, now: datetime) -> None:
        # Targeted UPDATE: changes only this row's last_seen_at.
        await self._session.execute(
            update(UserSession).where(UserSession.id == user_session.id).values(last_seen_at=now)
        )


def _is_open(user_id: uuid.UUID, now: datetime, seen_after: datetime) -> ColumnElement[bool]:
    """The same conditions as in AuthService.authenticate."""
    return and_(
        UserSession.user_id == user_id,
        UserSession.revoked_at.is_(None),
        UserSession.expires_at > now,
        UserSession.last_seen_at > seen_after,
    )
