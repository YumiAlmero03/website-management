from __future__ import annotations

from datetime import date, datetime, time
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Time,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import MYSQL_TABLE_ARGS, Base, TimestampMixin


class WebsiteBlogGenerationSettings(TimestampMixin, Base):
    __tablename__ = "website_blog_generation_settings"
    __table_args__ = (MYSQL_TABLE_ARGS,)

    website_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("websites.id", name="fk_blog_settings_website", ondelete="CASCADE"),
        primary_key=True,
    )
    posts: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    frequency: Mapped[str] = mapped_column(String(16), default="weekly", nullable=False)
    publication_time: Mapped[time] = mapped_column(Time(), default=time(9), nullable=False)
    automatic_generation_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False,
    )
    generation_day: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    generation_time: Mapped[time] = mapped_column(Time(), default=time(0), nullable=False)
    publishing_profile_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "article_publishing_profiles.id", name="fk_blog_settings_profile", ondelete="SET NULL",
        ),
    )
    article_language: Mapped[str] = mapped_column(String(64), nullable=False)
    writing_instructions: Mapped[str] = mapped_column(Text, default="", nullable=False)


class WebsiteBlogCategory(TimestampMixin, Base):
    __tablename__ = "website_blog_categories"
    __table_args__ = (
        UniqueConstraint(
            "website_id", "normalized_name", name="uq_blog_category_website_norm",
        ),
        Index(
            "ix_blog_categories_site_state",
            "website_id",
            "approval_status",
            "is_enabled",
        ),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    website_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("websites.id", name="fk_blog_category_website", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str | None] = mapped_column(String(500), nullable=True)
    source: Mapped[str] = mapped_column(
        String(24), default="manual", server_default="manual", nullable=False,
    )
    approval_status: Mapped[str] = mapped_column(
        String(24), default="approved", server_default="approved", nullable=False,
    )
    is_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("1"), nullable=False,
    )
    evidence_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class WebsiteBlogWeek(TimestampMixin, Base):
    __tablename__ = "website_blog_weeks"
    __table_args__ = (
        UniqueConstraint("website_id", "week_start", name="uq_website_blog_week"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    website_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("websites.id", name="fk_blog_week_website", ondelete="CASCADE"),
        nullable=False,
    )
    week_start: Mapped[date] = mapped_column(Date(), nullable=False)
    editorial_plan_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("editorial_plans.id", name="fk_blog_week_editorial_plan", ondelete="CASCADE"),
        nullable=False,
    )
    planning_summary_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class WebsiteBlogSlot(TimestampMixin, Base):
    __tablename__ = "website_blog_slots"
    __table_args__ = (
        UniqueConstraint("website_id", "active_keyword_hash", name="uq_blog_slot_keyword"),
        UniqueConstraint("website_id", "active_slot_key", name="uq_blog_slot_time"),
        UniqueConstraint("article_id", name="uq_blog_slot_article"),
        UniqueConstraint("topic_id", name="uq_blog_slot_topic"),
        Index("ix_blog_slots_week_time", "week_id", "planned_at"),
        Index("ix_blog_slots_website_time", "website_id", "planned_at"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    website_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("websites.id", name="fk_blog_slot_website", ondelete="CASCADE"),
        nullable=False,
    )
    week_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("website_blog_weeks.id", name="fk_blog_slot_week", ondelete="CASCADE"),
        nullable=False,
    )
    topic_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("editorial_topics.id", name="fk_blog_slot_topic", ondelete="CASCADE"),
        nullable=False,
    )
    article_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("editorial_articles.id", name="fk_blog_slot_article", ondelete="SET NULL"),
    )
    approved_revision_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "editorial_article_revisions.id", name="fk_blog_slot_revision", ondelete="SET NULL",
        ),
    )
    publication_job_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("article_publication_jobs.id", name="fk_blog_slot_job", ondelete="SET NULL"),
    )
    planned_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False)
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime())
    actual_published_at: Mapped[datetime | None] = mapped_column(DateTime())
    keyword: Mapped[str] = mapped_column(String(255), nullable=False)
    intent: Mapped[str] = mapped_column(String(24), nullable=False)
    active_keyword_hash: Mapped[str | None] = mapped_column(String(64))
    active_slot_key: Mapped[str | None] = mapped_column(String(32))
    reservation_status: Mapped[str] = mapped_column(
        String(24), default="reserved", nullable=False,
    )
    category_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "website_blog_categories.id",
            name="fk_blog_slot_category",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    category_name: Mapped[str | None] = mapped_column(String(150), nullable=True)
    selection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    research_audit_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(500))
