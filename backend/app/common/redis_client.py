"""Async Redis client factory and readiness probe.

Redis is transport/cache only (ADR-002): nothing here may become a source of truth.
"""

import asyncio
import logging
from urllib.parse import urlsplit

from redis.asyncio import Redis

from app.common.checks import READINESS_TIMEOUT_SECONDS, CheckStatus
from app.common.config import Settings

logger = logging.getLogger(__name__)

REDIS_SCHEMES = frozenset({"redis", "rediss"})
REDIS_CONNECT_TIMEOUT_SECONDS = 2.0
REDIS_SOCKET_TIMEOUT_SECONDS = 2.0
REDIS_HEALTH_CHECK_INTERVAL_SECONDS = 30


def validate_redis_url(raw_url: str) -> str:
    """Errors never include the URL (it may embed a password)."""
    if urlsplit(raw_url).scheme not in REDIS_SCHEMES:
        raise ValueError("REDIS_URL must use the redis:// or rediss:// scheme")
    return raw_url


def create_redis_client(settings: Settings) -> Redis:
    if settings.redis_url is None:
        raise ValueError("REDIS_URL is not configured")
    url = validate_redis_url(settings.redis_url.get_secret_value())
    return Redis.from_url(
        url,
        socket_connect_timeout=REDIS_CONNECT_TIMEOUT_SECONDS,
        socket_timeout=REDIS_SOCKET_TIMEOUT_SECONDS,
        health_check_interval=REDIS_HEALTH_CHECK_INTERVAL_SECONDS,
    )


async def check_redis(client: Redis | None) -> CheckStatus:
    if client is None:
        return CheckStatus.NOT_CONFIGURED
    try:
        async with asyncio.timeout(READINESS_TIMEOUT_SECONDS):
            await client.ping()
    except Exception as exc:
        logger.warning(
            "readiness_check_failed",
            extra={"check": "redis", "error_type": type(exc).__name__},
        )
        return CheckStatus.UNAVAILABLE
    return CheckStatus.OK
