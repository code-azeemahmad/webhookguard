"""Delivery attempts, event outcome columns and outbox clock defaults (T032, ADR-028).

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-26 22:00:00.000000

No event can be ``delivered`` before this revision, because nothing was sent, so the new CHECK
holds for existing rows. The outbox defaults let the sweeper's role insert records without
choosing their times.

The downgrade refuses to run once attempts exist, rather than drop delivery history.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0011"
down_revision: str | Sequence[str] | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DELIVERED_CHECK = "ck_webhook_events_delivered_at_iff_delivered"
OUTBOX_CLOCK_COLUMNS = ("created_at", "available_at")


def upgrade() -> None:
    """Upgrade schema."""
    timestamp = sa.DateTime(timezone=True)
    op.create_table(
        "delivery_attempts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("http_status_code", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("response_headers", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("response_body_excerpt", sa.Text(), nullable=True),
        sa.Column("error_type", sa.String(length=32), nullable=True),
        sa.Column("started_at", timestamp, nullable=False),
        sa.Column("completed_at", timestamp, nullable=True),
        sa.CheckConstraint(
            "status IN ('started', 'succeeded', 'failed', 'lost', 'not_sent')",
            name=op.f("ck_delivery_attempts_status_known"),
        ),
        sa.CheckConstraint(
            "generation >= 1 AND attempt_number >= 1",
            name=op.f("ck_delivery_attempts_numbers_positive"),
        ),
        sa.CheckConstraint(
            "(status = 'started') = (completed_at IS NULL)",
            name=op.f("ck_delivery_attempts_completed_unless_started"),
        ),
        sa.CheckConstraint(
            "length(response_body_excerpt) <= 4096",
            name=op.f("ck_delivery_attempts_excerpt_length"),
        ),
        sa.ForeignKeyConstraint(
            ["event_id", "user_id"],
            ["webhook_events.id", "webhook_events.user_id"],
            name=op.f("fk_delivery_attempts_event_id_webhook_events"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_delivery_attempts_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_delivery_attempts")),
        sa.UniqueConstraint(
            "event_id",
            "generation",
            "attempt_number",
            name=op.f("uq_delivery_attempts_event_id_generation_attempt_number"),
        ),
    )
    op.create_index(op.f("ix_delivery_attempts_user_id"), "delivery_attempts", ["user_id"])

    op.add_column("webhook_events", sa.Column("delivered_at", timestamp, nullable=True))
    op.add_column("webhook_events", sa.Column("last_error", sa.String(length=32), nullable=True))
    op.create_check_constraint(
        op.f(DELIVERED_CHECK),
        "webhook_events",
        "(status = 'delivered') = (delivered_at IS NOT NULL)",
    )
    for column in OUTBOX_CLOCK_COLUMNS:
        op.alter_column("outbox", column, server_default=sa.text("statement_timestamp()"))


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("LOCK TABLE delivery_attempts IN ACCESS EXCLUSIVE MODE")
    op.execute(
        """
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM delivery_attempts) THEN
                RAISE EXCEPTION 'delivery_attempts holds delivery history; refusing to downgrade';
            END IF;
        END $$
        """
    )
    for column in OUTBOX_CLOCK_COLUMNS:
        op.alter_column("outbox", column, server_default=None)
    op.drop_constraint(op.f(DELIVERED_CHECK), "webhook_events", type_="check")
    op.drop_column("webhook_events", "last_error")
    op.drop_column("webhook_events", "delivered_at")
    op.drop_table("delivery_attempts")
