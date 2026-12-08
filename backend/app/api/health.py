"""Liveness endpoint. Readiness (DB/Redis checks) is added in T003."""

from typing import Any

from fastapi import APIRouter

from app.common.envelope import success

router = APIRouter(tags=["health"])


@router.get("/health")
async def liveness() -> dict[str, Any]:
    return success({"status": "ok"})
