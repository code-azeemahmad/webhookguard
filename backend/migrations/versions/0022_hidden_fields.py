"""Names of fields that an endpoint's owner wants hidden (T049, ADR-057).

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-27 23:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0022"
down_revision: str | Sequence[str] | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "webhook_endpoints",
        sa.Column(
            "hidden_fields",
            postgresql.ARRAY(sa.String(length=100)),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
    )
    op.create_check_constraint(
        op.f("ck_webhook_endpoints_hidden_fields_limit"),
        "webhook_endpoints",
        "cardinality(hidden_fields) <= 50",
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f("ck_webhook_endpoints_hidden_fields_limit"), "webhook_endpoints")
    op.drop_column("webhook_endpoints", "hidden_fields")
