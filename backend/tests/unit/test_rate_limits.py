"""Request limits per tenant, with Redis faked or failing (T044, ADR-033)."""

import asyncio
import logging
import time
import uuid
from typing import Any, cast

import pytest
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from app.common import rate_limits
from app.common.rate_limits import CHANGES, EVENT_READS, REPLAYS, RateLimiter, Window

TENANT = uuid.UUID("0b5f4a5e-8f43-4c1b-9f0e-2d7a1c3b4e5f")
MINUTE, DAY = 60, 86_400


def test_approved_limits() -> None:
    assert REPLAYS.windows == (Window(60, MINUTE), Window(2_000, DAY))
    assert EVENT_READS.windows == (Window(300, MINUTE),)
    assert CHANGES.windows == (Window(30, MINUTE), Window(300, DAY))


async def test_everything_is_allowed_without_redis() -> None:
    assert await RateLimiter(None).seconds_to_wait(REPLAYS, TENANT) is None


class BrokenRedis:
    """Fails, or never answers."""

    def __init__(self, error: Exception | None) -> None:
        self._error = error
        self.calls = 0

    def pipeline(self, **_: object) -> "BrokenRedis":
        return self

    async def __aenter__(self) -> "BrokenRedis":
        return self

    async def __aexit__(self, *_: object) -> None: ...

    def incr(self, _: str) -> None: ...

    def expire(self, *_: object) -> None: ...

    async def execute(self) -> Any:
        self.calls += 1
        if self._error is not None:
            raise self._error
        await asyncio.sleep(30)


@pytest.mark.parametrize(
    "error", [RedisConnectionError("redis://u:pw-zz9@r"), OSError("pw-zz9"), None]
)
async def test_requests_are_allowed_when_redis_fails_or_hangs(
    error: Exception | None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(rate_limits, "REDIS_TIMEOUT_SECONDS", 0.05)
    limiter = RateLimiter(cast(Redis, BrokenRedis(error)))

    begun = time.monotonic()
    with caplog.at_level(logging.INFO, logger="app.common.rate_limits"):
        assert await limiter.seconds_to_wait(REPLAYS, TENANT) is None

    assert time.monotonic() - begun < 5
    [record] = caplog.records
    assert (record.levelno, record.msg) == (logging.ERROR, "rate_limit_unavailable")
    assert "pw-zz9" not in repr(vars(record))


async def test_redis_is_left_alone_for_a_while_after_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis = BrokenRedis(RedisConnectionError())
    limiter = RateLimiter(cast(Redis, redis))
    for _ in range(3):
        assert await limiter.seconds_to_wait(EVENT_READS, TENANT) is None
    assert redis.calls == 1

    later = time.monotonic() + rate_limits.REDIS_PAUSE_SECONDS
    monkeypatch.setattr("app.common.rate_limits.time.monotonic", lambda: later)
    await limiter.seconds_to_wait(EVENT_READS, TENANT)
    assert redis.calls == 2
