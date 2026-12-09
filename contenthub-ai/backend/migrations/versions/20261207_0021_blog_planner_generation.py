"""Store Blog Planner selections, reference evidence, and review issues."""

import sqlalchemy as sa
from alembic import op

revision = "20261207_0021"
down_revision = "20261203_0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("editorial_articles", sa.Column("blog_generation_json", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("editorial_articles", "blog_generation_json")
