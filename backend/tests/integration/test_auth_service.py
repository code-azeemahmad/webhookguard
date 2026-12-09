"""AuthService paths that the HTTP tests cannot reach deterministically (real PostgreSQL)."""

from collections.abc import AsyncIterator

import pytest
from argon2 import PasswordHasher
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.config import AppEnv, Settings
from app.common.errors import AppError
from app.db.engine import create_async_db_engine, create_async_session_factory
from app.modules.auth import passwords
from app.modules.auth.models import User
from app.modules.auth.repository import UserRepository
from app.modules.auth.service import AuthService, SessionPolicy

pytestmark = pytest.mark.integration

PASSWORD = "correct horse battery staple"


@pytest.fixture
async def db_session(clean_database: str) -> AsyncIterator[AsyncSession]:
    settings = Settings(app_env=AppEnv.TEST, database_url=clean_database)
    engine = create_async_db_engine(settings)
    try:
        async with create_async_session_factory(engine)() as session:
            yield session
    finally:
        await engine.dispose()


def _service(session: AsyncSession) -> AuthService:
    return AuthService(session, SessionPolicy.from_settings(Settings(app_env=AppEnv.TEST)))


async def test_concurrent_registration_loses_race_with_conflict(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(db_session)
    await service.register("race@example.com", PASSWORD)

    # Simulate the other request's pre-check running before this one committed.
    async def not_found(self: UserRepository, email: str) -> None:
        return None

    monkeypatch.setattr(UserRepository, "get_by_email", not_found)

    with pytest.raises(AppError) as excinfo:
        await service.register("race@example.com", PASSWORD)

    assert excinfo.value.code == "EMAIL_ALREADY_REGISTERED"
    assert excinfo.value.status_code == 409


async def test_login_upgrades_outdated_password_hash(db_session: AsyncSession) -> None:
    weak_hash = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(PASSWORD)
    assert passwords.needs_rehash(weak_hash)
    db_session.add(User(email="legacy@example.com", password_hash=weak_hash))
    await db_session.commit()

    await _service(db_session).login("legacy@example.com", PASSWORD, presented_token=None)

    stored = (await db_session.execute(select(User.password_hash))).scalar_one()
    assert stored != weak_hash
    assert not passwords.needs_rehash(stored)
    assert await passwords.verify_password(stored, PASSWORD)


async def test_updated_at_is_loaded_after_rehash(db_session: AsyncSession) -> None:
    weak_hash = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(PASSWORD)
    user = User(email="legacy2@example.com", password_hash=weak_hash)
    db_session.add(user)
    await db_session.commit()
    before = user.updated_at

    issued = await _service(db_session).login("legacy2@example.com", PASSWORD, None)

    # Must not need a lazy load (MissingGreenlet under asyncio).
    assert issued.user.updated_at >= before


async def test_register_maps_constraint_violation_to_validation_error(
    db_session: AsyncSession,
) -> None:
    with pytest.raises(AppError) as excinfo:
        # Bypasses schema normalization: the DB check constraint is the backstop.
        await _service(db_session).register("Mixed@Example.com", PASSWORD)

    assert excinfo.value.status_code == 422
    assert excinfo.value.code == "INVALID_EMAIL"
