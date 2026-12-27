"""Today's usage (docs/api.md). Accepts a session or an API key (ADR-016)."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.principal import CurrentTenant
from app.api.rate_limits import limited
from app.common.clock import utc_now
from app.common.envelope import success
from app.common.rate_limits import EVENT_READS
from app.db.session import get_db_session
from app.modules.auth.dependencies import no_store
from app.modules.usage.repository import DailyUsageRepository, day_of
from app.modules.usage.schemas import UsageOut

router = APIRouter(prefix="/usage", tags=["usage"], dependencies=[Depends(no_store)])


@router.get("", dependencies=[Depends(limited(EVENT_READS))])
async def usage_today(
    tenant: CurrentTenant, session: Annotated[AsyncSession, Depends(get_db_session)]
) -> dict[str, Any]:
    day = day_of(utc_now())
    usage = await DailyUsageRepository(session, tenant).on(day)
    return success(UsageOut.of(day, usage).model_dump(mode="json"))
