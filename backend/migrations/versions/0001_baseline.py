"""baseline: empty schema anchoring the migration history (T003).

Feature tables are added by later revisions (users T010, endpoints T013, events T020+).

Revision ID: 0001
Revises:
Create Date: 2026-12-08 09:32:40.410740

"""

from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
