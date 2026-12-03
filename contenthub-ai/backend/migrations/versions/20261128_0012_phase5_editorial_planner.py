"""Phase 5 SEO research, editorial planning, article authoring, and publishing."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "20261128_0012"
down_revision: str | None = "20261128_0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MYSQL = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}


def upgrade() -> None:
    op.add_column(
        "ai_generation_jobs",
        sa.Column("job_payload_json", sa.JSON(), nullable=True),
    )

    op.create_table(
        "website_editorial_settings",
        sa.Column(
            "website_id",
            sa.BigInteger(),
            sa.ForeignKey("websites.id", name="fk_editorial_settings_website", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("settings_json", sa.JSON(), nullable=False),
        sa.Column(
            "updated_by",
            sa.BigInteger(),
            sa.ForeignKey("users.id", name="fk_editorial_settings_user", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        **MYSQL,
    )

    op.create_table(
        "search_console_query_metrics",
        sa.Column("id", sa.BigInteger(), autoincrement=True, primary_key=True),
        sa.Column(
            "website_id",
            sa.BigInteger(),
            sa.ForeignKey("websites.id", name="fk_gsc_metrics_website", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("metric_date", sa.Date(), nullable=False),
        sa.Column("row_hash", sa.String(64), nullable=False),
        sa.Column("query", sa.String(500), nullable=True),
        sa.Column("page_url", sa.String(1000), nullable=True),
        sa.Column("country", sa.String(8), nullable=True),
        sa.Column("device", sa.String(20), nullable=True),
        sa.Column("clicks", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("impressions", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("ctr", sa.Float(), nullable=False, server_default="0"),
        sa.Column("average_position", sa.Float(), nullable=False, server_default="0"),
        sa.Column("retrieved_at", sa.DateTime(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        sa.UniqueConstraint("website_id", "metric_date", "row_hash", name="uq_gsc_metric_row"),
        **MYSQL,
    )
    op.create_index(
        "ix_gsc_metrics_site_date", "search_console_query_metrics", ["website_id", "metric_date"]
    )
    op.create_index(
        "ix_gsc_metrics_site_query", "search_console_query_metrics", ["website_id", "query"]
    )

    op.create_table(
        "search_console_query_cache",
        sa.Column("id", sa.BigInteger(), autoincrement=True, primary_key=True),
        sa.Column(
            "website_id",
            sa.BigInteger(),
            sa.ForeignKey("websites.id", name="fk_gsc_cache_website", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("range_key", sa.String(32), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("retrieved_at", sa.DateTime(), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("truncated", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        sa.UniqueConstraint("website_id", "range_key", name="uq_gsc_cache_site_range"),
        **MYSQL,
    )

    op.create_table(
        "keyword_opportunities",
        sa.Column("id", sa.BigInteger(), autoincrement=True, primary_key=True),
        sa.Column(
            "website_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "websites.id", name="fk_keyword_opportunities_website", ondelete="CASCADE"
            ),
            nullable=False,
        ),
        sa.Column("keyword", sa.String(500), nullable=False),
        sa.Column("keyword_hash", sa.String(64), nullable=False),
        sa.Column("opportunity_type", sa.String(32), nullable=False),
        sa.Column("target_url", sa.String(1000), nullable=True),
        sa.Column("score", sa.Numeric(5, 2), nullable=False, server_default="0"),
        sa.Column("evidence_json", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="suggested"),
        sa.Column("last_computed_at", sa.DateTime(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        sa.UniqueConstraint("website_id", "keyword_hash", name="uq_keyword_opportunity_hash"),
        **MYSQL,
    )
    op.create_index(
        "ix_keyword_opportunities_site_status", "keyword_opportunities", ["website_id", "status"]
    )
    op.create_index(
        "ix_keyword_opportunities_score", "keyword_opportunities", ["website_id", "score"]
    )

    op.create_table(
        "editorial_plans",
        sa.Column("id", sa.BigInteger(), autoincrement=True, primary_key=True),
        sa.Column(
            "website_id",
            sa.BigInteger(),
            sa.ForeignKey("websites.id", name="fk_editorial_plans_website", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("plan_type", sa.String(24), nullable=False),
        sa.Column("starts_at", sa.DateTime(), nullable=False),
        sa.Column("ends_at", sa.DateTime(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="draft"),
        sa.Column(
            "created_by",
            sa.BigInteger(),
            sa.ForeignKey("users.id", name="fk_editorial_plans_user", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        **MYSQL,
    )
    op.create_index(
        "ix_editorial_plans_site_dates", "editorial_plans", ["website_id", "starts_at", "ends_at"]
    )
    op.create_index("ix_editorial_plans_status", "editorial_plans", ["website_id", "status"])

    op.create_table(
        "editorial_topics",
        sa.Column("id", sa.BigInteger(), autoincrement=True, primary_key=True),
        sa.Column(
            "website_id",
            sa.BigInteger(),
            sa.ForeignKey("websites.id", name="fk_editorial_topics_website", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "plan_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "editorial_plans.id", name="fk_editorial_topics_plan", ondelete="SET NULL"
            ),
            nullable=True,
        ),
        sa.Column(
            "opportunity_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "keyword_opportunities.id",
                name="fk_editorial_topics_opportunity",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("topic_hash", sa.String(64), nullable=False),
        sa.Column("focus_keyphrase", sa.String(255), nullable=False, server_default=""),
        sa.Column("secondary_keywords_json", sa.JSON(), nullable=False),
        sa.Column("search_intent", sa.String(24), nullable=False, server_default="unknown"),
        sa.Column("content_category", sa.String(150), nullable=True),
        sa.Column("article_type", sa.String(32), nullable=False, server_default="article"),
        sa.Column("brief_json", sa.JSON(), nullable=True),
        sa.Column("target_publish_at", sa.DateTime(), nullable=True),
        sa.Column("priority", sa.String(16), nullable=False, server_default="normal"),
        sa.Column("target_platform", sa.String(24), nullable=False, server_default="manual"),
        sa.Column("target_url", sa.String(1000), nullable=True),
        sa.Column("estimated_word_count", sa.Integer(), nullable=False, server_default="1200"),
        sa.Column("author_name", sa.String(150), nullable=True),
        sa.Column("status", sa.String(24), nullable=False, server_default="idea"),
        sa.Column(
            "created_by",
            sa.BigInteger(),
            sa.ForeignKey("users.id", name="fk_editorial_topics_user", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        sa.UniqueConstraint("website_id", "topic_hash", name="uq_editorial_topics_hash"),
        **MYSQL,
    )
    op.create_index("ix_editorial_topics_plan_status", "editorial_topics", ["plan_id", "status"])
    op.create_index(
        "ix_editorial_topics_site_publish", "editorial_topics", ["website_id", "target_publish_at"]
    )

    long_text = mysql.LONGTEXT()
    op.create_table(
        "editorial_articles",
        sa.Column("id", sa.BigInteger(), autoincrement=True, primary_key=True),
        sa.Column(
            "website_id",
            sa.BigInteger(),
            sa.ForeignKey("websites.id", name="fk_editorial_articles_website", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "topic_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "editorial_topics.id", name="fk_editorial_articles_topic", ondelete="RESTRICT"
            ),
            nullable=False,
        ),
        sa.Column(
            "featured_media_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "media_assets.id", name="fk_editorial_articles_media", ondelete="SET NULL"
            ),
            nullable=True,
        ),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("slug", sa.String(255), nullable=False, server_default=""),
        sa.Column("focus_keyphrase", sa.String(255), nullable=False, server_default=""),
        sa.Column("secondary_keywords_json", sa.JSON(), nullable=False),
        sa.Column("seo_title", sa.String(255), nullable=False, server_default=""),
        sa.Column("meta_description", sa.String(500), nullable=False, server_default=""),
        sa.Column("body_html", long_text, nullable=False),
        sa.Column("body_markdown", long_text, nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="draft"),
        sa.Column(
            "created_by",
            sa.BigInteger(),
            sa.ForeignKey("users.id", name="fk_editorial_articles_user", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        sa.UniqueConstraint("topic_id", name="uq_editorial_articles_topic"),
        **MYSQL,
    )
    op.create_index(
        "ix_editorial_articles_site_status", "editorial_articles", ["website_id", "status"]
    )

    op.create_table(
        "editorial_article_revisions",
        sa.Column("id", sa.BigInteger(), autoincrement=True, primary_key=True),
        sa.Column(
            "article_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "editorial_articles.id",
                name="fk_editorial_article_revisions_article",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("revision_number", sa.Integer(), nullable=False),
        sa.Column("content_json", sa.JSON(), nullable=False),
        sa.Column("change_note", sa.String(500), nullable=True),
        sa.Column(
            "changed_by",
            sa.BigInteger(),
            sa.ForeignKey(
                "users.id", name="fk_editorial_article_revisions_user", ondelete="SET NULL"
            ),
            nullable=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        sa.UniqueConstraint("article_id", "revision_number", name="uq_editorial_article_revision"),
        **MYSQL,
    )
    op.create_index(
        "ix_editorial_article_revisions_article", "editorial_article_revisions", ["article_id"]
    )

    op.create_table(
        "editorial_article_sources",
        sa.Column("id", sa.BigInteger(), autoincrement=True, primary_key=True),
        sa.Column(
            "article_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "editorial_articles.id",
                name="fk_editorial_article_sources_article",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("source_hash", sa.String(64), nullable=False),
        sa.Column("source_url", sa.String(2048), nullable=True),
        sa.Column("title", sa.String(500), nullable=False, server_default=""),
        sa.Column("publisher", sa.String(255), nullable=True),
        sa.Column("retrieved_at", sa.DateTime(), nullable=True),
        sa.Column("published_at", sa.DateTime(), nullable=True),
        sa.Column("extracted_text", long_text, nullable=False),
        sa.Column("reference_notes", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        sa.UniqueConstraint("article_id", "source_hash", name="uq_editorial_article_source"),
        **MYSQL,
    )
    op.create_index(
        "ix_editorial_article_sources_article", "editorial_article_sources", ["article_id"]
    )

    op.create_table(
        "editorial_article_links",
        sa.Column("id", sa.BigInteger(), autoincrement=True, primary_key=True),
        sa.Column(
            "article_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "editorial_articles.id",
                name="fk_editorial_article_links_article",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column(
            "target_website_content_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "website_contents.id",
                name="fk_editorial_article_links_content",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.Column("target_url", sa.String(1000), nullable=False),
        sa.Column("anchor_text", sa.String(255), nullable=False),
        sa.Column("link_type", sa.String(24), nullable=False, server_default="internal"),
        sa.Column("rel_attribute", sa.String(80), nullable=True),
        sa.Column("status", sa.String(24), nullable=False, server_default="suggested"),
        sa.Column("evidence_json", sa.JSON(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        **MYSQL,
    )
    op.create_index("ix_editorial_article_links_article", "editorial_article_links", ["article_id"])
    op.create_index(
        "ix_editorial_article_links_target",
        "editorial_article_links",
        ["target_website_content_id"],
    )

    op.create_table(
        "article_publishing_profiles",
        sa.Column("id", sa.BigInteger(), autoincrement=True, primary_key=True),
        sa.Column(
            "website_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "websites.id", name="fk_article_publishing_profiles_website", ondelete="CASCADE"
            ),
            nullable=False,
        ),
        sa.Column("platform", sa.String(24), nullable=False),
        sa.Column("name", sa.String(150), nullable=False),
        sa.Column("destination_url", sa.String(1000), nullable=True),
        sa.Column("api_url", sa.String(1000), nullable=True),
        sa.Column("account_id", sa.String(255), nullable=True),
        sa.Column("encrypted_credentials", sa.Text(), nullable=True),
        sa.Column("settings_json", sa.JSON(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("connection_status", sa.String(24), nullable=False, server_default="not_tested"),
        sa.Column("last_verified_at", sa.DateTime(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        sa.UniqueConstraint("website_id", "platform", "name", name="uq_article_publishing_profile"),
        **MYSQL,
    )
    op.create_index(
        "ix_article_publishing_profiles_site",
        "article_publishing_profiles",
        ["website_id", "enabled"],
    )

    op.create_table(
        "article_publication_jobs",
        sa.Column("id", sa.BigInteger(), autoincrement=True, primary_key=True),
        sa.Column(
            "article_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "editorial_articles.id",
                name="fk_article_publication_jobs_article",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column(
            "profile_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "article_publishing_profiles.id",
                name="fk_article_publication_jobs_profile",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column("idempotency_key", sa.String(160), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="queued"),
        sa.Column("requested_status", sa.String(24), nullable=False, server_default="draft"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("available_at", sa.DateTime(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("error_message", sa.String(500), nullable=True),
        sa.Column("result_json", sa.JSON(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        sa.UniqueConstraint("idempotency_key", name="uq_article_publication_job_idempotency"),
        **MYSQL,
    )
    op.create_index(
        "ix_article_publication_jobs_claim",
        "article_publication_jobs",
        ["status", "available_at", "id"],
    )

    op.create_table(
        "article_publication_records",
        sa.Column("id", sa.BigInteger(), autoincrement=True, primary_key=True),
        sa.Column(
            "article_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "editorial_articles.id",
                name="fk_article_publication_records_article",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column(
            "profile_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "article_publishing_profiles.id",
                name="fk_article_publication_records_profile",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.Column(
            "job_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "article_publication_jobs.id",
                name="fk_article_publication_records_job",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.Column("idempotency_key", sa.String(160), nullable=False),
        sa.Column("platform", sa.String(24), nullable=False),
        sa.Column("external_id", sa.String(255), nullable=True),
        sa.Column("published_url", sa.String(2048), nullable=True),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("api_verified", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "administrator_reported", sa.Boolean(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column("published_at", sa.DateTime(), nullable=True),
        sa.Column("response_json", sa.JSON(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        sa.UniqueConstraint("idempotency_key", name="uq_article_publication_record_idempotency"),
        **MYSQL,
    )
    op.create_index(
        "ix_article_publication_records_article",
        "article_publication_records",
        ["article_id", "published_at"],
    )
    op.create_index(
        "ix_article_publication_records_profile_external",
        "article_publication_records",
        ["profile_id", "external_id"],
    )


def downgrade() -> None:
    op.drop_table("article_publication_records")
    op.drop_table("article_publication_jobs")
    op.drop_table("article_publishing_profiles")
    op.drop_table("editorial_article_links")
    op.drop_table("editorial_article_sources")
    op.drop_table("editorial_article_revisions")
    op.drop_table("editorial_articles")
    op.drop_table("editorial_topics")
    op.drop_table("editorial_plans")
    op.drop_table("keyword_opportunities")
    op.drop_table("search_console_query_metrics")
    op.drop_table("search_console_query_cache")
    op.drop_table("website_editorial_settings")
    op.drop_column("ai_generation_jobs", "job_payload_json")
