"""Index that holds everything the figures are counted from (T056, ADR-053).

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-27 20:00:00.000000

It replaces the index on the same two columns. The table is locked while it is scanned, for reading
too, so captures and deliveries wait. That is fine while the table is small; on a large one,
create it CONCURRENTLY outside a transaction instead.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0020"
down_revision: str | Sequence[str] | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "webhook_events"
KEY = ["user_id", "received_at"]
NEW = "ix_webhook_events_figures"
OLD = "ix_webhook_events_user_id_received_at"
INCLUDED = ["endpoint_id", "status", "delivered_at", "current_generation", "attempt_count"]
# Dropping an index needs this lock. Asking for it only after the build would deadlock with a
# worker that has read an event and waits to update it.
LOCK = f"LOCK TABLE {TABLE} IN ACCESS EXCLUSIVE MODE"


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(LOCK)
    op.create_index(NEW, TABLE, KEY, postgresql_include=INCLUDED)
    op.drop_index(OLD, table_name=TABLE)


def downgrade() -> None:
    """Downgrade schema."""
    op.execute(LOCK)
    op.create_index(OLD, TABLE, KEY)
    op.drop_index(NEW, table_name=TABLE)
