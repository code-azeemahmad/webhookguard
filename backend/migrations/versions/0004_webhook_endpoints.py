"""webhook_endpoints: capture tokens and delivery destinations (T013, ADR-018).

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-08 20:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "webhook_endpoints",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("capture_token_hash", sa.LargeBinary(length=32), nullable=False),
        sa.Column("capture_token_prefix", sa.String(length=16), nullable=False),
        sa.Column("destination_url", sa.String(length=2048), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False),
        sa.Column("paused_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "octet_length(capture_token_hash) = 32",
            name=op.f("ck_webhook_endpoints_token_hash_sha256"),
        ),
        sa.CheckConstraint(
            "length(btrim(name)) > 0", name=op.f("ck_webhook_endpoints_name_not_empty")
        ),
        sa.CheckConstraint(
            "destination_url LIKE 'https://%'",
            name=op.f("ck_webhook_endpoints_destination_https"),
        ),
        sa.CheckConstraint(
            "max_attempts BETWEEN 1 AND 20", name=op.f("ck_webhook_endpoints_max_attempts_range")
        ),
        sa.CheckConstraint(
            "timeout_seconds BETWEEN 1 AND 30", name=op.f("ck_webhook_endpoints_timeout_range")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_webhook_endpoints_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_webhook_endpoints")),
        sa.UniqueConstraint(
            "capture_token_hash", name=op.f("uq_webhook_endpoints_capture_token_hash")
        ),
        sa.UniqueConstraint("id", "user_id", name=op.f("uq_webhook_endpoints_id_user_id")),
    )
    op.create_index(
        op.f("ix_webhook_endpoints_user_id"), "webhook_endpoints", ["user_id"], unique=False
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f("ix_webhook_endpoints_user_id"), table_name="webhook_endpoints")
    op.drop_table("webhook_endpoints")
