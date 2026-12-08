"""Liveness and readiness endpoints (outside /api/v1, see ADR-011).

Readiness currently checks PostgreSQL; the Redis check is added with the Redis client (T004/T024).
"""

from http import HTTPStatus
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.common.envelope import failure, success
from app.db.health import CheckStatus, check_database

router = APIRouter(tags=["health"])


@router.get("/health")
async def liveness() -> dict[str, Any]:
    return success({"status": "ok"})


@router.get("/health/ready")
async def readiness(request: Request) -> JSONResponse:
    database = await check_database(request.app.state.db_engine)
    if database is CheckStatus.OK:
        return JSONResponse(success({"status": "ready", "checks": {"database": database}}))
    return JSONResponse(
        failure(
            "NOT_READY",
            "Service dependencies are unavailable.",
            [{"check": "database", "status": database}],
        ),
        status_code=HTTPStatus.SERVICE_UNAVAILABLE,
    )
