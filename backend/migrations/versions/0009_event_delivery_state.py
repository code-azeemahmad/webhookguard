"""Event delivery state: generation, attempts, schedule and claim columns (T030, ADR-025).

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-26 12:00:00.000000

Existing events are pending, in generation 1, with no attempts (constant defaults: no table
rewrite). Each CHECK scans the table under an exclusive lock, which is fine while the table is
small; on a large one, add them NOT VALID and validate separately.

The downgrade fails, and rolls back, if any event has delivery state the old schema cannot
represent: a status other than ``pending``, a used attempt, or a later generation.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0009"
down_revision: str | Sequence[str] | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUS_CHECK = "ck_webhook_events_status_known"
CHECKS = {
    "ck_webhook_events_generation_positive": "current_generation >= 1",
    "ck_webhook_events_attempt_count_non_negative": "attempt_count >= 0",
    "ck_webhook_events_claim_iff_processing": (
        "(status = 'processing') = (claim_token IS NOT NULL)"
        " AND (status = 'processing') = (lease_expires_at IS NOT NULL)"
    ),
    "ck_webhook_events_next_attempt_iff_scheduled": (
        "(status = 'retry_scheduled') = (next_attempt_at IS NOT NULL)"
    ),
}


def upgrade() -> None:
    """Upgrade schema."""
    for name, default in (("current_generation", "1"), ("attempt_count", "0")):
        op.add_column(
            "webhook_events",
            sa.Column(name, sa.Integer(), nullable=False, server_default=default),
        )
    timestamp = sa.DateTime(timezone=True)
    op.add_column("webhook_events", sa.Column("next_attempt_at", timestamp, nullable=True))
    op.add_column("webhook_events", sa.Column("claim_token", sa.Uuid(), nullable=True))
    op.add_column("webhook_events", sa.Column("lease_expires_at", timestamp, nullable=True))
    op.drop_constraint(op.f(STATUS_CHECK), "webhook_events", type_="check")
    op.create_check_constraint(
        op.f(STATUS_CHECK),
        "webhook_events",
        "status IN ('pending', 'processing', 'retry_scheduled', 'delivered', 'dead', 'cancelled')",
    )
    for name, condition in CHECKS.items():
        op.create_check_constraint(op.f(name), "webhook_events", condition)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f(STATUS_CHECK), "webhook_events", type_="check")
    op.create_check_constraint(op.f(STATUS_CHECK), "webhook_events", "status IN ('pending')")
    # The table is locked by now, so no event can change after this check.
    op.execute(
        """
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM webhook_events
                       WHERE attempt_count <> 0 OR current_generation <> 1) THEN
                RAISE EXCEPTION 'webhook_events holds delivery history; refusing to downgrade';
            END IF;
        END $$
        """
    )
    for name in CHECKS:
        op.drop_constraint(op.f(name), "webhook_events", type_="check")
    for column in (
        "lease_expires_at",
        "claim_token",
        "next_attempt_at",
        "attempt_count",
        "current_generation",
    ):
        op.drop_column("webhook_events", column)
