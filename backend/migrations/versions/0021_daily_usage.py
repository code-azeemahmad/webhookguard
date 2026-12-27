"""Daily usage of each customer, and limits of their own (T047, ADR-056).

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-27 22:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0021"
down_revision: str | Sequence[str] | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    # First users, which running captures read: a foreign key to it needs a weaker lock.
    # Empty: the default applies.
    op.add_column("users", sa.Column("daily_event_limit", sa.Integer(), nullable=True))
    op.add_column("users", sa.Column("daily_byte_limit", sa.BigInteger(), nullable=True))
    op.create_check_constraint(
        op.f("ck_users_daily_limits_not_negative"),
        "users",
        "daily_event_limit >= 0 AND daily_byte_limit >= 0",
    )
    op.create_table(
        "daily_usage",
        sa.Column("slot", sa.Integer(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("events", sa.Integer(), nullable=False),
        sa.Column("bytes", sa.BigInteger(), nullable=False),
        sa.Column("refused_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.CheckConstraint("events >= 0 AND bytes >= 0", name=op.f("ck_daily_usage_not_negative")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_daily_usage_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_daily_usage")),
        sa.UniqueConstraint("user_id", "slot", name=op.f("uq_daily_usage_user_id_slot")),
    )
    op.create_index(op.f("ix_daily_usage_user_id"), "daily_usage", ["user_id"])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f("ck_users_daily_limits_not_negative"), "users")
    op.drop_column("users", "daily_byte_limit")
    op.drop_column("users", "daily_event_limit")
    op.drop_table("daily_usage")
