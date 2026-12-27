"""Counting webhooks against the daily limits of a customer (T047, ADR-056)."""

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import and_, case, func, select
from sqlalchemy.dialects.postgresql import insert

from app.db.tenancy import TenantScopedRepository
from app.modules.auth.models import User
from app.modules.usage.models import DailyUsage

# Approved by the product owner, 2026-12-27. Single customers can have others (users.daily_…).
DEFAULT_DAILY_EVENTS = 10_000
DEFAULT_DAILY_BYTES = 50_000_000

# Counters of one customer. A database connection always uses the same one, so captures wait for
# each other only if two connections share a counter.
SLOTS = 32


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
    last_refused_at: datetime | None = None

    def fits(self, size: int) -> bool:
        """Whether one more webhook of this size stays within the limits."""
        return self.events < self.event_limit and self.bytes + size <= self.byte_limit


class DailyUsageRepository(TenantScopedRepository[DailyUsage]):
    model = DailyUsage

    async def on(self, day: date) -> Usage:
        result = await self._session.execute(
            select(
                func.coalesce(func.sum(DailyUsage.events), 0),
                func.coalesce(func.sum(DailyUsage.bytes), 0),
                func.coalesce(User.daily_event_limit, DEFAULT_DAILY_EVENTS),
                func.coalesce(User.daily_byte_limit, DEFAULT_DAILY_BYTES),
                func.max(DailyUsage.refused_at),
            )
            .select_from(User)
            .outerjoin(DailyUsage, and_(self._owned(), DailyUsage.day == day))
            .where(User.id == self._tenant.tenant_id)
            .group_by(User.id)
        )
        events, size, event_limit, byte_limit, refused_at = result.one()
        return Usage(int(events), int(size), event_limit, byte_limit, refused_at)

    async def count(self, day: date, size: int) -> None:
        """Add one webhook. Locks one of the customer's counters until the transaction ends."""
        await self._add(day, events=1, size=size, refused_at=None)

    async def note_refusal(self, day: date, refused_at: datetime) -> None:
        await self._add(day, events=0, size=0, refused_at=refused_at)

    async def _add(self, day: date, events: int, size: int, refused_at: datetime | None) -> None:
        statement = insert(DailyUsage).values(
            id=uuid.uuid4(),
            user_id=self._tenant.tenant_id,
            slot=func.pg_backend_pid() % SLOTS,
            day=day,
            events=events,
            bytes=size,
            refused_at=refused_at,
        )
        new = statement.excluded
        # Not "another day": a capture that began before midnight must not bring yesterday back.
        new_day = DailyUsage.day < new.day
        await self._session.execute(
            statement.on_conflict_do_update(
                index_elements=["user_id", "slot"],
                set_={
                    "day": func.greatest(DailyUsage.day, new.day),
                    "events": case((new_day, new.events), else_=DailyUsage.events + new.events),
                    "bytes": case((new_day, new.bytes), else_=DailyUsage.bytes + new.bytes),
                    "refused_at": case(
                        (new_day, new.refused_at),
                        (DailyUsage.day > new.day, DailyUsage.refused_at),  # noted after midnight
                        else_=func.greatest(DailyUsage.refused_at, new.refused_at),
                    ),
                },
            )
        )
