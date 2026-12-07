"""Add simplified Medium posting limits and preserve existing caps."""

import sqlalchemy as sa
from alembic import op

revision = "20261203_0017"
down_revision = "20261203_0016"
branch_labels = None
depends_on = None
TABLE = "mediums"


def _column_names() -> set[str] | None:
    if op.get_context().as_sql:
        return None
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    columns = _column_names() or set()
    for post in ("backlink", "random"):
        count = f"{post}_post_count"
        frequency = f"{post}_post_frequency"
        if count not in columns:
            op.add_column(TABLE, sa.Column(count, sa.Integer(), nullable=True))
        if frequency not in columns:
            op.add_column(TABLE, sa.Column(frequency, sa.String(length=8), nullable=True))
        daily = f"{post}_posts_per_day"
        weekly = f"{post}_posts_per_week"
        monthly = f"{post}_posts_per_month"
        singly_configured = (
            f"(({daily} IS NOT NULL) + ({weekly} IS NOT NULL) + ({monthly} IS NOT NULL)) = 1"
        )
        # Zero is a configured cap. Multiple caps stay in force with a null pair
        # so the administrator can explicitly choose which frequency replaces them.
        op.execute(f"""
            UPDATE {TABLE}
            SET {count} = CASE WHEN {singly_configured}
                    THEN COALESCE({daily}, {weekly}, {monthly}) END,
                {frequency} = CASE WHEN {singly_configured} THEN
                    CASE
                        WHEN {daily} IS NOT NULL THEN 'daily'
                        WHEN {weekly} IS NOT NULL THEN 'weekly'
                        ELSE 'monthly'
                    END
                END
        """)


def downgrade() -> None:
    # Writes keep the original caps synchronized, so they still enforce every
    # configured limit when the new columns are removed.
    columns = _column_names()
    for post in ("random", "backlink"):
        for field in ("frequency", "count"):
            name = f"{post}_post_{field}"
            if columns is None or name in columns:
                op.drop_column(TABLE, name)
