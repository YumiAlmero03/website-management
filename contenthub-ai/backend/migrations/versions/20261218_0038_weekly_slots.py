"""Persist weekly batches on existing publication reservations."""

import sqlalchemy as sa
from alembic import op

revision = "20261218_0038"
down_revision = "20261216_0037"
branch_labels = None
depends_on = None

TABLE = "medium_publication_reservations"
COLUMNS = {
    "social_profile_id": sa.BigInteger(),
    "weekly_plan_id": sa.BigInteger(),
    "generation_job_id": sa.BigInteger(),
    "social_post_id": sa.BigInteger(),
    "source_item_id": sa.BigInteger(),
    "generation_state": sa.String(32),
    "generation_error": sa.String(512),
    "caption_hash": sa.String(64),
    "account_key": sa.String(64),
}


def upgrade() -> None:
    op.create_table(
        "weekly_plans",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("starts_at", sa.DateTime(), nullable=False),
        sa.Column("ends_at", sa.DateTime(), nullable=False),
        sa.Column("scope", sa.BigInteger(), nullable=False),
        sa.Column("editorial_job_id", sa.BigInteger()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("starts_at", "ends_at", "scope", name="uq_weekly_window_scope"),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
    )
    for name, kind in COLUMNS.items():
        op.add_column(TABLE, sa.Column(name, kind, nullable=True))
    op.create_foreign_key("fk_reservation_week", TABLE, "weekly_plans", ["weekly_plan_id"], ["id"])
    op.create_index("ix_reservation_profile_time", TABLE, ["social_profile_id", "scheduled_at"])
    op.create_index("ix_reservation_week", TABLE, ["weekly_plan_id", "generation_job_id"])
    for prefix, join in (
        ("weekly_social:", "s.dedupe_key = SUBSTRING(r.idempotency_key,15)"),
        (
            "social:",
            "s.id = CASE WHEN r.idempotency_key REGEXP '^social:[0-9]{1,19}:' "
            "THEN CAST(SUBSTRING_INDEX(SUBSTRING(r.idempotency_key,8),':',1) AS UNSIGNED) END",
        ),
    ):
        op.execute(f"""
            UPDATE {TABLE} r JOIN social_posts s ON {join} AND s.website_id = r.website_id
            SET r.social_profile_id=s.social_profile_id, r.social_post_id=s.id
            WHERE r.idempotency_key LIKE '{prefix}%'
        """)


def downgrade() -> None:
    op.drop_constraint("fk_reservation_week", TABLE, type_="foreignkey")
    op.drop_index("ix_reservation_week", table_name=TABLE)
    op.drop_index("ix_reservation_profile_time", table_name=TABLE)
    for name in COLUMNS:
        op.drop_column(TABLE, name)
    op.drop_table("weekly_plans")
