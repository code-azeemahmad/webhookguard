"""Argon2id password hashing on a dedicated, bounded worker pool (ADR-015).

Hashing is deliberately expensive (~64 MiB and several passes per call) and is reachable
without authentication (login/register), so it must not share the event loop's default
executor (used for DNS lookups by the DB/Redis clients) and must not queue without bound.
"""

import asyncio
import secrets
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from http import HTTPStatus
from typing import TypeVar

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from argon2.profiles import RFC_9106_LOW_MEMORY

from app.common.errors import AppError

MIN_PASSWORD_LENGTH = 12
# Upper bound on attacker-supplied input; Argon2 cost does not grow with length.
MAX_PASSWORD_LENGTH = 128

# Pinned explicitly so a library upgrade cannot silently change cost (time=3, 64 MiB, p=4).
# Peak hashing memory per API process ~= HASH_WORKERS x 64 MiB.
HASH_WORKERS = 4
# Requests beyond this many in-flight hash/verify jobs get 503 instead of queueing.
MAX_PENDING_HASHES = 32

T = TypeVar("T")


class HashPool:
    """Bounded executor with fail-fast admission. Event-loop-confined counter: no locks."""

    def __init__(self, workers: int, max_pending: int) -> None:
        self._executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="argon2")
        self._max_pending = max_pending
        self._pending = 0

    async def run(self, fn: Callable[..., T], *args: object) -> T:
        if self._pending >= self._max_pending:
            raise AppError(
                "SERVICE_BUSY", "Server is busy; retry shortly.", HTTPStatus.SERVICE_UNAVAILABLE
            )
        self._pending += 1
        try:
            return await asyncio.get_running_loop().run_in_executor(self._executor, fn, *args)
        finally:
            self._pending -= 1

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)


_hasher = PasswordHasher.from_parameters(RFC_9106_LOW_MEMORY)
_pool = HashPool(HASH_WORKERS, MAX_PENDING_HASHES)
# Verified against when an email is unknown so login timing does not reveal account existence.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))


def _verify_sync(stored_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(stored_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


async def hash_password(password: str) -> str:
    return await _pool.run(_hasher.hash, password)


async def verify_password(stored_hash: str, password: str) -> bool:
    return await _pool.run(_verify_sync, stored_hash, password)


async def burn_dummy_verification(password: str) -> None:
    await _pool.run(_verify_sync, _DUMMY_HASH, password)


def needs_rehash(stored_hash: str) -> bool:
    return _hasher.check_needs_rehash(stored_hash)
