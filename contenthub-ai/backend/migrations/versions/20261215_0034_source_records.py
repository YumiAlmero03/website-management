"""Separate source extraction instructions and preserve verified match references."""

import sqlalchemy as sa
from alembic import op

revision = "20261215_0034"
down_revision = "20261214_0033"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("content_sources", sa.Column("record_fetch_instructions", sa.Text()))
    op.add_column("content_sources", sa.Column("last_refresh_counts", sa.JSON()))
    op.add_column("content_source_items", sa.Column("structured_data", sa.JSON()))
    op.add_column("social_posts", sa.Column("match_reference", sa.JSON()))
    op.add_column("medium_manual_tasks", sa.Column("match_reference", sa.JSON()))


def downgrade() -> None:
    op.drop_column("medium_manual_tasks", "match_reference")
    op.drop_column("social_posts", "match_reference")
    op.drop_column("content_source_items", "structured_data")
    op.drop_column("content_sources", "last_refresh_counts")
    op.drop_column("content_sources", "record_fetch_instructions")
