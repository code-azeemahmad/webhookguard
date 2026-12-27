"""Functions that delete old audit records and ended sessions (ADR-051, T015).

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-27 20:00:00.000000

They run with the rights of the schema owner. The sweeper may call them but not delete from the
tables, so that a compromised process can neither erase recent audit records nor end sessions
that are in use. The periods are therefore fixed here, not passed in.

Creating the indexes blocks writes to both tables, and so logins, for a moment.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0018"
down_revision: str | Sequence[str] | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Function, table, column with the time, how long after it a row is deleted.
FUNCTIONS = (
    ("delete_old_audit_logs", "audit_logs", "created_at", "1 year"),
    ("delete_ended_sessions", "user_sessions", "expires_at", "1 day"),
)


def upgrade() -> None:
    """Upgrade schema."""
    for function, table, column, period in FUNCTIONS:
        op.create_index(f"ix_{table}_{column}", table, [column])
        # Constants only. The caller chooses neither the tables (search_path) nor the length of a
        # day (TimeZone: an invented zone could move the limit into the future).
        op.execute(
            f"""
            CREATE FUNCTION public.{function}(batch integer) RETURNS integer
            LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp SET TimeZone = 'UTC'
            AS $$
                WITH deleted AS (
                    DELETE FROM public.{table} WHERE id IN (
                        SELECT id FROM public.{table}
                        WHERE {column} < statement_timestamp() - interval '{period}'
                        ORDER BY {column} LIMIT batch
                    ) RETURNING 1
                ) SELECT count(*)::integer FROM deleted
            $$
            """  # noqa: S608
        )
        op.execute(f"REVOKE ALL ON FUNCTION public.{function}(integer) FROM PUBLIC")


def downgrade() -> None:
    """Downgrade schema."""
    for function, table, column, _period in reversed(FUNCTIONS):
        op.execute(f"DROP FUNCTION public.{function}(integer)")
        op.drop_index(f"ix_{table}_{column}", table_name=table)
