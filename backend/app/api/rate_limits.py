"""Applies request limits to routes (T044, ADR-033): ``dependencies=[Depends(limited(...))]``.

The limit is the tenant's: its dashboard sessions and API keys count together. Requests without
a valid credential are refused before they are counted.
"""

import logging
from collections.abc import Awaitable, Callable
from http import HTTPStatus

from fastapi import Request

from app.api.principal import CurrentTenant
from app.common.errors import AppError
from app.common.rate_limits import RateLimit, RateLimiter

logger = logging.getLogger(__name__)


def rate_limited(retry_after: int) -> AppError:
    return AppError(
        "RATE_LIMITED",
        "Too many requests; retry later.",
        HTTPStatus.TOO_MANY_REQUESTS,
        headers={"Retry-After": str(retry_after)},
    )


def limited(limit: RateLimit) -> Callable[[Request, CurrentTenant], Awaitable[None]]:
    async def check(request: Request, tenant: CurrentTenant) -> None:
        limiter: RateLimiter = request.app.state.rate_limiter
        wait = await limiter.seconds_to_wait(limit, tenant.tenant_id)
        if wait is None:
            return
        logger.info("rate_limited", extra={"limit": limit.name, "tenant_id": str(tenant.tenant_id)})
        raise rate_limited(wait)

    return check
