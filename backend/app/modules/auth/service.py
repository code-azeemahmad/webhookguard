"""Auth use cases: registration, login, session authentication, logout (ADR-015).

Services own transactions: each public method commits before returning (ADR-012).
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http import HTTPStatus

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.config import Settings
from app.common.errors import AppError
from app.modules.auth import passwords, tokens
from app.modules.auth.models import User, UserSession
from app.modules.auth.repository import SessionRepository, UserRepository

UNIQUE_VIOLATION = "23505"
CHECK_VIOLATION = "23514"
# Write last_seen_at at most this often (avoids a DB write on every request). Capped at a
# quarter of the idle timeout so activity always refreshes the session before it idles out.
LAST_SEEN_WRITE_INTERVAL = timedelta(seconds=60)
IDLE_TIMEOUT_WRITE_FRACTION = 4

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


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


def _sqlstate(exc: IntegrityError) -> str | None:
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

    async def login(self, email: str, password: str, presented_token: str | None) -> IssuedSession:
        user = await self._users.get_by_email(email)
        if user is None:
            await passwords.burn_dummy_verification(password)
            raise invalid_credentials()
        # Verify before checking is_active so inactive accounts take the same time to reject.
        if not await passwords.verify_password(user.password_hash, password):
            raise invalid_credentials()
        if not user.is_active:
            raise invalid_credentials()
        if passwords.needs_rehash(user.password_hash):
            # Adds one hash to this (already authenticated) login; accepted timing difference.
            user.password_hash = await passwords.hash_password(password)

        now = self._clock()
        if presented_token:
            await self._sessions.revoke(tokens.hash_token(presented_token), now)
        token = tokens.generate_token()
        self._sessions.add(
            UserSession(
                user_id=user.id,
                token_hash=tokens.hash_token(token),
                created_at=now,
                last_seen_at=now,
                expires_at=now + self._policy.absolute_lifetime,
            )
        )
        await self._session.commit()
        return IssuedSession(user=user, token=token)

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
            await self._sessions.revoke(tokens.hash_token(token), self._clock())
            await self._session.commit()
