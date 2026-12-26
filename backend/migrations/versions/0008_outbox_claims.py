"""Outbox claim and backoff columns for the dispatcher (T025, ADR-024).

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-09 18:00:00.000000

available_at is when a record may next be claimed: creation time, then claim time plus the
lease while a dispatcher holds it, or failure time plus backoff after a failed publish.
Existing rows are backfilled with available_at = created_at (one UPDATE; a column default
cannot reference another column). Note: this rewrites the whole table in one transaction,
which is fine while outbox is small.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0008"
down_revision: str | Sequence[str] | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("outbox", sa.Column("available_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE outbox SET available_at = created_at")
    op.alter_column("outbox", "available_at", nullable=False)
    op.add_column("outbox", sa.Column("claim_token", sa.Uuid(), nullable=True))
    op.add_column(
        "outbox",
        sa.Column("publish_attempts", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("outbox", sa.Column("last_publish_error", sa.String(length=100), nullable=True))
    op.create_check_constraint(
        op.f("ck_outbox_publish_attempts_non_negative"), "outbox", "publish_attempts >= 0"
    )
    op.create_check_constraint(
        op.f("ck_outbox_published_not_claimed"),
        "outbox",
        "published_at IS NULL OR claim_token IS NULL",
    )
    op.drop_index("ix_outbox_unpublished_created_at", table_name="outbox")
    op.create_index(
        "ix_outbox_unpublished_available_at",
        "outbox",
        ["available_at", "id"],
        postgresql_where=sa.text("published_at IS NULL"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_outbox_unpublished_available_at", table_name="outbox")
    op.create_index(
        "ix_outbox_unpublished_created_at",
        "outbox",
        ["created_at"],
        postgresql_where=sa.text("published_at IS NULL"),
    )
    op.drop_constraint(op.f("ck_outbox_published_not_claimed"), "outbox", type_="check")
    op.drop_constraint(op.f("ck_outbox_publish_attempts_non_negative"), "outbox", type_="check")
    op.drop_column("outbox", "last_publish_error")
    op.drop_column("outbox", "publish_attempts")
    op.drop_column("outbox", "claim_token")
    op.drop_column("outbox", "available_at")
