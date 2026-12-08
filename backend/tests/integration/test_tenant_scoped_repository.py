"""TenantScopedRepository against real PostgreSQL: another tenant's rows are invisible."""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.common.config import AppEnv, Settings
from app.db.engine import create_async_db_engine, create_async_session_factory
from app.db.tenancy import TenantContext, TenantMismatchError
from app.modules.api_keys.models import ApiKey
from app.modules.api_keys.repository import ApiKeyRepository
from app.modules.auth.models import User

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 8, tzinfo=UTC)


@pytest.fixture
async def factory(clean_database: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_db_engine(Settings(app_env=AppEnv.TEST, database_url=clean_database))
    try:
        yield create_async_session_factory(engine)
    finally:
        await engine.dispose()


async def _tenant(factory: async_sessionmaker[AsyncSession], email: str) -> TenantContext:
    async with factory() as session:
        user = User(email=email, password_hash="unused")
        session.add(user)
        await session.commit()
        return TenantContext(user.id)


async def _key(factory: async_sessionmaker[AsyncSession], tenant: TenantContext) -> ApiKey:
    async with factory() as session:
        key = ApiKey(
            name="k",
            key_prefix="wgk_x",
            key_hash=tenant.tenant_id.bytes * 2,
            created_at=NOW,
        )
        ApiKeyRepository(session, tenant).add(key)
        await session.commit()
        return key


async def test_reads_and_mutations_never_cross_tenants(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    alice = await _tenant(factory, "alice@example.com")
    bob = await _tenant(factory, "bob@example.com")
    alices_key = await _key(factory, alice)
    bobs_key = await _key(factory, bob)

    async with factory() as session:
        as_bob = ApiKeyRepository(session, bob)
        assert await as_bob.get(alices_key.id) is None
        assert [k.id for k in await as_bob.list_unrevoked()] == [bobs_key.id]
        assert await as_bob.count_unrevoked() == 1
        assert await as_bob.revoke(alices_key.id, NOW) is False
        await session.commit()

    async with factory() as session:
        as_alice = ApiKeyRepository(session, alice)
        found = await as_alice.get(alices_key.id)
        assert found is not None
        assert found.revoked_at is None  # bob's revoke attempt changed nothing


async def test_ownership_of_a_loaded_row_cannot_be_changed(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    alice = await _tenant(factory, "alice@example.com")
    bob = await _tenant(factory, "bob@example.com")
    alices_key = await _key(factory, alice)

    async with factory() as session:
        loaded = await ApiKeyRepository(session, alice).get(alices_key.id)
        assert loaded is not None
        loaded.user_id = bob.tenant_id

        with pytest.raises(TenantMismatchError):
            await session.flush()


async def test_lock_tenant_does_not_block_inserts_referencing_the_tenant(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    alice = await _tenant(factory, "alice@example.com")

    async with factory() as holder, factory() as other:
        await ApiKeyRepository(holder, alice).lock_tenant()
        # A concurrent FK insert (KEY SHARE lock on users) must not wait for the holder.
        await other.execute(text("SET LOCAL lock_timeout = '1s'"))
        await _key_in(other, alice)
        await other.commit()
        await holder.rollback()


async def test_lock_tenant_fails_for_a_deleted_tenant(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    ghost = TenantContext(uuid.uuid4())

    async with factory() as session:
        with pytest.raises(TenantMismatchError):
            await ApiKeyRepository(session, ghost).lock_tenant()


async def _key_in(session: AsyncSession, tenant: TenantContext) -> None:
    ApiKeyRepository(session, tenant).add(
        ApiKey(name="k", key_prefix="wgk_x", key_hash=uuid.uuid4().bytes * 2, created_at=NOW)
    )
    await session.flush()
