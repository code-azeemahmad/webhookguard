"""Database readiness probe."""

import asyncio
import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.common.checks import READINESS_TIMEOUT_SECONDS, CheckStatus

logger = logging.getLogger(__name__)


async def check_database(engine: AsyncEngine | None) -> CheckStatus:
    if engine is None:
        return CheckStatus.NOT_CONFIGURED
    try:
        async with asyncio.timeout(READINESS_TIMEOUT_SECONDS):
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
    except Exception as exc:
        # Type only: driver messages can include host/user details.
        logger.warning(
            "readiness_check_failed",
            extra={"check": "database", "error_type": type(exc).__name__},
        )
        return CheckStatus.UNAVAILABLE
    return CheckStatus.OK
