"""Dedupe settings on endpoints, dedupe keys on events (T022, ADR-022).

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-09 14:00:00.000000

Existing rows are backfilled through temporary server defaults (endpoints: no dedupe;
events: dedupe disabled), which are then dropped: the application always sets both.
The unique index is built without CONCURRENTLY: webhook_events is new in this release.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0007"
down_revision: str | Sequence[str] | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "webhook_endpoints",
        sa.Column("dedupe_strategy", sa.String(length=16), nullable=False, server_default="none"),
    )
    op.add_column(
        "webhook_endpoints", sa.Column("dedupe_header", sa.String(length=64), nullable=True)
    )
    op.alter_column("webhook_endpoints", "dedupe_strategy", server_default=None)
    op.create_check_constraint(
        op.f("ck_webhook_endpoints_dedupe_strategy_known"),
        "webhook_endpoints",
        "dedupe_strategy IN ('none', 'stripe', 'github', 'shopify', 'header')",
    )
    op.create_check_constraint(
        op.f("ck_webhook_endpoints_dedupe_header_iff_header_strategy"),
        "webhook_endpoints",
        "(dedupe_strategy = 'header') = (dedupe_header IS NOT NULL)",
    )

    op.add_column("webhook_events", sa.Column("dedupe_key", sa.Text(), nullable=True))
    op.add_column(
        "webhook_events",
        sa.Column(
            "dedupe_outcome", sa.String(length=16), nullable=False, server_default="disabled"
        ),
    )
    op.alter_column("webhook_events", "dedupe_outcome", server_default=None)
    op.create_check_constraint(
        op.f("ck_webhook_events_dedupe_outcome_known"),
        "webhook_events",
        "dedupe_outcome IN ('disabled', 'keyed', 'missing')",
    )
    op.create_check_constraint(
        op.f("ck_webhook_events_dedupe_key_iff_keyed"),
        "webhook_events",
        "(dedupe_outcome = 'keyed') = (dedupe_key IS NOT NULL)",
    )
    op.create_check_constraint(
        op.f("ck_webhook_events_dedupe_key_length"),
        "webhook_events",
        "length(dedupe_key) <= 512",
    )
    op.create_index(
        "uq_webhook_events_endpoint_id_dedupe_key",
        "webhook_events",
        ["endpoint_id", "dedupe_key"],
        unique=True,
        postgresql_where="dedupe_key IS NOT NULL",
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(
        "uq_webhook_events_endpoint_id_dedupe_key",
        table_name="webhook_events",
        postgresql_where="dedupe_key IS NOT NULL",
    )
    op.drop_constraint(op.f("ck_webhook_events_dedupe_key_length"), "webhook_events")
    op.drop_constraint(op.f("ck_webhook_events_dedupe_key_iff_keyed"), "webhook_events")
    op.drop_constraint(op.f("ck_webhook_events_dedupe_outcome_known"), "webhook_events")
    op.drop_column("webhook_events", "dedupe_outcome")
    op.drop_column("webhook_events", "dedupe_key")
    op.drop_constraint(
        op.f("ck_webhook_endpoints_dedupe_header_iff_header_strategy"), "webhook_endpoints"
    )
    op.drop_constraint(op.f("ck_webhook_endpoints_dedupe_strategy_known"), "webhook_endpoints")
    op.drop_column("webhook_endpoints", "dedupe_header")
    op.drop_column("webhook_endpoints", "dedupe_strategy")
