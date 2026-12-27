"""What each customer sent on each day (T047, ADR-056)."""

from datetime import date

from sqlalchemy import BigInteger, CheckConstraint, Date, Integer, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.tenancy import TenantOwned


class DailyUsage(TenantOwned, Base):
    __tablename__ = "daily_usage"
    __table_args__ = (
        UniqueConstraint("user_id", "day"),
        CheckConstraint("events >= 0 AND bytes >= 0", name="not_negative"),
    )

    day: Mapped[date] = mapped_column(Date)  # in UTC
    events: Mapped[int] = mapped_column(Integer)
    bytes: Mapped[int] = mapped_column(BigInteger)
