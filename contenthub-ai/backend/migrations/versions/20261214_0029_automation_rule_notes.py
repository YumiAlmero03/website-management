"""Add editable notes to automation rules."""

import sqlalchemy as sa
from alembic import op

revision = "20261214_0029"
down_revision = "20261214_0028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "automation_rules",
        sa.Column("notes", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("automation_rules", "notes")
