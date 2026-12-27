"""Analytics API contracts (ADR-052, ADR-053)."""

import uuid
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Self

from pydantic import BaseModel, ConfigDict

from app.modules.analytics.repository import DeliveryFigures, Report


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

    @property
    def bucket(self) -> timedelta:
        """The part of the period that one point of a chart stands for."""
        return {
            Period.DAY: timedelta(hours=1),
            Period.WEEK: timedelta(hours=6),
            Period.MONTH: timedelta(days=1),
        }[self]

    @property
    def bucket_count(self) -> int:
        return self.length // self.bucket


class OverviewQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period: Period = Period.DAY


class ReportQuery(OverviewQuery):
    endpoint_id: uuid.UUID | None = None


class DeliveryTimeOut(BaseModel):
    median: int
    p95: int


class FiguresOut(BaseModel):
    received: int
    delivered: int
    dead: int
    waiting: int
    cancelled: int
    retried: int  # needed more than one attempt
    success_rate: float | None  # 0 to 1; None: nothing has been delivered or given up
    delivery_time_ms: DeliveryTimeOut | None

    @classmethod
    def of(cls, figures: DeliveryFigures, **others: Any) -> Self:
        finished = figures.delivered + figures.dead
        median, p95 = figures.median_seconds, figures.p95_seconds
        return cls(
            **others,
            received=figures.received,
            delivered=figures.delivered,
            dead=figures.dead,
            waiting=figures.waiting,
            cancelled=figures.cancelled,
            retried=figures.retried,
            success_rate=figures.delivered / finished if finished else None,
            delivery_time_ms=None
            if median is None or p95 is None
            else DeliveryTimeOut(median=round(median * 1000), p95=round(p95 * 1000)),
        )


class OverviewOut(FiguresOut):
    period: Period
    received_from: datetime


class BucketOut(FiguresOut):
    starts_at: datetime


class EndpointOut(FiguresOut):
    endpoint_id: uuid.UUID


class ReportOut(BaseModel):
    period: Period
    received_from: datetime
    bucket_seconds: int
    buckets: list[BucketOut]  # oldest first, the empty ones too
    endpoints: list[EndpointOut]  # the busiest first, without those that received nothing

    @classmethod
    def of(cls, period: Period, received_from: datetime, report: Report) -> Self:
        busiest_first = sorted(
            report.endpoints.items(), key=lambda item: (-item[1].received, item[0])
        )
        return cls(
            period=period,
            received_from=received_from,
            bucket_seconds=int(period.bucket.total_seconds()),
            buckets=[
                BucketOut.of(
                    report.buckets.get(position, DeliveryFigures()),
                    starts_at=received_from + position * period.bucket,
                )
                for position in range(period.bucket_count)
            ],
            endpoints=[
                EndpointOut.of(figures, endpoint_id=endpoint_id)
                for endpoint_id, figures in busiest_first
            ],
        )
