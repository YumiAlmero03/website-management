"""Store the proposed social source and the decision to start draft generation."""

import sqlalchemy as sa
from alembic import op

revision = "20261222_0040"
down_revision = "20261222_0039"
branch_labels = None
depends_on = None

TABLE = "medium_publication_reservations"


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("social_proposal", sa.JSON(), nullable=True))
    op.add_column(TABLE, sa.Column("generation_approved_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column(TABLE, "generation_approved_at")
    op.drop_column(TABLE, "social_proposal")
