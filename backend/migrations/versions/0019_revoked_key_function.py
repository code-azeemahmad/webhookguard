"""Function that deletes API keys a year after they were revoked (ADR-051, T015).

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-27 21:00:00.000000

Works like the functions of 0018. Its index holds revoked keys only.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0019"
down_revision: str | Sequence[str] | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEX = "ix_api_keys_revoked_at"


def upgrade() -> None:
    """Upgrade schema."""
    op.create_index(
        INDEX, "api_keys", ["revoked_at"], postgresql_where=sa.text("revoked_at IS NOT NULL")
    )
    op.execute(
        """
        CREATE FUNCTION public.delete_revoked_keys(batch integer) RETURNS integer
        LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp SET TimeZone = 'UTC'
        AS $$
            WITH deleted AS (
                DELETE FROM public.api_keys WHERE id IN (
                    SELECT id FROM public.api_keys
                    WHERE revoked_at < statement_timestamp() - interval '1 year'
                    ORDER BY revoked_at LIMIT batch
                ) RETURNING 1
            ) SELECT count(*)::integer FROM deleted
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION public.delete_revoked_keys(integer) FROM PUBLIC")


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP FUNCTION public.delete_revoked_keys(integer)")
    op.drop_index(INDEX, table_name="api_keys")
