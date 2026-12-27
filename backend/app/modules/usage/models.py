"""What each customer sent today (T047, ADR-056)."""

from datetime import date, datetime

from sqlalchemy import BigInteger, CheckConstraint, Date, DateTime, Integer, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.tenancy import TenantOwned


class DailyUsage(TenantOwned, Base):
    """A customer has several counters, so that their captures do not wait for each other.
    What they sent on a day is the sum of the counters of that day."""

    __tablename__ = "daily_usage"
    __table_args__ = (
        UniqueConstraint("user_id", "slot"),
        CheckConstraint("events >= 0 AND bytes >= 0", name="not_negative"),
    )

    slot: Mapped[int] = mapped_column(Integer)
    day: Mapped[date] = mapped_column(Date)  # in UTC; a new day starts the counter again
    events: Mapped[int] = mapped_column(Integer)
    bytes: Mapped[int] = mapped_column(BigInteger)
    refused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
