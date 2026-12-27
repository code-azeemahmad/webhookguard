"""Counting webhooks against the daily limits of a customer (T047, ADR-056)."""

import uuid
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import and_, func, select
from sqlalchemy.dialects.postgresql import insert

from app.db.tenancy import TenantScopedRepository
from app.modules.auth.models import User
from app.modules.usage.models import DailyUsage

# Approved by the product owner, 2026-12-27. Single customers can have others (users.daily_…).
DEFAULT_DAILY_EVENTS = 10_000
DEFAULT_DAILY_BYTES = 50_000_000


def day_of(moment: datetime) -> date:
    return moment.astimezone(UTC).date()


def next_day(day: date) -> datetime:
    return datetime.combine(day + timedelta(days=1), time(), UTC)


@dataclass(frozen=True)
class Usage:
    events: int
    bytes: int
    event_limit: int
    byte_limit: int

    @property
    def exceeded(self) -> bool:
        return self.events > self.event_limit or self.bytes > self.byte_limit

    def with_event(self, size: int) -> "Usage":
        return replace(self, events=self.events + 1, bytes=self.bytes + size)


class DailyUsageRepository(TenantScopedRepository[DailyUsage]):
    model = DailyUsage

    async def on(self, day: date) -> Usage:
        result = await self._session.execute(
            select(
                func.coalesce(DailyUsage.events, 0),
                func.coalesce(DailyUsage.bytes, 0),
                func.coalesce(User.daily_event_limit, DEFAULT_DAILY_EVENTS),
                func.coalesce(User.daily_byte_limit, DEFAULT_DAILY_BYTES),
            )
            .select_from(User)
            .outerjoin(DailyUsage, and_(self._owned(), DailyUsage.day == day))
            .where(User.id == self._tenant.tenant_id)
        )
        events, size, event_limit, byte_limit = result.one()
        return Usage(events, size, event_limit, byte_limit)

    async def count(self, day: date, size: int, limits: Usage) -> Usage:
        """Add one webhook. Locks the customer's counter until the transaction ends, so do this
        last: all their captures wait for it."""
        result = await self._session.execute(
            insert(DailyUsage)
            .values(id=uuid.uuid4(), user_id=self._tenant.tenant_id, day=day, events=1, bytes=size)
            .on_conflict_do_update(
                index_elements=["user_id", "day"],
                set_={"events": DailyUsage.events + 1, "bytes": DailyUsage.bytes + size},
            )
            .returning(DailyUsage.events, DailyUsage.bytes)
        )
        events, total = result.one()
        return replace(limits, events=events, bytes=total)
