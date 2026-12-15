"""Add website blog settings, weeks, and keyword and publication slot reservations."""

import sqlalchemy as sa
from alembic import op

revision = "20261214_0027"
down_revision = "20261212_0026"
branch_labels = None
depends_on = None

MYSQL_OPTIONS = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_unicode_ci",
}


def _timestamps() -> tuple[sa.Column, sa.Column]:
    return (
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
    )


def upgrade() -> None:
    op.add_column("automation_jobs", sa.Column("parameters", sa.JSON(), nullable=True))
    op.create_table(
        "website_blog_generation_settings",
        sa.Column("website_id", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("posts", sa.Integer(), nullable=False),
        sa.Column("frequency", sa.String(16), nullable=False),
        sa.Column("publication_time", sa.Time(), nullable=False),
        sa.Column("automatic_generation_enabled", sa.Boolean(), nullable=False),
        sa.Column("generation_day", sa.Integer(), nullable=False),
        sa.Column("generation_time", sa.Time(), nullable=False),
        sa.Column("publishing_profile_id", sa.BigInteger()),
        sa.Column("article_language", sa.String(64), nullable=False),
        sa.Column("writing_instructions", sa.Text(), nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["website_id"], ["websites.id"], name="fk_blog_settings_website", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["publishing_profile_id"], ["article_publishing_profiles.id"],
            name="fk_blog_settings_profile", ondelete="SET NULL",
        ),
        **MYSQL_OPTIONS,
    )
    op.create_table(
        "website_blog_weeks",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("website_id", sa.BigInteger(), nullable=False),
        sa.Column("week_start", sa.Date(), nullable=False),
        sa.Column("editorial_plan_id", sa.BigInteger(), nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["website_id"], ["websites.id"], name="fk_blog_week_website", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["editorial_plan_id"], ["editorial_plans.id"],
            name="fk_blog_week_editorial_plan", ondelete="CASCADE",
        ),
        sa.UniqueConstraint("website_id", "week_start", name="uq_website_blog_week"),
        **MYSQL_OPTIONS,
    )
    op.create_table(
        "website_blog_slots",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("website_id", sa.BigInteger(), nullable=False),
        sa.Column("week_id", sa.BigInteger(), nullable=False),
        sa.Column("topic_id", sa.BigInteger(), nullable=False),
        sa.Column("article_id", sa.BigInteger()),
        sa.Column("approved_revision_id", sa.BigInteger()),
        sa.Column("publication_job_id", sa.BigInteger()),
        sa.Column("planned_at", sa.DateTime(), nullable=False),
        sa.Column("scheduled_at", sa.DateTime()),
        sa.Column("actual_published_at", sa.DateTime()),
        sa.Column("keyword", sa.String(255), nullable=False),
        sa.Column("intent", sa.String(24), nullable=False),
        sa.Column("active_keyword_hash", sa.String(64)),
        sa.Column("active_slot_key", sa.String(32)),
        sa.Column("reservation_status", sa.String(24), nullable=False),
        sa.Column("error_message", sa.String(500)),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["website_id"], ["websites.id"], name="fk_blog_slot_website", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["week_id"], ["website_blog_weeks.id"], name="fk_blog_slot_week", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["topic_id"], ["editorial_topics.id"], name="fk_blog_slot_topic", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["article_id"], ["editorial_articles.id"], name="fk_blog_slot_article",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["approved_revision_id"], ["editorial_article_revisions.id"],
            name="fk_blog_slot_revision", ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["publication_job_id"], ["article_publication_jobs.id"], name="fk_blog_slot_job",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint("website_id", "active_keyword_hash", name="uq_blog_slot_keyword"),
        sa.UniqueConstraint("website_id", "active_slot_key", name="uq_blog_slot_time"),
        sa.UniqueConstraint("article_id", name="uq_blog_slot_article"),
        sa.UniqueConstraint("topic_id", name="uq_blog_slot_topic"),
        **MYSQL_OPTIONS,
    )
    op.create_index("ix_blog_slots_week_time", "website_blog_slots", ["week_id", "planned_at"])
    op.create_index("ix_blog_slots_website_time", "website_blog_slots", ["website_id", "planned_at"])


def downgrade() -> None:
    op.drop_table("website_blog_slots")
    op.drop_table("website_blog_weeks")
    op.drop_table("website_blog_generation_settings")
    op.drop_column("automation_jobs", "parameters")
