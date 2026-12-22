from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import MYSQL_TABLE_ARGS, Base, TimestampMixin, ensure_utc

if TYPE_CHECKING:
    from app.models.blog_generation import WebsiteBlogSlot

ARTICLE_LONG_TEXT = Text().with_variant(mysql.LONGTEXT(), "mysql")


def is_blog_planner_topic(topic: Any) -> bool:
    return not any(
        getattr(topic, field, None)
        for field in ("medium_id", "post_type", "content_source_id", "source_item_id")
    )


def is_website_blog_topic(topic: Any) -> bool:
    return (getattr(topic, "brief_json", None) or {}).get("website_blog") is True


def is_medium_topic(topic: Any) -> bool:
    return getattr(topic, "medium_id", None) is not None


def topic_article_scope(topic: Any) -> str:
    return "medium" if is_medium_topic(topic) else "website"


class WebsiteEditorialSettings(TimestampMixin, Base):
    __tablename__ = "website_editorial_settings"
    __table_args__ = (MYSQL_TABLE_ARGS,)

    website_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("websites.id", name="fk_editorial_settings_website", ondelete="CASCADE"),
        primary_key=True,
    )
    settings_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    updated_by: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("users.id", name="fk_editorial_settings_user", ondelete="SET NULL"),
        nullable=True,
    )


class SearchConsoleQueryMetric(TimestampMixin, Base):
    __tablename__ = "search_console_query_metrics"
    __table_args__ = (
        UniqueConstraint("website_id", "metric_date", "row_hash", name="uq_gsc_metric_row"),
        Index("ix_gsc_metrics_site_date", "website_id", "metric_date"),
        Index("ix_gsc_metrics_site_query", "website_id", "query"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    website_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("websites.id", name="fk_gsc_metrics_website", ondelete="CASCADE"),
        nullable=False,
    )
    metric_date: Mapped[date] = mapped_column(Date, nullable=False)
    row_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    query: Mapped[str | None] = mapped_column(String(500), nullable=True)
    page_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    country: Mapped[str | None] = mapped_column(String(8), nullable=True)
    device: Mapped[str | None] = mapped_column(String(20), nullable=True)
    clicks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    impressions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    ctr: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    average_position: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False)


class SearchConsoleQueryCache(TimestampMixin, Base):
    __tablename__ = "search_console_query_cache"
    __table_args__ = (
        UniqueConstraint("website_id", "range_key", name="uq_gsc_cache_site_range"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    website_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("websites.id", name="fk_gsc_cache_website", ondelete="CASCADE"),
        nullable=False,
    )
    range_key: Mapped[str] = mapped_column(String(32), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    truncated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class KeywordOpportunity(TimestampMixin, Base):
    __tablename__ = "keyword_opportunities"
    __table_args__ = (
        UniqueConstraint("website_id", "keyword_hash", name="uq_keyword_opportunity_hash"),
        Index("ix_keyword_opportunities_site_status", "website_id", "status"),
        Index("ix_keyword_opportunities_score", "website_id", "score"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    website_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("websites.id", name="fk_keyword_opportunities_website", ondelete="CASCADE"),
        nullable=False,
    )
    keyword: Mapped[str] = mapped_column(String(500), nullable=False)
    keyword_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    opportunity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    target_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    score: Mapped[float] = mapped_column(Numeric(5, 2), nullable=False, default=0)
    evidence_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="suggested", server_default="suggested"
    )
    last_computed_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False)


class EditorialPlan(TimestampMixin, Base):
    __tablename__ = "editorial_plans"
    __table_args__ = (
        Index("ix_editorial_plans_site_dates", "website_id", "starts_at", "ends_at"),
        Index("ix_editorial_plans_status", "website_id", "status"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    website_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("websites.id", name="fk_editorial_plans_website", ondelete="CASCADE"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    medium_id: Mapped[int | None] = mapped_column(
        ForeignKey("mediums.id", name="fk_editorial_plan_medium", ondelete="SET NULL"), index=True
    )
    post_type: Mapped[str | None] = mapped_column(String(24))
    plan_type: Mapped[str] = mapped_column(String(24), nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="draft", server_default="draft"
    )
    created_by: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("users.id", name="fk_editorial_plans_user", ondelete="SET NULL"),
        nullable=True,
    )


class EditorialTopic(TimestampMixin, Base):
    __tablename__ = "editorial_topics"
    __table_args__ = (
        UniqueConstraint("website_id", "topic_hash", name="uq_editorial_topics_hash"),
        Index("ix_editorial_topics_plan_status", "plan_id", "status"),
        Index("ix_editorial_topics_site_publish", "website_id", "target_publish_at"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    website_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("websites.id", name="fk_editorial_topics_website", ondelete="CASCADE"),
        nullable=False,
    )
    plan_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("editorial_plans.id", name="fk_editorial_topics_plan", ondelete="SET NULL"),
        nullable=True,
    )
    opportunity_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "keyword_opportunities.id",
            name="fk_editorial_topics_opportunity",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    medium_id: Mapped[int | None] = mapped_column(
        ForeignKey("mediums.id", name="fk_editorial_topic_medium", ondelete="SET NULL"), index=True
    )
    content_source_id: Mapped[int | None] = mapped_column(
        ForeignKey("content_sources.id", name="fk_editorial_topic_source", ondelete="SET NULL")
    )
    source_item_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "content_source_items.id", name="fk_editorial_topic_source_item", ondelete="SET NULL"
        )
    )
    target_content_id: Mapped[int | None] = mapped_column(
        ForeignKey("website_contents.id", name="fk_editorial_topic_target", ondelete="SET NULL")
    )
    reservation_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "medium_publication_reservations.id",
            name="fk_editorial_topic_slot",
            ondelete="SET NULL",
        )
    )
    post_type: Mapped[str | None] = mapped_column(String(24))
    topic_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    focus_keyphrase: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    secondary_keywords_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    search_intent: Mapped[str] = mapped_column(
        String(24), nullable=False, default="unknown", server_default="unknown"
    )
    content_category: Mapped[str | None] = mapped_column(String(150), nullable=True)
    article_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default="article", server_default="article"
    )
    brief_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    target_publish_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    priority: Mapped[str] = mapped_column(
        String(16), nullable=False, default="normal", server_default="normal"
    )
    target_platform: Mapped[str] = mapped_column(
        String(24), nullable=False, default="manual", server_default="manual"
    )
    target_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    estimated_word_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1200)
    author_name: Mapped[str | None] = mapped_column(String(150), nullable=True)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="idea", server_default="idea"
    )
    created_by: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("users.id", name="fk_editorial_topics_user", ondelete="SET NULL"),
        nullable=True,
    )

    @property
    def article_scope(self) -> str:
        return "medium" if self.medium_id is not None else "website"


class EditorialArticle(TimestampMixin, Base):
    __tablename__ = "editorial_articles"
    __table_args__ = (
        UniqueConstraint("topic_id", name="uq_editorial_articles_topic"),
        Index("ix_editorial_articles_site_status", "website_id", "status"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    website_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("websites.id", name="fk_editorial_articles_website", ondelete="CASCADE"),
        nullable=False,
    )
    topic_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("editorial_topics.id", name="fk_editorial_articles_topic", ondelete="RESTRICT"),
        nullable=False,
    )
    topic: Mapped[EditorialTopic] = relationship(lazy="selectin")
    website_blog_slot: Mapped[WebsiteBlogSlot | None] = relationship(
        "WebsiteBlogSlot", foreign_keys="WebsiteBlogSlot.article_id",
        lazy="selectin", viewonly=True,
    )
    featured_media_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("media_assets.id", name="fk_editorial_articles_media", ondelete="SET NULL"),
        nullable=True,
    )
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    slug: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    focus_keyphrase: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    secondary_keywords_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    seo_title: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    meta_description: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    body_html: Mapped[str] = mapped_column(ARTICLE_LONG_TEXT, nullable=False, default="")
    body_markdown: Mapped[str] = mapped_column(ARTICLE_LONG_TEXT, nullable=False, default="")
    blog_generation_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    banned_word_violations_json: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON, nullable=True,
    )
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="draft", server_default="draft"
    )
    created_by: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("users.id", name="fk_editorial_articles_user", ondelete="SET NULL"),
        nullable=True,
    )

    @property
    def medium_id(self) -> int | None:
        return getattr(self.topic, "medium_id", None) if self.topic is not None else None

    @property
    def article_scope(self) -> str:
        return "medium" if self.medium_id is not None else "website"

    @property
    def article_type(self) -> str:
        if self.topic is None:
            return "article"
        return str(getattr(self.topic, "article_type", "article") or "article")

    @property
    def blog_planner(self) -> bool:
        return self.topic is not None and is_blog_planner_topic(self.topic)

    @property
    def website_blog(self) -> dict[str, Any] | None:
        slot = self.website_blog_slot if is_website_blog_topic(self.topic) else None
        if slot is None:
            return None
        status = self.status
        if slot.active_keyword_hash is None:
            status = "cancelled"
        elif slot.approved_revision_id and self.status == "approved":
            status = "ready_for_manual_posting"
        return {
            "slot_id": slot.id,
            "planned_at": ensure_utc(slot.planned_at),
            "scheduled_at": ensure_utc(slot.scheduled_at),
            "actual_published_at": ensure_utc(slot.actual_published_at),
            "status": status,
            "error_message": slot.error_message,
        }

    @property
    def generation_issues(self) -> list[str]:
        return (self.blog_generation_json or {}).get("issues", [])

    @property
    def generation_ending_section(self) -> str:
        return (self.blog_generation_json or {}).get("ending_section", "conclusion")

    @property
    def generation_missing_information(self) -> list[str]:
        return (self.blog_generation_json or {}).get("missing_information", [])

    @property
    def banned_word_violations(self) -> list[dict[str, Any]]:
        return self.banned_word_violations_json or []


class EditorialArticleRevision(Base):
    __tablename__ = "editorial_article_revisions"
    __table_args__ = (
        UniqueConstraint("article_id", "revision_number", name="uq_editorial_article_revision"),
        Index("ix_editorial_article_revisions_article", "article_id"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    article_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "editorial_articles.id",
            name="fk_editorial_article_revisions_article",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    revision_number: Mapped[int] = mapped_column(Integer, nullable=False)
    content_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    change_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    changed_by: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("users.id", name="fk_editorial_article_revisions_user", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(), nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )


class EditorialArticleSource(TimestampMixin, Base):
    __tablename__ = "editorial_article_sources"
    __table_args__ = (
        UniqueConstraint("article_id", "source_hash", name="uq_editorial_article_source"),
        Index("ix_editorial_article_sources_article", "article_id"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    article_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "editorial_articles.id", name="fk_editorial_article_sources_article", ondelete="CASCADE"
        ),
        nullable=False,
    )
    source_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    source_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    title: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    publisher: Mapped[str | None] = mapped_column(String(255), nullable=True)
    retrieved_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    extracted_text: Mapped[str] = mapped_column(ARTICLE_LONG_TEXT, nullable=False, default="")
    reference_notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class EditorialArticleLink(TimestampMixin, Base):
    __tablename__ = "editorial_article_links"
    __table_args__ = (
        Index("ix_editorial_article_links_article", "article_id"),
        Index("ix_editorial_article_links_target", "target_website_content_id"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    article_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "editorial_articles.id", name="fk_editorial_article_links_article", ondelete="CASCADE"
        ),
        nullable=False,
    )
    target_website_content_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "website_contents.id", name="fk_editorial_article_links_content", ondelete="SET NULL"
        ),
        nullable=True,
    )
    target_url: Mapped[str] = mapped_column(String(1000), nullable=False)
    anchor_text: Mapped[str] = mapped_column(String(255), nullable=False)
    link_type: Mapped[str] = mapped_column(
        String(24), nullable=False, default="internal", server_default="internal"
    )
    rel_attribute: Mapped[str | None] = mapped_column(String(80), nullable=True)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="suggested", server_default="suggested"
    )
    evidence_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class ArticlePublishingProfile(TimestampMixin, Base):
    __tablename__ = "article_publishing_profiles"
    __table_args__ = (
        UniqueConstraint("website_id", "platform", "name", name="uq_article_publishing_profile"),
        UniqueConstraint("medium_id", name="uq_article_publishing_profile_medium"),
        Index("ix_article_publishing_profiles_site", "website_id", "enabled"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    website_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "websites.id", name="fk_article_publishing_profiles_website", ondelete="CASCADE"
        ),
        nullable=False,
    )
    platform: Mapped[str] = mapped_column(String(24), nullable=False)
    medium_id: Mapped[int | None] = mapped_column(
        ForeignKey("mediums.id", name="fk_article_publishing_medium", ondelete="RESTRICT")
    )
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    destination_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    api_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    account_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    encrypted_credentials: Mapped[str | None] = mapped_column(Text, nullable=True)
    settings_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    auto_publish_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    connection_status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="not_tested", server_default="not_tested"
    )
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)


class ArticlePublicationJob(TimestampMixin, Base):
    __tablename__ = "article_publication_jobs"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_article_publication_job_idempotency"),
        Index("ix_article_publication_jobs_claim", "status", "available_at", "id"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    article_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "editorial_articles.id", name="fk_article_publication_jobs_article", ondelete="CASCADE"
        ),
        nullable=False,
    )
    profile_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "article_publishing_profiles.id",
            name="fk_article_publication_jobs_profile",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="queued", server_default="queued"
    )
    requested_status: Mapped[str] = mapped_column(String(24), nullable=False, default="draft")
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    available_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    result_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class ArticlePublicationRecord(TimestampMixin, Base):
    __tablename__ = "article_publication_records"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_article_publication_record_idempotency"),
        Index("ix_article_publication_records_article", "article_id", "published_at"),
        Index("ix_article_publication_records_profile_external", "profile_id", "external_id"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    medium_id: Mapped[int | None] = mapped_column(
        ForeignKey("mediums.id", name="fk_article_publication_medium", ondelete="SET NULL"),
        index=True,
    )
    article_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "editorial_articles.id",
            name="fk_article_publication_records_article",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    profile_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "article_publishing_profiles.id",
            name="fk_article_publication_records_profile",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    job_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "article_publication_jobs.id",
            name="fk_article_publication_records_job",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    platform: Mapped[str] = mapped_column(String(24), nullable=False)
    external_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    published_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    api_verified: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    administrator_reported: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    wordpress_site_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    publication_type: Mapped[str | None] = mapped_column(String(24), nullable=True)
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    retry_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    response_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
