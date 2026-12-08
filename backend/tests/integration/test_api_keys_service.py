"""ApiKeyService time and concurrency behaviour against real PostgreSQL (ADR-016)."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.common.config import AppEnv, Settings
from app.common.errors import AppError
from app.db.engine import create_async_db_engine, create_async_session_factory
from app.db.tenancy import TenantContext
from app.modules.api_keys.models import ApiKey
from app.modules.api_keys.service import MAX_UNREVOKED_KEYS_PER_USER, ApiKeyService
from app.modules.auth.models import User

pytestmark = pytest.mark.integration

T0 = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


class SteppingClock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
async def factory(clean_database: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_db_engine(Settings(app_env=AppEnv.TEST, database_url=clean_database))
    try:
        yield create_async_session_factory(engine)
    finally:
        await engine.dispose()


@pytest.fixture
async def owner(factory: async_sessionmaker[AsyncSession]) -> TenantContext:
    async with factory() as session:
        user = User(email="owner@example.com", password_hash="unused")
        session.add(user)
        await session.commit()
        return TenantContext(user.id)


async def test_key_is_valid_until_the_instant_it_expires(
    factory: async_sessionmaker[AsyncSession], owner: TenantContext
) -> None:
    clock = SteppingClock(T0)
    async with factory() as session:
        created = await ApiKeyService(session, clock).create(owner, "k", expires_in_days=1)
    expires_at = T0 + timedelta(days=1)
    assert created.api_key.expires_at == expires_at

    clock.now = expires_at - timedelta(microseconds=1)
    async with factory() as session:
        assert await ApiKeyService(session, clock).authenticate(created.plaintext) is not None

    clock.now = expires_at
    async with factory() as session:
        assert await ApiKeyService(session, clock).authenticate(created.plaintext) is None


async def test_last_used_at_is_rewritten_only_after_the_interval(
    factory: async_sessionmaker[AsyncSession], owner: TenantContext
) -> None:
    clock = SteppingClock(T0)
    async with factory() as session:
        created = await ApiKeyService(session, clock).create(owner, "k", expires_in_days=None)
    assert created.api_key.expires_at is None

    async def use_at(when: datetime) -> datetime | None:
        clock.now = when
        async with factory() as session:
            assert await ApiKeyService(session, clock).authenticate(created.plaintext)
            return (await session.execute(select(ApiKey.last_used_at))).scalar_one()

    assert await use_at(T0) == T0
    assert await use_at(T0 + timedelta(seconds=59)) == T0
    assert await use_at(T0 + timedelta(seconds=60)) == T0 + timedelta(seconds=60)


async def test_concurrent_creates_cannot_exceed_the_limit(
    factory: async_sessionmaker[AsyncSession], owner: TenantContext
) -> None:
    async with factory() as session:
        service = ApiKeyService(session)
        for i in range(MAX_UNREVOKED_KEYS_PER_USER - 1):
            await service.create(owner, f"k{i}", expires_in_days=None)

    async def attempt(i: int) -> bool:
        async with factory() as session:
            try:
                await ApiKeyService(session).create(owner, f"race{i}", expires_in_days=None)
            except AppError as exc:
                assert exc.code == "API_KEY_LIMIT_REACHED"
                return False
            return True

    results = await asyncio.gather(*(attempt(i) for i in range(6)))

    assert results.count(True) == 1
    async with factory() as session:
        total = (
            await session.execute(
                select(func.count()).select_from(ApiKey).where(ApiKey.revoked_at.is_(None))
            )
        ).scalar_one()
    assert total == MAX_UNREVOKED_KEYS_PER_USER
