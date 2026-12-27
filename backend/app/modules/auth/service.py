"""Auth use cases: registration, login, session authentication, logout (ADR-015).

Services own transactions: each public method commits before returning (ADR-012).
"""

import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from http import HTTPStatus

from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.clock import Clock, utc_now
from app.common.config import Settings
from app.common.errors import AppError
from app.db.tenancy import TenantContext
from app.modules.audit.models import AuditAction
from app.modules.audit.trail import Actor, AuditTrail
from app.modules.auth import passwords, tokens
from app.modules.auth.models import User, UserSession
from app.modules.auth.repository import OpenSession, SessionRepository, UserRepository

logger = logging.getLogger(__name__)

UNIQUE_VIOLATION = "23505"
CHECK_VIOLATION = "23514"
LOCK_NOT_AVAILABLE = "55P03"
DEADLOCK_DETECTED = "40P01"
# A waiting request holds a database connection, which captures need too.
ACCOUNT_LOCK_TIMEOUT_MS = 2000
# Write last_seen_at at most this often (avoids a DB write on every request). Capped at a
# quarter of the idle timeout so activity always refreshes the session before it idles out.
LAST_SEEN_WRITE_INTERVAL = timedelta(seconds=60)
IDLE_TIMEOUT_WRITE_FRACTION = 4


@dataclass(frozen=True)
class SessionPolicy:
    idle_timeout: timedelta
    absolute_lifetime: timedelta

    @property
    def last_seen_write_interval(self) -> timedelta:
        return min(LAST_SEEN_WRITE_INTERVAL, self.idle_timeout / IDLE_TIMEOUT_WRITE_FRACTION)

    @classmethod
    def from_settings(cls, settings: Settings) -> "SessionPolicy":
        return cls(
            idle_timeout=timedelta(seconds=settings.session_idle_timeout_seconds),
            absolute_lifetime=timedelta(seconds=settings.session_absolute_timeout_seconds),
        )


@dataclass(frozen=True)
class IssuedSession:
    user: User
    token: str  # plaintext; only ever placed in the Set-Cookie header


def invalid_credentials() -> AppError:
    return AppError("INVALID_CREDENTIALS", "Invalid email or password.", HTTPStatus.UNAUTHORIZED)


def _change_refused(user_id: uuid.UUID) -> AppError:
    logger.warning("password_change_refused", extra={"user_id": str(user_id)})
    # Not 401: the session is valid, only the change is refused.
    return AppError("WRONG_PASSWORD", "The current password is wrong.", HTTPStatus.FORBIDDEN)


def _login_failed(reason: str, user_id: uuid.UUID | None = None) -> AppError:
    """Logged, not stored (ADR-040): anyone can cause these, and a database write only for
    accounts that exist would show in the response time. Never log the email: people type
    passwords into that field."""
    known = None if user_id is None else str(user_id)
    logger.warning("login_failed", extra={"reason": reason, "user_id": known})
    return invalid_credentials()


def email_taken() -> AppError:
    return AppError(
        "EMAIL_ALREADY_REGISTERED",
        "An account with this email already exists.",
        HTTPStatus.CONFLICT,
    )


def invalid_email() -> AppError:
    return AppError(
        "INVALID_EMAIL", "This email address is not supported.", HTTPStatus.UNPROCESSABLE_ENTITY
    )


def account_busy() -> AppError:
    return AppError(
        "SERVICE_BUSY",
        "Server is busy; retry shortly.",
        HTTPStatus.SERVICE_UNAVAILABLE,
        {"Retry-After": "1"},
    )


def _sqlstate(exc: DBAPIError) -> str | None:
    orig = exc.orig
    state = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    return state if isinstance(state, str) else None


class AuthService:
    def __init__(
        self, session: AsyncSession, policy: SessionPolicy, clock: Clock = utc_now
    ) -> None:
        self._session = session
        self._users = UserRepository(session)
        self._sessions = SessionRepository(session)
        self._policy = policy
        self._clock = clock

    async def register(self, email: str, password: str) -> User:
        # Duplicate check before hashing: registration reveals existence anyway (409, ADR-015).
        if await self._users.get_by_email(email) is not None:
            raise email_taken()
        user = User(email=email, password_hash=await passwords.hash_password(password))
        self._users.add(user)
        try:
            await self._session.flush()
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            state = _sqlstate(exc)
            if state == UNIQUE_VIOLATION:  # concurrent registration of the same email
                raise email_taken() from None
            if state == CHECK_VIOLATION:  # e.g. email not lowercase under the DB's lower()
                raise invalid_email() from None
            raise
        return user

    async def login(
        self,
        email: str,
        password: str,
        presented_token: str | None,
        *,
        end_others: bool = False,
    ) -> IssuedSession:
        """With ``end_others``, the new session is the only one left. Whoever holds a stolen session
        can end the owner's again and again, but cannot stop this (ADR-054)."""
        user = await self._users.get_by_email(email)
        if user is None:
            await passwords.burn_dummy_verification(password)
            raise _login_failed("unknown_email")
        # Verify before checking is_active so inactive accounts take the same time to reject.
        if not await passwords.verify_password(user.password_hash, password):
            raise _login_failed("wrong_password", user.id)
        if not user.is_active:
            raise _login_failed("inactive", user.id)
        # Adds one hash to this (already authenticated) login; accepted timing difference.
        rehashed = (
            await passwords.hash_password(password)
            if passwords.needs_rehash(user.password_hash)
            else None
        )

        # Before any session is locked, as everywhere.
        if not await self._lock_with_password(user, password):
            raise _login_failed("wrong_password", user.id)
        if rehashed is not None:
            user.password_hash = rehashed
        now = self._clock()
        # The presented session can be another account's, whose login may be ending ours.
        if presented_token:
            async with self._busy_on_lock_conflict():
                await self._revoke(presented_token, now)
        if end_others:
            await self._revoke_all(user.id, now)
        token = self._start_session(user.id, now)
        await self._session.commit()
        return IssuedSession(user=user, token=token)

    def _start_session(self, user_id: uuid.UUID, now: datetime) -> str:
        session_id = uuid.uuid4()
        token = tokens.generate_token()
        self._sessions.add(
            UserSession(
                id=session_id,
                user_id=user_id,
                token_hash=tokens.hash_token(token),
                created_at=now,
                last_seen_at=now,
                expires_at=now + self._policy.absolute_lifetime,
            )
        )
        self._audit(user_id, AuditAction.SESSION_CREATED, session_id, now)
        return token

    async def authenticate(self, token: str) -> User | None:
        found = await self._sessions.get_with_user(tokens.hash_token(token))
        if found is None:
            return None
        user_session, user = found
        now = self._clock()
        if (
            user_session.revoked_at is not None
            or now >= user_session.expires_at
            or now - user_session.last_seen_at >= self._policy.idle_timeout
            or not user.is_active
        ):
            return None
        if now - user_session.last_seen_at >= self._policy.last_seen_write_interval:
            # Runs inside the CurrentUser dependency, before any handler work, so this commit
            # carries only the touch (database.md: resolve CurrentUser before writing).
            await self._sessions.touch(user_session, now)
            await self._session.commit()
        return user

    async def logout(self, token: str | None) -> None:
        if token:
            await self._revoke(token, self._clock())
            await self._session.commit()

    async def open_sessions(self, user_id: uuid.UUID) -> list[OpenSession]:
        now = self._clock()
        return await self._sessions.list_open(user_id, now, now - self._policy.idle_timeout)

    async def end_other_sessions(self, user_id: uuid.UUID, token: str) -> int | None:
        """How many open ones it ended. None if this one has been ended in the meantime.

        One at a time for each user: two sessions that end each other would otherwise both end,
        or wait for each other forever.
        """
        await self._lock_account(user_id)
        now = self._clock()
        seen_after = now - self._policy.idle_timeout
        token_hash = tokens.hash_token(token)
        if not await self._sessions.is_open(user_id, token_hash, now, seen_after):
            return None
        last_uses = await self._revoke_all(user_id, now, except_token_hash=token_hash)
        await self._session.commit()
        return sum(last_seen_at > seen_after for last_seen_at in last_uses)

    async def change_password(
        self, user: User, token: str, current: str, new: str
    ) -> IssuedSession | None:
        """Ends every session, this one too: a thief may have a copy of its cookie. The answer
        carries a new one. None if this session has been ended in the meantime."""
        if not await passwords.verify_password(user.password_hash, current):
            raise _change_refused(user.id)
        new_hash = await passwords.hash_password(new)

        still_right = await self._lock_with_password(user, current)
        now = self._clock()
        seen_after = now - self._policy.idle_timeout
        if not await self._sessions.is_open(user.id, tokens.hash_token(token), now, seen_after):
            return None
        if not still_right:
            raise _change_refused(user.id)
        user.password_hash = new_hash
        self._audit(user.id, AuditAction.USER_PASSWORD_CHANGED, user.id, now)
        await self._revoke_all(user.id, now)
        issued = IssuedSession(user=user, token=self._start_session(user.id, now))
        await self._session.commit()
        return issued

    async def _lock_with_password(self, user: User, password: str) -> bool:
        """Locks the account. False if the password, checked before, has been changed since:
        otherwise a login could slip in while the password changes, and outlast it."""
        stored_hash = await self._lock_account(user.id)
        # A login at the same moment may have hashed the same password anew.
        return stored_hash == user.password_hash or await passwords.verify_password(
            stored_hash, password
        )

    async def _lock_account(self, user_id: uuid.UUID) -> str:
        async with self._busy_on_lock_conflict():
            return await self._users.lock(user_id, ACCOUNT_LOCK_TIMEOUT_MS)

    @asynccontextmanager
    async def _busy_on_lock_conflict(self) -> AsyncIterator[None]:
        try:
            yield
        except DBAPIError as exc:
            if _sqlstate(exc) not in {LOCK_NOT_AVAILABLE, DEADLOCK_DETECTED}:
                raise
            await self._session.rollback()
            raise account_busy() from None

    async def _revoke_all(
        self, user_id: uuid.UUID, now: datetime, except_token_hash: bytes | None = None
    ) -> list[datetime]:
        """When each of them was last used."""
        async with self._busy_on_lock_conflict():
            revoked = await self._sessions.revoke_all(user_id, now, except_token_hash)
        for session_id, _ in revoked:
            self._audit(user_id, AuditAction.SESSION_REVOKED, session_id, now)
        return [last_seen_at for _, last_seen_at in revoked]

    async def _revoke(self, token: str, now: datetime) -> None:
        revoked = await self._sessions.revoke(tokens.hash_token(token), now)
        if revoked is not None:
            session_id, user_id = revoked  # not always the user who is logging in
            self._audit(user_id, AuditAction.SESSION_REVOKED, session_id, now)

    def _audit(
        self, user_id: uuid.UUID, action: AuditAction, session_id: uuid.UUID, at: datetime
    ) -> None:
        AuditTrail(self._session, TenantContext(user_id)).record(
            Actor.session(), action, session_id, at
        )
