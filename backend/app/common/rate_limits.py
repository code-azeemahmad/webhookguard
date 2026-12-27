"""Request limits per tenant, counted in Redis (T044, ADR-033).

Limits per client address and per capture URL are Nginx's (infrastructure/nginx): their keys
come from outside, and in Redis enough made-up ones could fill the memory that the delivery
queue shares.

Fixed windows: a burst across the end of a window can reach twice the limit. If Redis fails or
is slow, requests are allowed: an outage of ours must not lock customers out.
"""

import asyncio
import logging
import math
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from redis.asyncio import Redis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

# The API's Redis user may use only these keys (infrastructure/redis/acl.rules).
KEY_PREFIX = "wg:ratelimit:"
REDIS_TIMEOUT_SECONDS = 0.25
# After a failure Redis is left alone for this long, and nothing is counted. Every request that
# waits for it holds a database connection, which captures need too.
REDIS_PAUSE_SECONDS = 5.0
_MINUTE = 60
_DAY = 86_400


@dataclass(frozen=True)
class Window:
    limit: int
    seconds: int


@dataclass(frozen=True)
class RateLimit:
    name: str
    windows: tuple[Window, ...]  # shortest first


# Approved by the product owner, 2026-12-26.
REPLAYS = RateLimit("replays", (Window(60, _MINUTE), Window(2_000, _DAY)))
EVENT_READS = RateLimit("event_reads", (Window(300, _MINUTE),))
# Endpoints and API keys. Every change leaves an audit record, and deletes are soft.
CHANGES = RateLimit("changes", (Window(30, _MINUTE), Window(300, _DAY)))
# Wrong current passwords count too. No limit for the day: whoever stole a session could use it up,
# and the owner could not change the password until the next one.
PASSWORD_CHANGES = RateLimit("password_changes", (Window(5, 15 * _MINUTE),))


class RateLimiter:
    """One per process: it remembers when Redis failed last."""

    def __init__(self, redis: Redis | None, clock: Callable[[], float] = time.time) -> None:
        self._redis = redis
        self._clock = clock
        self._paused_until = 0.0

    async def seconds_to_wait(self, limit: RateLimit, tenant_id: uuid.UUID) -> int | None:
        """Count one request. None if it may go ahead, otherwise when to try again."""
        if self._redis is None or time.monotonic() < self._paused_until:
            return None
        try:
            async with asyncio.timeout(REDIS_TIMEOUT_SECONDS):
                return await self._count(self._redis, limit, tenant_id)
        except (RedisError, OSError) as exc:  # TimeoutError is an OSError
            self._paused_until = time.monotonic() + REDIS_PAUSE_SECONDS
            logger.error(
                "rate_limit_unavailable",
                extra={"limit": limit.name, "error_type": type(exc).__name__},
            )
            return None

    async def _count(self, redis: Redis, limit: RateLimit, tenant_id: uuid.UUID) -> int | None:
        now = self._clock()
        # One window at a time: a request refused for the minute must not use up the day.
        for window in limit.windows:
            number, elapsed = divmod(now, window.seconds)
            key = f"{KEY_PREFIX}{limit.name}:{window.seconds}:{tenant_id}:{int(number)}"
            async with redis.pipeline(transaction=True) as pipe:
                pipe.incr(key)  # sent as INCRBY
                pipe.expire(key, window.seconds)
                count, _ = await pipe.execute()
            if count > window.limit:
                return math.ceil(window.seconds - elapsed)
        return None
