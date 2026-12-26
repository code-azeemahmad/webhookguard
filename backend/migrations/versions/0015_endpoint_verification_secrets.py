"""Checking providers' signatures: encrypted secrets, and the result on events (T041, ADR-036).

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-26 23:58:00.000000

The downgrade refuses to run while secrets exist: endpoints that check signatures would accept
every request again, and the secrets cannot be restored.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0015"
down_revision: str | Sequence[str] | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "endpoint_verification_secrets"


def upgrade() -> None:
    """Upgrade schema."""
    timestamp = sa.DateTime(timezone=True)
    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("endpoint_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("key_id", sa.String(length=32), nullable=False),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", timestamp, nullable=False),
        sa.Column("expires_at", timestamp, nullable=True),
        sa.Column("last_rejected_at", timestamp, nullable=True),
        sa.Column("last_rejection_reason", sa.String(length=16), nullable=True),
        sa.CheckConstraint(
            "provider IN ('stripe', 'github', 'shopify')",
            name=op.f("ck_endpoint_verification_secrets_provider_known"),
        ),
        sa.CheckConstraint(
            "octet_length(ciphertext) BETWEEN 44 AND 283",
            name=op.f("ck_endpoint_verification_secrets_ciphertext_length"),
        ),
        sa.CheckConstraint(
            "expires_at > created_at",
            name=op.f("ck_endpoint_verification_secrets_expires_after_creation"),
        ),
        sa.CheckConstraint(
            "(last_rejected_at IS NULL) = (last_rejection_reason IS NULL)",
            name=op.f("ck_endpoint_verification_secrets_rejection_has_reason"),
        ),
        sa.CheckConstraint(
            "last_rejection_reason IN ('missing', 'invalid', 'expired')",
            name=op.f("ck_endpoint_verification_secrets_rejection_reason_known"),
        ),
        sa.ForeignKeyConstraint(
            ["endpoint_id", "user_id"],
            ["webhook_endpoints.id", "webhook_endpoints.user_id"],
            name=op.f("fk_endpoint_verification_secrets_endpoint_id_webhook_endpoints"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_endpoint_verification_secrets_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_endpoint_verification_secrets")),
    )
    op.create_index(op.f("ix_endpoint_verification_secrets_user_id"), TABLE, ["user_id"])
    op.create_index("ix_endpoint_verification_secrets_endpoint_id", TABLE, ["endpoint_id"])
    op.create_index(
        "uq_endpoint_verification_secrets_current",
        TABLE,
        ["endpoint_id"],
        unique=True,
        postgresql_where=sa.text("expires_at IS NULL"),
    )
    # A constant default: no table rewrite, and an API from before this can still insert.
    op.add_column(
        "webhook_events",
        sa.Column("signature_verified", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute(f"LOCK TABLE {TABLE} IN ACCESS EXCLUSIVE MODE")
    op.execute(
        f"""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM {TABLE}) THEN
                RAISE EXCEPTION '{TABLE} holds secrets; refusing to downgrade';
            END IF;
        END $$
        """  # noqa: S608 - constant table name
    )
    op.drop_column("webhook_events", "signature_verified")
    op.drop_table(TABLE)
