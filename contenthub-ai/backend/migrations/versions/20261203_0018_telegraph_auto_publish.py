"""Add auto_publish_enabled column on article_publishing_profiles."""

import sqlalchemy as sa
from alembic import op

revision = "20261203_0018"
down_revision = "20261203_0017"
branch_labels = None
depends_on = None
TABLE = "article_publishing_profiles"
COLUMN = "auto_publish_enabled"


def _column_names() -> set[str] | None:
    if op.get_context().as_sql:
        return None
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    columns = _column_names() or set()
    if COLUMN not in columns:
        op.add_column(
            TABLE,
            sa.Column(COLUMN, sa.Boolean(), nullable=False, server_default=sa.text("0")),
        )


def downgrade() -> None:
    columns = _column_names()
    if columns is None or COLUMN in columns:
        op.drop_column(TABLE, COLUMN)
