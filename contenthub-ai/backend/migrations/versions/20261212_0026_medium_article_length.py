"""Add an optional article word-count range to Mediums."""

import sqlalchemy as sa
from alembic import op

revision = "20261212_0026"
down_revision = "20261209_0025"
branch_labels = None
depends_on = None

TABLE = "mediums"
COLUMNS = ("article_min_words", "article_max_words")


def _column_names() -> set[str] | None:
    if op.get_context().as_sql:
        return None
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    columns = _column_names() or set()
    for name in COLUMNS:
        if name not in columns:
            op.add_column(TABLE, sa.Column(name, sa.Integer(), nullable=True))


def downgrade() -> None:
    columns = _column_names()
    for name in reversed(COLUMNS):
        if columns is None or name in columns:
            op.drop_column(TABLE, name)
