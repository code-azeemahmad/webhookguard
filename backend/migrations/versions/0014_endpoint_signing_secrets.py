"""Encrypted signing secrets of endpoints (T042, ADR-034).

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-26 23:55:00.000000

The downgrade refuses to run while secrets exist: receivers that check signatures would refuse
every later delivery, and the secrets cannot be restored.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0014"
down_revision: str | Sequence[str] | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "endpoint_signing_secrets"


def upgrade() -> None:
    """Upgrade schema."""
    timestamp = sa.DateTime(timezone=True)
    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("endpoint_id", sa.Uuid(), nullable=False),
        sa.Column("key_id", sa.String(length=32), nullable=False),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", timestamp, nullable=False),
        sa.Column("expires_at", timestamp, nullable=True),
        sa.CheckConstraint(
            "octet_length(ciphertext) = 60",
            name=op.f("ck_endpoint_signing_secrets_ciphertext_length"),
        ),
        sa.CheckConstraint(
            "expires_at > created_at",
            name=op.f("ck_endpoint_signing_secrets_expires_after_creation"),
        ),
        sa.ForeignKeyConstraint(
            ["endpoint_id", "user_id"],
            ["webhook_endpoints.id", "webhook_endpoints.user_id"],
            name=op.f("fk_endpoint_signing_secrets_endpoint_id_webhook_endpoints"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_endpoint_signing_secrets_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_endpoint_signing_secrets")),
    )
    op.create_index(op.f("ix_endpoint_signing_secrets_user_id"), TABLE, ["user_id"])
    op.create_index("ix_endpoint_signing_secrets_endpoint_id", TABLE, ["endpoint_id"])
    op.create_index(
        "uq_endpoint_signing_secrets_current",
        TABLE,
        ["endpoint_id"],
        unique=True,
        postgresql_where=sa.text("expires_at IS NULL"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute(f"LOCK TABLE {TABLE} IN ACCESS EXCLUSIVE MODE")
    op.execute(
        f"""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM {TABLE}) THEN
                RAISE EXCEPTION '{TABLE} holds signing secrets; refusing to downgrade';
            END IF;
        END $$
        """  # noqa: S608 - constant table name
    )
    op.drop_table(TABLE)
