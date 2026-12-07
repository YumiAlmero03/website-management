"""Add ai_instructions column to mediums table."""

import sqlalchemy as sa
from alembic import op

revision = "20261203_0016"
down_revision = "20261203_0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("mediums", sa.Column("ai_instructions", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("mediums", "ai_instructions")
