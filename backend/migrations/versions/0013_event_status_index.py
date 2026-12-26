"""Index for listing events by status (T037, ADR-032).

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-26 23:45:00.000000

Without it, a status that few events have makes PostgreSQL read the whole table. Creating it
blocks writes to the table, and so captures, while the table is scanned, which is fine while it
is small; on a large one, create it CONCURRENTLY outside a transaction instead.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0013"
down_revision: str | Sequence[str] | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEX = "ix_webhook_events_user_id_status_received_at"


def upgrade() -> None:
    """Upgrade schema."""
    op.create_index(INDEX, "webhook_events", ["user_id", "status", "received_at"])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(INDEX, table_name="webhook_events")
