"""Add shared medium accounts, posting reservations and content sources."""

import sqlalchemy as sa
from alembic import op

revision = "20261203_0014"
down_revision = "20261202_0013"
branch_labels = None
depends_on = None

MYSQL = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_unicode_ci",
}


def _timestamps() -> tuple[sa.Column, sa.Column]:
    return (
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
    )


def _create_tables() -> None:
    op.create_table(
        "medium_platforms",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("category", sa.String(length=24), nullable=False),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        *_timestamps(),
        sa.UniqueConstraint("category", "key", name="uq_medium_platform_category_key"),
        **MYSQL,
    )
    op.create_table(
        "mediums",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "platform_id",
            sa.BigInteger(),
            sa.ForeignKey("medium_platforms.id", name="fk_medium_platform", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("account_name", sa.String(length=150), nullable=False),
        sa.Column("profile_url", sa.String(length=2048)),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("is_archived", sa.Boolean(), nullable=False),
        sa.Column("backlink_posts_per_day", sa.Integer()),
        sa.Column("backlink_posts_per_month", sa.Integer()),
        sa.Column("random_posts_per_day", sa.Integer()),
        sa.Column("random_posts_per_month", sa.Integer()),
        *_timestamps(),
        **MYSQL,
    )
    op.create_index(
        "ix_mediums_platform_status", "mediums", ["platform_id", "is_archived", "is_active"]
    )
    op.create_table(
        "website_medium_assignments",
        sa.Column(
            "medium_id",
            sa.BigInteger(),
            sa.ForeignKey("mediums.id", name="fk_medium_assignment_medium", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "website_id",
            sa.BigInteger(),
            sa.ForeignKey("websites.id", name="fk_medium_assignment_website", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("backlink_posts_per_day", sa.Integer()),
        sa.Column("backlink_posts_per_month", sa.Integer()),
        sa.Column("random_posts_per_day", sa.Integer()),
        sa.Column("random_posts_per_month", sa.Integer()),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        **MYSQL,
    )
    op.create_index(
        "ix_website_medium_assignments_website",
        "website_medium_assignments",
        ["website_id", "medium_id"],
    )
    op.create_table(
        "medium_publication_reservations",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "medium_id",
            sa.BigInteger(),
            sa.ForeignKey("mediums.id", name="fk_medium_reservation_medium", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "website_id",
            sa.BigInteger(),
            sa.ForeignKey("websites.id", name="fk_medium_reservation_website", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("post_type", sa.String(length=24), nullable=False),
        sa.Column("scheduled_at", sa.DateTime(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("published_at", sa.DateTime()),
        sa.Column("published_url", sa.String(length=2048)),
        *_timestamps(),
        sa.UniqueConstraint("medium_id", "idempotency_key", name="uq_medium_reservation_key"),
        **MYSQL,
    )
    op.create_index(
        "ix_medium_reservations_slots",
        "medium_publication_reservations",
        ["medium_id", "post_type", "scheduled_at"],
    )
    op.create_index(
        "ix_medium_reservations_website",
        "medium_publication_reservations",
        ["website_id", "scheduled_at"],
    )
    op.create_table(
        "medium_manual_tasks",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "reservation_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "medium_publication_reservations.id",
                name="fk_medium_task_reservation",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column("caption", sa.Text(), nullable=False),
        sa.Column("target_url", sa.String(length=2048)),
        sa.Column("media_urls", sa.JSON(), nullable=False),
        sa.Column("instructions", sa.Text(), nullable=False),
        sa.Column("completed_at", sa.DateTime()),
        *_timestamps(),
        sa.UniqueConstraint("reservation_id", name="uq_medium_manual_task_reservation"),
        **MYSQL,
    )
    op.create_table(
        "content_sources",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("source_type", sa.String(length=32), nullable=False),
        sa.Column("source_url", sa.String(length=2048)),
        sa.Column("usage_modes", sa.JSON(), nullable=False),
        sa.Column("instructions", sa.Text()),
        sa.Column("platform_instructions", sa.JSON(), nullable=False),
        sa.Column(
            "refresh_interval_minutes", sa.Integer(), nullable=False, server_default=sa.text("1440")
        ),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("archived_at", sa.DateTime()),
        sa.Column("last_checked_at", sa.DateTime()),
        sa.Column("last_success_at", sa.DateTime()),
        sa.Column("retry_after_at", sa.DateTime()),
        sa.Column(
            "retrieval_status", sa.String(length=32), nullable=False, server_default="not_checked"
        ),
        sa.Column("retrieval_message", sa.String(length=600)),
        sa.Column("etag", sa.String(length=400)),
        sa.Column("last_modified", sa.String(length=120)),
        *_timestamps(),
        **MYSQL,
    )
    op.create_index(
        "ix_content_sources_refresh",
        "content_sources",
        ["is_active", "archived_at", "last_checked_at"],
    )
    op.create_table(
        "content_source_website_assignments",
        sa.Column(
            "source_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "content_sources.id", name="fk_source_website_source", ondelete="CASCADE"
            ),
            primary_key=True,
        ),
        sa.Column(
            "website_id",
            sa.BigInteger(),
            sa.ForeignKey("websites.id", name="fk_source_website_site", ondelete="RESTRICT"),
            primary_key=True,
        ),
        **MYSQL,
    )
    op.create_index(
        "ix_content_source_website_site",
        "content_source_website_assignments",
        ["website_id", "source_id"],
    )
    op.create_table(
        "content_source_medium_assignments",
        sa.Column(
            "source_id",
            sa.BigInteger(),
            sa.ForeignKey("content_sources.id", name="fk_source_medium_source", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "medium_id",
            sa.BigInteger(),
            sa.ForeignKey("mediums.id", name="fk_source_medium_medium", ondelete="RESTRICT"),
            primary_key=True,
        ),
        **MYSQL,
    )
    op.create_index(
        "ix_content_source_medium_medium",
        "content_source_medium_assignments",
        ["medium_id", "source_id"],
    )
    op.create_table(
        "content_source_items",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "source_id",
            sa.BigInteger(),
            sa.ForeignKey("content_sources.id", name="fk_source_item_source", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("original_id", sa.String(length=255)),
        sa.Column("source_url", sa.String(length=2048), nullable=False),
        sa.Column("identity_hash", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("extracted_text", sa.Text(), nullable=False),
        sa.Column("published_at", sa.DateTime()),
        sa.Column("retrieved_at", sa.DateTime(), nullable=False),
        sa.Column("retrieval_method", sa.String(length=32), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        *_timestamps(),
        sa.UniqueConstraint("source_id", "identity_hash", name="uq_content_source_item_identity"),
        **MYSQL,
    )
    op.create_index(
        "ix_content_source_items_received",
        "content_source_items",
        ["source_id", "retrieved_at", "id"],
    )
    op.create_table(
        "sports_schedule_items",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "source_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "content_sources.id", name="fk_sports_schedule_source", ondelete="RESTRICT"
            ),
            nullable=False,
        ),
        sa.Column("identity_hash", sa.String(length=64), nullable=False),
        sa.Column("original_id", sa.String(length=255), nullable=False),
        sa.Column("source_url", sa.String(length=2048), nullable=False),
        sa.Column("sport", sa.String(length=80), nullable=False),
        sa.Column("league", sa.String(length=100), nullable=False),
        sa.Column("team_a", sa.String(length=200), nullable=False),
        sa.Column("team_b", sa.String(length=200), nullable=False),
        sa.Column("starts_at", sa.DateTime()),
        sa.Column("source_timezone", sa.String(length=64)),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("venue", sa.String(length=255)),
        sa.Column("reported_date", sa.String(length=100)),
        sa.Column("reported_time", sa.String(length=40)),
        *_timestamps(),
        sa.UniqueConstraint("source_id", "identity_hash", name="uq_sports_schedule_item_identity"),
        **MYSQL,
    )
    op.create_index(
        "ix_sports_schedule_source_start", "sports_schedule_items", ["source_id", "starts_at"]
    )


_LINKS = (
    ("social_profiles", "medium_id", "mediums", "fk_social_profile_medium", "RESTRICT", True),
    (
        "article_publishing_profiles",
        "medium_id",
        "mediums",
        "fk_article_publishing_medium",
        "RESTRICT",
        False,
    ),
    (
        "article_publication_records",
        "medium_id",
        "mediums",
        "fk_article_publication_medium",
        "SET NULL",
        True,
    ),
    ("editorial_plans", "medium_id", "mediums", "fk_editorial_plan_medium", "SET NULL", True),
    ("editorial_topics", "medium_id", "mediums", "fk_editorial_topic_medium", "SET NULL", True),
    (
        "editorial_topics",
        "content_source_id",
        "content_sources",
        "fk_editorial_topic_source",
        "SET NULL",
        False,
    ),
    (
        "editorial_topics",
        "source_item_id",
        "content_source_items",
        "fk_editorial_topic_source_item",
        "SET NULL",
        False,
    ),
    (
        "editorial_topics",
        "target_content_id",
        "website_contents",
        "fk_editorial_topic_target",
        "SET NULL",
        False,
    ),
    (
        "editorial_topics",
        "reservation_id",
        "medium_publication_reservations",
        "fk_editorial_topic_slot",
        "SET NULL",
        False,
    ),
)
_PLATFORMS = {
    "editorial": (
        ("wordpress", "WordPress"),
        ("telegraph", "Telegraph"),
        ("blogger", "Blogger"),
        ("hashnode", "Hashnode"),
        ("custom", "Custom"),
    ),
    "social": (
        ("telegram", "Telegram"),
        ("threads", "Threads"),
        ("facebook", "Facebook"),
        ("youtube", "YouTube"),
        ("instagram", "Instagram"),
        ("twitter", "X / Twitter"),
        ("custom", "Custom"),
    ),
    "manual": (
        ("linktree", "Linktree"),
        ("magly", "Magly"),
        ("email", "Email"),
        ("custom", "Custom"),
    ),
}


def _seed_platforms() -> None:
    platforms = sa.table(
        "medium_platforms",
        sa.column("category", sa.String()),
        sa.column("key", sa.String()),
        sa.column("name", sa.String()),
        sa.column("is_active", sa.Boolean()),
    )
    op.bulk_insert(
        platforms,
        [
            {"category": category, "key": key, "name": name, "is_active": True}
            for category, entries in _PLATFORMS.items()
            for key, name in entries
        ],
    )
    op.execute("""
        INSERT IGNORE INTO medium_platforms (category, `key`, name, is_active)
        SELECT DISTINCT 'editorial', platform, platform, 1 FROM article_publishing_profiles
    """)
    op.execute("""
        INSERT IGNORE INTO medium_platforms (category, `key`, name, is_active)
        SELECT CASE WHEN platform_key IN ('email','linktree','magly') THEN 'manual' ELSE 'social' END,
            CASE WHEN platform_key = 'custom_social' THEN 'custom' ELSE platform_key END,
            display_name, 1 FROM platforms
    """)


def _associate_profiles() -> None:
    # IDs are kept in their original tables. Temporary migration columns map each account once.
    for table in ("article_publishing_profiles", "social_profiles"):
        op.add_column("mediums", sa.Column(f"migration_{table}_id", sa.BigInteger()))
    op.execute("""
        INSERT INTO mediums (platform_id, account_name, profile_url, notes, is_active, is_archived,
            migration_article_publishing_profiles_id)
        SELECT platform.id, profile.name, profile.destination_url, '', 1, 0, profile.id
        FROM article_publishing_profiles AS profile
        JOIN medium_platforms AS platform ON platform.category = 'editorial'
            AND platform.`key` = CONVERT(profile.platform USING utf8mb4) COLLATE utf8mb4_unicode_ci
        WHERE profile.medium_id IS NULL
    """)
    op.execute("""
        INSERT INTO mediums (platform_id, account_name, profile_url, notes, is_active, is_archived,
            migration_social_profiles_id)
        SELECT platform.id, profile.profile_name, profile.profile_url, '', profile.is_active, 0, profile.id
        FROM social_profiles AS profile
        JOIN platforms AS legacy_platform ON legacy_platform.id = profile.platform_id
        JOIN medium_platforms AS platform ON platform.`key` =
            CONVERT(CASE WHEN legacy_platform.platform_key = 'custom_social' THEN 'custom'
                ELSE legacy_platform.platform_key END USING utf8mb4) COLLATE utf8mb4_unicode_ci
            AND platform.category = CASE WHEN legacy_platform.platform_key IN ('email','linktree','magly')
            THEN 'manual' ELSE 'social' END
        WHERE profile.medium_id IS NULL
    """)
    for table in ("article_publishing_profiles", "social_profiles"):
        op.execute(f"""
            UPDATE {table} AS profile JOIN mediums AS medium
                ON medium.migration_{table}_id = profile.id
            SET profile.medium_id = medium.id
        """)
        op.execute(f"""
            INSERT INTO website_medium_assignments (medium_id, website_id)
            SELECT profile.medium_id, profile.website_id FROM {table} AS profile
            JOIN mediums AS medium ON medium.migration_{table}_id = profile.id
        """)
        op.drop_column("mediums", f"migration_{table}_id")
    op.execute("""
        UPDATE article_publication_records AS publication JOIN article_publishing_profiles AS profile
            ON profile.id = publication.profile_id SET publication.medium_id = profile.medium_id
    """)


def upgrade() -> None:
    _create_tables()
    for table, column, target, name, ondelete, index in _LINKS:
        op.add_column(table, sa.Column(column, sa.BigInteger()))
        if index:
            op.create_index(f"ix_{table}_{column}", table, [column])
        op.create_foreign_key(name, table, target, [column], ["id"], ondelete=ondelete)
    op.create_unique_constraint(
        "uq_article_publishing_profile_medium",
        "article_publishing_profiles",
        ["medium_id"],
    )
    for table in ("editorial_plans", "editorial_topics"):
        op.add_column(table, sa.Column("post_type", sa.String(24)))
    _seed_platforms()
    _associate_profiles()
    op.execute("""
        INSERT INTO content_sources (name, source_type, source_url, usage_modes,
            platform_instructions, is_active, retrieval_status)
        VALUES
          ('PBA Official Schedule', 'sports_schedule', 'https://www.pba.ph/schedule',
            JSON_ARRAY('extract_schedule','use_reference','generate_ideas'), JSON_OBJECT(), 0, 'not_checked'),
          ('NBA Official Schedule', 'sports_schedule', 'https://www.nba.com/schedule',
            JSON_ARRAY('extract_schedule','use_reference','generate_ideas'), JSON_OBJECT(), 0, 'not_checked')
    """)


def downgrade() -> None:
    for table, column, _target, name, _ondelete, index in reversed(_LINKS):
        op.drop_constraint(name, table, type_="foreignkey")
        if table == "article_publishing_profiles":
            op.drop_constraint("uq_article_publishing_profile_medium", table, type_="unique")
        if index:
            op.drop_index(f"ix_{table}_{column}", table_name=table)
        op.drop_column(table, column)
    for table in ("editorial_plans", "editorial_topics"):
        op.drop_column(table, "post_type")
    for table in (
        "sports_schedule_items",
        "content_source_items",
        "content_source_medium_assignments",
        "content_source_website_assignments",
        "content_sources",
        "medium_manual_tasks",
        "medium_publication_reservations",
        "website_medium_assignments",
        "mediums",
        "medium_platforms",
    ):
        op.drop_table(table)
