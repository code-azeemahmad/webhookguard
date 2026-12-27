"""Counts the figures of the overview without getting in the way of captures (ADR-052).

Captures use the same few database connections, and counting takes longer the more webhooks a
customer has.
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from http import HTTPStatus

from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.errors import AppError
from app.db.tenancy import TenantContext
from app.modules.analytics.repository import DeliveryFigures, DeliveryFiguresRepository

MAX_AT_ONCE = 3
MAX_SECONDS = 5.0
_QUERY_CANCELED = "57014"


def overview_busy() -> AppError:
    return AppError(
        "OVERVIEW_BUSY",
        "Figures are already being counted. Try again in a moment.",
        HTTPStatus.SERVICE_UNAVAILABLE,
        headers={"Retry-After": "1"},
    )


def period_too_large() -> AppError:
    return AppError(
        "PERIOD_TOO_LARGE",
        "There are too many webhooks in this period to count them now. Choose a shorter one.",
        HTTPStatus.UNPROCESSABLE_ENTITY,
    )


class OverviewSlots:
    """One per process. Refuses instead of waiting: a waiting request holds a connection too."""

    def __init__(self) -> None:
        self._counting: set[uuid.UUID] = set()

    @contextmanager
    def take(self, tenant_id: uuid.UUID) -> Iterator[None]:
        if tenant_id in self._counting or len(self._counting) >= MAX_AT_ONCE:
            raise overview_busy()
        self._counting.add(tenant_id)
        try:
            yield
        finally:
            self._counting.discard(tenant_id)


async def delivery_figures(
    session: AsyncSession, slots: OverviewSlots, tenant: TenantContext, received_from: datetime
) -> DeliveryFigures:
    with slots.take(tenant.tenant_id):
        limit = f"{round(MAX_SECONDS * 1000)}ms"
        # Until the end of the transaction.
        await session.execute(select(func.set_config("statement_timeout", limit, True)))
        try:
            return await DeliveryFiguresRepository(session, tenant).since(received_from)
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) == _QUERY_CANCELED:
                raise period_too_large() from None
            raise
