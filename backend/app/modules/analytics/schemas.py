"""Analytics API contracts (ADR-052)."""

from datetime import datetime, timedelta
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict

from app.modules.analytics.repository import DeliveryFigures


class Period(StrEnum):
    """Not longer than webhooks are kept (ADR-050)."""

    DAY = "24h"
    WEEK = "7d"
    MONTH = "30d"

    @property
    def length(self) -> timedelta:
        return {
            Period.DAY: timedelta(days=1),
            Period.WEEK: timedelta(days=7),
            Period.MONTH: timedelta(days=30),
        }[self]


class OverviewQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period: Period = Period.DAY


class DeliveryTimeOut(BaseModel):
    median: int
    p95: int


class OverviewOut(BaseModel):
    period: Period
    received_from: datetime
    received: int
    delivered: int
    dead: int
    waiting: int
    cancelled: int
    success_rate: float | None  # 0 to 1; None: nothing has been delivered or given up
    delivery_time_ms: DeliveryTimeOut | None

    @classmethod
    def of(cls, period: Period, received_from: datetime, figures: DeliveryFigures) -> Self:
        finished = figures.delivered + figures.dead
        median, p95 = figures.median_seconds, figures.p95_seconds
        return cls(
            period=period,
            received_from=received_from,
            received=figures.received,
            delivered=figures.delivered,
            dead=figures.dead,
            waiting=figures.waiting,
            cancelled=figures.cancelled,
            success_rate=figures.delivered / finished if finished else None,
            delivery_time_ms=None
            if median is None or p95 is None
            else DeliveryTimeOut(median=round(median * 1000), p95=round(p95 * 1000)),
        )
