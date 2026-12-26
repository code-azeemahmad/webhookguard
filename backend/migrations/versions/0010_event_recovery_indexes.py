"""Partial indexes for finding stalled events (T035, ADR-027).

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-26 18:00:00.000000

They hold only undelivered events, so they stay small however much history the table keeps.
Creating them blocks writes to webhook_events while the table is scanned, which is fine while
it is small; on a large one, create them CONCURRENTLY outside a transaction instead.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# name -> (column, status)
INDEXES = {
    "ix_webhook_events_pending": ("endpoint_id", "pending"),
    "ix_webhook_events_next_attempt_at": ("next_attempt_at", "retry_scheduled"),
    "ix_webhook_events_lease_expires_at": ("lease_expires_at", "processing"),
}


def upgrade() -> None:
    """Upgrade schema."""
    for name, (column, status) in INDEXES.items():
        op.create_index(
            name, "webhook_events", [column], postgresql_where=sa.text(f"status = '{status}'")
        )


def downgrade() -> None:
    """Downgrade schema."""
    for name in INDEXES:
        op.drop_index(name, table_name="webhook_events")
