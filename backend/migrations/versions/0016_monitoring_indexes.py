"""Indexes for the monitor: recent attempts, and dead events (T060, ADR-042).

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-27 10:00:00.000000

Without them, the monitor would read both tables in full every 15 seconds. Creating them blocks
writes to the tables, and so captures and deliveries, while they are scanned, which is fine while
they are small; on large ones, create them CONCURRENTLY outside a transaction instead.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0016"
down_revision: str | Sequence[str] | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ATTEMPTS = "ix_delivery_attempts_completed_at"
DEAD = "ix_webhook_events_dead"


def upgrade() -> None:
    """Upgrade schema."""
    op.create_index(
        ATTEMPTS,
        "delivery_attempts",
        ["completed_at"],
        postgresql_where=sa.text("completed_at IS NOT NULL"),
    )
    op.create_index(DEAD, "webhook_events", ["id"], postgresql_where=sa.text("status = 'dead'"))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(DEAD, table_name="webhook_events")
    op.drop_index(ATTEMPTS, table_name="delivery_attempts")
