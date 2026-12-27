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
from app.modules.analytics.schemas import OverviewOut, OverviewQuery, ReportOut, ReportQuery
from app.modules.analytics.service import counting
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
    async with counting(session, request.app.state.overview_slots, tenant) as repository:
        figures = await repository.since(received_from)
    answer = OverviewOut.of(figures, period=query.period, received_from=received_from)
    return success(answer.model_dump(mode="json"))


@router.get("/report", dependencies=[Depends(limited(EVENT_READS))])
async def report(
    request: Request,
    tenant: CurrentTenant,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    query: Annotated[ReportQuery, Query()],
) -> dict[str, Any]:
    period = query.period
    received_from = utc_now() - period.length
    async with counting(session, request.app.state.overview_slots, tenant) as repository:
        found = await repository.report(
            received_from, period.bucket, period.bucket_count, query.endpoint_id
        )
    return success(ReportOut.of(period, received_from, found).model_dump(mode="json"))
