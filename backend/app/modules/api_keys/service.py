"""API key use cases (ADR-016). Services commit before returning (ADR-012)."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from http import HTTPStatus

from sqlalchemy.ext.asyncio import AsyncSession

from app.common.clock import Clock, utc_now
from app.common.errors import AppError
from app.modules.api_keys.keys import generate_api_key, looks_like_api_key
from app.modules.api_keys.models import ApiKey
from app.modules.api_keys.repository import ApiKeyRepository
from app.modules.auth.models import User
from app.modules.auth.tokens import hash_token

# Provisional (ADR-016): bounds listing size and blast radius; revoke keys to free slots.
MAX_UNREVOKED_KEYS_PER_USER = 25
LAST_USED_WRITE_INTERVAL = timedelta(seconds=60)


@dataclass(frozen=True)
class CreatedKey:
    api_key: ApiKey
    plaintext: str


def key_limit_reached() -> AppError:
    return AppError(
        "API_KEY_LIMIT_REACHED",
        f"At most {MAX_UNREVOKED_KEYS_PER_USER} API keys; revoke one to create another.",
        HTTPStatus.CONFLICT,
    )


def key_not_found() -> AppError:
    return AppError("API_KEY_NOT_FOUND", "API key not found.", HTTPStatus.NOT_FOUND)


class ApiKeyService:
    def __init__(self, session: AsyncSession, clock: Clock = utc_now) -> None:
        self._session = session
        self._keys = ApiKeyRepository(session)
        self._clock = clock

    async def create(self, owner: User, name: str, expires_in_days: int | None) -> CreatedKey:
        # The row lock is released on commit, or by session teardown (rollback) on error.
        # No explicit rollback here: it would expire every loaded instance, including the
        # principal's User (lazy loads raise MissingGreenlet under asyncio).
        await self._keys.lock_owner(owner.id)
        if await self._keys.count_unrevoked(owner.id) >= MAX_UNREVOKED_KEYS_PER_USER:
            raise key_limit_reached()
        now = self._clock()
        issued = generate_api_key()
        api_key = ApiKey(
            user_id=owner.id,
            name=name,
            key_prefix=issued.display_prefix,
            key_hash=issued.key_hash,
            created_at=now,
            expires_at=now + timedelta(days=expires_in_days) if expires_in_days else None,
        )
        self._keys.add(api_key)
        await self._session.commit()
        return CreatedKey(api_key=api_key, plaintext=issued.plaintext)

    async def list_keys(self, owner: User) -> Sequence[ApiKey]:
        return await self._keys.list_unrevoked(owner.id)

    async def revoke(self, owner: User, key_id: uuid.UUID) -> None:
        if not await self._keys.revoke(owner.id, key_id, self._clock()):
            raise key_not_found()  # unknown, already revoked, or another user's key
        await self._session.commit()

    async def authenticate(self, token: str) -> User | None:
        if not looks_like_api_key(token):
            return None
        found = await self._keys.get_with_user(hash_token(token))
        if found is None:
            return None
        api_key, user = found
        now = self._clock()
        if (
            api_key.revoked_at is not None
            or (api_key.expires_at is not None and now >= api_key.expires_at)
            or not user.is_active
        ):
            return None
        if api_key.last_used_at is None or now - api_key.last_used_at >= LAST_USED_WRITE_INTERVAL:
            # Runs inside the CurrentUser dependency before handler work (see database.md).
            await self._keys.touch(api_key.id, now)
            await self._session.commit()
        return user
