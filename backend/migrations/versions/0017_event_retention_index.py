"""Index for finding webhooks past their retention period (T065, ADR-050).

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-27 18:00:00.000000

Creating it blocks writes to the table, and so captures, while it is scanned, which is fine while
the table is small; on a large one, create it CONCURRENTLY outside a transaction instead.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0017"
down_revision: str | Sequence[str] | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEX = "ix_webhook_events_received_at"


def upgrade() -> None:
    """Upgrade schema."""
    op.create_index(INDEX, "webhook_events", ["received_at"])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(INDEX, table_name="webhook_events")
