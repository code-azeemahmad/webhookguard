"""Tenant ownership and tenant-scoped data access (ADR-017).

The tenant is the user (MVP). Tenant-owned models use ``TenantOwned``; request code reaches
them only through ``TenantScopedRepository`` subclasses, which cannot be constructed without
a ``TenantContext`` and add the tenant predicate to every statement they build. ORM flushes
of objects loaded that way are addressed by primary key. Unscoped access (credential-hash
lookups, capture-token ingestion, system processes working on claimed rows) lives in
separately named classes; tests/unit/db/test_tenant_code_guard.py enforces this.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import (
    ColumnElement,
    ForeignKey,
    Select,
    column,
    event,
    func,
    inspect,
    select,
    table,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, Session, UOWTransaction, mapped_column

TENANT_COLUMN = "user_id"
IMMUTABLE_COLUMNS = frozenset({"id", TENANT_COLUMN})
# Lightweight reference: keeps app/db independent of the auth module that defines User.
_users = table("users", column("id"))


@dataclass(frozen=True)
class TenantContext:
    """The authenticated tenant. ``tenant_id`` is the owning user's id (ADR-017)."""

    tenant_id: uuid.UUID


class TenantMismatchError(RuntimeError):
    """Programming error: an operation would move data across or outside a tenant."""


class TenantOwned:
    """Mixin for tenant-owned tables: UUID primary key and indexed, cascading owner FK."""

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )


@event.listens_for(Session, "before_flush")
def _forbid_ownership_changes(session: Session, _: UOWTransaction, __: object) -> None:
    """Persistent tenant-owned rows can never change owner (or id) via the ORM."""
    for obj in session.dirty:
        if not isinstance(obj, TenantOwned):
            continue
        state = inspect(obj)
        for name in IMMUTABLE_COLUMNS:
            if state.attrs[name].history.has_changes():
                raise TenantMismatchError(f"{type(obj).__name__}.{name} is immutable")


class TenantScopedRepository[ModelT: TenantOwned]:
    """Base repository whose every statement is restricted to one tenant.

    Subclasses set ``model`` and build queries from ``_select()``, ``_owned()``, and the
    helpers below; they must never query ``model`` without ``_owned()``.
    """

    model: type[ModelT]

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if "model" not in cls.__dict__:
            raise TypeError(f"{cls.__name__} must set `model`")

    def __init__(self, session: AsyncSession, tenant: TenantContext) -> None:
        self._session = session
        self._tenant = tenant

    def _owned(self) -> ColumnElement[bool]:
        return self.model.user_id == self._tenant.tenant_id

    def _select(self) -> Select[ModelT]:
        return select(self.model).where(self._owned())

    async def get(self, resource_id: uuid.UUID) -> ModelT | None:
        result = await self._session.execute(self._select().where(self.model.id == resource_id))
        return result.scalar_one_or_none()

    async def _get_for_update(
        self, resource_id: uuid.UUID, *criteria: ColumnElement[bool]
    ) -> ModelT | None:
        """Load one owned row and lock it until the transaction ends.

        FOR NO KEY UPDATE (keys never change here): blocks concurrent writers of the row,
        not FK inserts that reference it. ``populate_existing`` refreshes an instance this
        session already holds, so callers never act on values read before the lock.
        """
        result = await self._session.execute(
            self._select()
            .where(self.model.id == resource_id, *criteria)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def _all(
        self, *criteria: ColumnElement[bool], order_by: Sequence[Any] = ()
    ) -> Sequence[ModelT]:
        result = await self._session.execute(self._select().where(*criteria).order_by(*order_by))
        return result.scalars().all()

    async def _count(self, *criteria: ColumnElement[bool]) -> int:
        result = await self._session.execute(
            select(func.count()).select_from(self.model).where(self._owned(), *criteria)
        )
        return result.scalar_one()

    async def _update_one(
        self, resource_id: uuid.UUID, *criteria: ColumnElement[bool], values: dict[str, Any]
    ) -> bool:
        """Update one owned row; False if it does not exist for this tenant (or criteria fail).

        For bulk-style updates that need no loaded instance. Writes that must read the row
        first (e.g. to audit a diff) use ``_get_for_update`` instead.
        """
        if IMMUTABLE_COLUMNS & values.keys():
            raise TenantMismatchError("id and tenant columns cannot be updated")
        result = await self._session.execute(
            update(self.model)
            .where(self._owned(), self.model.id == resource_id, *criteria)
            .values(**values)
            .returning(self.model.id)
        )
        return result.first() is not None

    def add(self, obj: ModelT) -> None:
        """Add a new row for this tenant. Loaded rows are never re-added (or re-owned)."""
        if not inspect(obj).transient:
            raise TenantMismatchError("add() accepts only new objects")
        owner = obj.user_id
        if owner is not None and owner != self._tenant.tenant_id:
            raise TenantMismatchError(f"{self.model.__name__} belongs to a different tenant")
        obj.user_id = self._tenant.tenant_id
        self._session.add(obj)

    async def lock_tenant(self) -> None:
        """Serialize per-tenant invariants (e.g. limits) until the transaction ends.

        FOR NO KEY UPDATE: conflicts with other lock_tenant() callers, but not with the
        KEY SHARE locks taken by FK checks, so inserts into the tenant's rows never wait.
        """
        result = await self._session.execute(
            select(_users.c.id)
            .where(_users.c.id == self._tenant.tenant_id)
            .with_for_update(key_share=True)
        )
        if result.first() is None:
            raise TenantMismatchError("tenant does not exist")
