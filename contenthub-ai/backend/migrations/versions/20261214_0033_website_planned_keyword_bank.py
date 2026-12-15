"""Add planned_keyword_bank JSON column to websites for queued content generation keywords."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261214_0033"
down_revision = "20261214_0032"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("websites", sa.Column("planned_keyword_bank", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("websites", "planned_keyword_bank")
