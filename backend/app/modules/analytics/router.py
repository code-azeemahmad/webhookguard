"""Analytics routes (docs/api.md). Accept a session or an API key (ADR-016)."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.principal import CurrentTenant
from app.api.rate_limits import limited
from app.common.clock import utc_now
from app.common.envelope import success
from app.common.rate_limits import EVENT_READS
from app.db.session import get_db_session
from app.modules.analytics.schemas import OverviewOut, OverviewQuery
from app.modules.analytics.service import delivery_figures
from app.modules.auth.dependencies import no_store

router = APIRouter(prefix="/analytics", tags=["analytics"], dependencies=[Depends(no_store)])


@router.get("/overview", dependencies=[Depends(limited(EVENT_READS))])
async def overview(
    request: Request,
    tenant: CurrentTenant,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    query: Annotated[OverviewQuery, Query()],
) -> dict[str, Any]:
    received_from = utc_now() - query.period.length
    slots = request.app.state.overview_slots
    figures = await delivery_figures(session, slots, tenant, received_from)
    return success(OverviewOut.of(query.period, received_from, figures).model_dump(mode="json"))
