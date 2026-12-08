import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import make_transient_to_detached

from app.db.tenancy import TenantContext, TenantMismatchError, TenantScopedRepository
from app.modules.api_keys.models import ApiKey
from app.modules.api_keys.repository import ApiKeyRepository

TENANT = TenantContext(uuid.uuid4())


def _key(**overrides: object) -> ApiKey:
    values: dict[str, object] = {
        "name": "k",
        "key_prefix": "wgk_x",
        "key_hash": b"\0" * 32,
        "created_at": datetime(2026, 12, 8, tzinfo=UTC),
    }
    return ApiKey(**{**values, **overrides})


def test_add_stamps_the_tenant_on_new_rows() -> None:
    repo = ApiKeyRepository(AsyncSession(), TENANT)
    key = _key()

    repo.add(key)

    assert key.user_id == TENANT.tenant_id


def test_add_refuses_a_row_owned_by_another_tenant() -> None:
    repo = ApiKeyRepository(AsyncSession(), TENANT)

    with pytest.raises(TenantMismatchError):
        repo.add(_key(user_id=uuid.uuid4()))


def test_add_refuses_rows_that_are_not_new() -> None:
    repo = ApiKeyRepository(AsyncSession(), TENANT)
    loaded = _key(id=uuid.uuid4(), user_id=TENANT.tenant_id)
    make_transient_to_detached(loaded)
    assert inspect(loaded).detached

    with pytest.raises(TenantMismatchError):
        repo.add(loaded)


def test_scoped_select_always_filters_by_tenant() -> None:
    repo = ApiKeyRepository(AsyncSession(), TENANT)

    where = repo._select().whereclause

    assert where is not None
    assert where.compare(ApiKey.user_id == TENANT.tenant_id)


@pytest.mark.parametrize("column", ["user_id", "id"])
async def test_updates_cannot_change_identity_or_ownership(column: str) -> None:
    repo = ApiKeyRepository(AsyncSession(), TENANT)

    with pytest.raises(TenantMismatchError):
        await repo._update_one(uuid.uuid4(), values={column: uuid.uuid4()})


def test_subclass_without_model_is_rejected_at_definition() -> None:
    with pytest.raises(TypeError):

        class Broken(TenantScopedRepository[ApiKey]):  # pragma: no cover
            pass
