"""Liveness and readiness endpoints (outside /api/v1, see ADR-011).

Readiness must stay internal: Nginx denies /health/ready to external callers.
"""

import asyncio
from http import HTTPStatus
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.common.checks import CheckStatus
from app.common.envelope import failure, success
from app.common.redis_client import check_redis
from app.db.health import check_database

router = APIRouter(tags=["health"])


@router.get("/health")
async def liveness() -> dict[str, Any]:
    return success({"status": "ok"})


@router.get("/health/ready")
async def readiness(request: Request) -> JSONResponse:
    state = request.app.state
    database, redis = await asyncio.gather(
        check_database(getattr(state, "db_engine", None)),
        check_redis(getattr(state, "redis", None)),
    )
    checks = {"database": database, "redis": redis}
    if all(status is CheckStatus.OK for status in checks.values()):
        return JSONResponse(success({"status": "ready", "checks": checks}))
    details = [
        {"check": name, "status": status}
        for name, status in checks.items()
        if status is not CheckStatus.OK
    ]
    return JSONResponse(
        failure("NOT_READY", "Service dependencies are unavailable.", details),
        status_code=HTTPStatus.SERVICE_UNAVAILABLE,
    )
