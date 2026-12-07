"""Add weekly posting limit columns to mediums and website assignments."""

import sqlalchemy as sa
from alembic import op

revision = "20261203_0015"
down_revision = "20261203_0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("mediums", sa.Column("backlink_posts_per_week", sa.Integer(), nullable=True))
    op.add_column("mediums", sa.Column("random_posts_per_week", sa.Integer(), nullable=True))
    op.add_column(
        "website_medium_assignments",
        sa.Column("backlink_posts_per_week", sa.Integer(), nullable=True),
    )
    op.add_column(
        "website_medium_assignments",
        sa.Column("random_posts_per_week", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("website_medium_assignments", "random_posts_per_week")
    op.drop_column("website_medium_assignments", "backlink_posts_per_week")
    op.drop_column("mediums", "random_posts_per_week")
    op.drop_column("mediums", "backlink_posts_per_week")
