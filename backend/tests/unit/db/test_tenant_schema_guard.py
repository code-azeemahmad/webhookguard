"""Every table is either tenant-owned or explicitly exempt, with a reason (ADR-017)."""

from sqlalchemy import ForeignKeyConstraint, Table

from app.db.base import Base
from app.db.tenancy import TENANT_COLUMN, TenantOwned
from app.models import Base as RegisteredBase  # noqa: F401  (registers all models)

# Tables that legitimately have no owning tenant. Adding one requires a reason here.
TENANT_EXEMPT: dict[str, str] = {
    "users": "the tenant itself",
    "user_sessions": "credential store; reached only by token hash, cascades from users",
}


def _mapped_classes() -> dict[str, type]:
    return {
        table.name: m.class_
        for m in Base.registry.mappers
        if isinstance(table := m.local_table, Table)
    }


def _leading_columns(table: Table) -> list[str]:
    """First column of every index and unique constraint (PostgreSQL backs both by an index)."""
    leading = [list(index.columns)[0].name for index in table.indexes if list(index.columns)]
    for constraint in table.constraints:
        columns = list(getattr(constraint, "columns", []))
        if columns and constraint is not table.primary_key:
            leading.append(columns[0].name)
    return leading


def _tenant_problems(table: Table, cls: type | None) -> list[str]:
    if cls is None or not issubclass(cls, TenantOwned):
        return [f"{table.name}: model must use the TenantOwned mixin"]
    problems = []
    column = table.c[TENANT_COLUMN]
    if column.nullable:
        problems.append(f"{table.name}.{TENANT_COLUMN} must be NOT NULL")
    targets = {(fk.target_fullname, fk.ondelete) for fk in column.foreign_keys}
    if ("users.id", "CASCADE") not in targets:
        problems.append(f"{table.name}.{TENANT_COLUMN} must reference users.id ON DELETE CASCADE")
    if TENANT_COLUMN not in _leading_columns(table):
        problems.append(f"{table.name}: needs an index leading with {TENANT_COLUMN}")
    return problems


def _cross_tenant_fk_problems(table: Table, tenant_tables: set[str]) -> list[str]:
    """FKs between tenant-owned tables must include user_id (composite), so the database
    rejects a child that points at another tenant's parent (ADR-017)."""
    problems = []
    for constraint in table.constraints:
        if not isinstance(constraint, ForeignKeyConstraint):
            continue
        if constraint.referred_table.name not in tenant_tables:
            continue
        local = {c.name for c in constraint.columns}
        remote = {e.column.name for e in constraint.elements}
        if TENANT_COLUMN not in local or TENANT_COLUMN not in remote:
            problems.append(
                f"{table.name}: FK to {constraint.referred_table.name} must be composite "
                f"(…, {TENANT_COLUMN}) -> (…, {TENANT_COLUMN})"
            )
    return problems


def test_every_table_is_tenant_owned_or_explicitly_exempt() -> None:
    classes = _mapped_classes()
    tenant_tables = {n for n, t in Base.metadata.tables.items() if n not in TENANT_EXEMPT}
    problems = []
    for name, table in Base.metadata.tables.items():
        if name in TENANT_EXEMPT:
            continue
        if TENANT_COLUMN not in table.c:
            problems.append(
                f"{name}: no {TENANT_COLUMN}. Use TenantOwned, or add it to TENANT_EXEMPT "
                "with a reason (ADR-017)."
            )
            continue
        problems += _tenant_problems(table, classes.get(name))
        problems += _cross_tenant_fk_problems(table, tenant_tables)

    assert problems == []


def test_exemption_list_has_no_stale_entries() -> None:
    assert set(TENANT_EXEMPT) <= set(Base.metadata.tables)


def test_at_least_one_tenant_owned_table_is_checked() -> None:
    assert any(issubclass(cls, TenantOwned) for cls in _mapped_classes().values())
