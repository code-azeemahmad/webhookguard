"""Outbox indexes for the delivery limit per tenant (T044, ADR-029).

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-26 23:30:00.000000

The dispatcher looks up each tenant's waiting and recently sent records on every pass. The
second index grows with the table until published records are purged (T065). Creating them
blocks writes to the outbox while the table is scanned, which is fine while it is small; on a
large one, create them CONCURRENTLY outside a transaction instead.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0012"
down_revision: str | Sequence[str] | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_index(
        "ix_outbox_waiting_by_tenant",
        "outbox",
        ["user_id", "available_at", "id"],
        postgresql_where=sa.text("published_at IS NULL"),
    )
    op.create_index(
        "ix_outbox_published_by_tenant",
        "outbox",
        ["user_id", "published_at"],
        postgresql_where=sa.text("published_at IS NOT NULL"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_outbox_published_by_tenant", table_name="outbox")
    op.drop_index("ix_outbox_waiting_by_tenant", table_name="outbox")
