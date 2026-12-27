"""API response contract for the daily usage."""

from datetime import date, datetime

from pydantic import BaseModel

from app.modules.usage.repository import Usage, next_day


class AmountOut(BaseModel):
    used: int
    limit: int


class UsageOut(BaseModel):
    day: date
    resets_at: datetime
    events: AmountOut
    bytes: AmountOut
    last_refused_at: datetime | None  # today

    @classmethod
    def of(cls, day: date, usage: Usage) -> "UsageOut":
        return cls(
            day=day,
            resets_at=next_day(day),
            events=AmountOut(used=usage.events, limit=usage.event_limit),
            bytes=AmountOut(used=usage.bytes, limit=usage.byte_limit),
            last_refused_at=usage.last_refused_at,
        )
