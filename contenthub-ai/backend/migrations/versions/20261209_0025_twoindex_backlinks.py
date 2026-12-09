"""Record 2index backlink submissions and job totals."""

import sqlalchemy as sa
from alembic import op

revision = "20261209_0025"
down_revision = "20261209_0024"
branch_labels = None
depends_on = None

RESULTS = "backlink_indexing_results"
JOBS = "backlink_indexing_jobs"
PROJECT_URL_INDEX = "ix_bl_idx_results_twoindex_url"


def upgrade() -> None:
    op.add_column(RESULTS, sa.Column("twoindex_status", sa.String(32), nullable=True))
    op.add_column(RESULTS, sa.Column("twoindex_project_id", sa.BigInteger(), nullable=True))
    op.add_column(RESULTS, sa.Column("twoindex_provider_status", sa.String(64), nullable=True))
    op.add_column(RESULTS, sa.Column("twoindex_last_http_status", sa.Integer(), nullable=True))
    op.add_column(RESULTS, sa.Column("twoindex_last_response", sa.Text(), nullable=True))
    op.add_column(RESULTS, sa.Column("twoindex_retry_after_at", sa.DateTime(), nullable=True))
    op.add_column(RESULTS, sa.Column("twoindex_submitted_at", sa.DateTime(), nullable=True))
    op.create_index(PROJECT_URL_INDEX, RESULTS, ["twoindex_project_id", "referring_url_hash"])
    op.add_column(
        JOBS,
        sa.Column("twoindex_accepted_count", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column(JOBS, "twoindex_accepted_count")
    op.drop_index(PROJECT_URL_INDEX, table_name=RESULTS)
    for column in (
        "twoindex_submitted_at",
        "twoindex_retry_after_at",
        "twoindex_last_response",
        "twoindex_last_http_status",
        "twoindex_provider_status",
        "twoindex_project_id",
        "twoindex_status",
    ):
        op.drop_column(RESULTS, column)
