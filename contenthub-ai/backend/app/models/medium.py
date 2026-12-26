from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import MYSQL_TABLE_ARGS, Base, TimestampMixin, utc_now_naive


class MediumPlatform(TimestampMixin, Base):
    __tablename__ = "medium_platforms"
    __table_args__ = (
        UniqueConstraint("category", "key", name="uq_medium_platform_category_key"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    category: Mapped[str] = mapped_column(String(24), nullable=False)
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class Medium(TimestampMixin, Base):
    __tablename__ = "mediums"
    __table_args__ = (
        Index("ix_mediums_platform_status", "platform_id", "is_archived", "is_active"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    platform_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("medium_platforms.id", name="fk_medium_platform", ondelete="RESTRICT"),
        nullable=False,
    )
    account_name: Mapped[str] = mapped_column(String(150), nullable=False)
    profile_url: Mapped[str | None] = mapped_column(String(2048))
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    ai_instructions: Mapped[str | None] = mapped_column(Text, nullable=True)
    article_min_words: Mapped[int | None] = mapped_column(Integer)
    article_max_words: Mapped[int | None] = mapped_column(Integer)
    featured_image_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    is_archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    backlink_post_count: Mapped[int | None] = mapped_column(Integer)
    backlink_post_frequency: Mapped[str | None] = mapped_column(String(8))
    random_post_count: Mapped[int | None] = mapped_column(Integer)
    random_post_frequency: Mapped[str | None] = mapped_column(String(8))
    backlink_posts_per_day: Mapped[int | None] = mapped_column(Integer)
    backlink_posts_per_week: Mapped[int | None] = mapped_column(Integer)
    backlink_posts_per_month: Mapped[int | None] = mapped_column(Integer)
    random_posts_per_day: Mapped[int | None] = mapped_column(Integer)
    random_posts_per_week: Mapped[int | None] = mapped_column(Integer)
    random_posts_per_month: Mapped[int | None] = mapped_column(Integer)


class WebsiteMediumAssignment(Base):
    __tablename__ = "website_medium_assignments"
    __table_args__ = (
        Index("ix_website_medium_assignments_website", "website_id", "medium_id"),
        MYSQL_TABLE_ARGS,
    )

    medium_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("mediums.id", name="fk_medium_assignment_medium", ondelete="CASCADE"),
        primary_key=True,
    )
    website_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("websites.id", name="fk_medium_assignment_website", ondelete="CASCADE"),
        primary_key=True,
    )
    backlink_posts_per_day: Mapped[int | None] = mapped_column(Integer)
    backlink_posts_per_week: Mapped[int | None] = mapped_column(Integer)
    backlink_posts_per_month: Mapped[int | None] = mapped_column(Integer)
    random_posts_per_day: Mapped[int | None] = mapped_column(Integer)
    random_posts_per_week: Mapped[int | None] = mapped_column(Integer)
    random_posts_per_month: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now_naive)


class WeeklyPlan(TimestampMixin, Base):
    __tablename__ = "weekly_plans"
    __table_args__ = (
        UniqueConstraint("starts_at", "ends_at", "scope", name="uq_weekly_window_scope"),
        MYSQL_TABLE_ARGS,
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    starts_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    scope: Mapped[int] = mapped_column(BigInteger, nullable=False)
    editorial_job_id: Mapped[int | None] = mapped_column(BigInteger)


class MediumReservation(TimestampMixin, Base):
    __tablename__ = "medium_publication_reservations"
    __table_args__ = (
        UniqueConstraint("medium_id", "idempotency_key", name="uq_medium_reservation_key"),
        UniqueConstraint(
            "publishing_account_id", "scheduled_at", name="uq_reservation_pub_account_slot"
        ),
        Index("ix_medium_reservations_slots", "medium_id", "post_type", "scheduled_at"),
        Index("ix_medium_reservations_website", "website_id", "scheduled_at"),
        Index("ix_reservation_profile_time", "social_profile_id", "scheduled_at"),
        Index("ix_reservation_week", "weekly_plan_id", "generation_job_id"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    medium_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("mediums.id", name="fk_medium_reservation_medium", ondelete="RESTRICT"),
        nullable=False,
    )
    website_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("websites.id", name="fk_medium_reservation_website", ondelete="RESTRICT"),
        nullable=False,
    )
    post_type: Mapped[str] = mapped_column(String(24), nullable=False)
    social_profile_id: Mapped[int | None] = mapped_column(BigInteger)
    publishing_account_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "social_publishing_accounts.id",
            name="fk_medium_reservation_pub_account",
            ondelete="SET NULL",
        ),
        nullable=True,
        index=True,
    )
    weekly_plan_id: Mapped[int | None] = mapped_column(ForeignKey("weekly_plans.id"))
    generation_job_id: Mapped[int | None] = mapped_column(BigInteger)
    generation_state: Mapped[str | None] = mapped_column(String(32))
    generation_error: Mapped[str | None] = mapped_column(String(512))
    social_proposal: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    generation_approved_at: Mapped[datetime | None] = mapped_column(DateTime)
    social_post_id: Mapped[int | None] = mapped_column(BigInteger)
    source_item_id: Mapped[int | None] = mapped_column(BigInteger)
    caption_hash: Mapped[str | None] = mapped_column(String(64))
    account_key: Mapped[str | None] = mapped_column(String(64))
    scheduled_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    published_at: Mapped[datetime | None] = mapped_column(DateTime)
    published_url: Mapped[str | None] = mapped_column(String(2048))


class MediumManualTask(TimestampMixin, Base):
    __tablename__ = "medium_manual_tasks"
    __table_args__ = (
        UniqueConstraint("reservation_id", name="uq_medium_manual_task_reservation"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    reservation_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "medium_publication_reservations.id",
            name="fk_medium_task_reservation",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    caption: Mapped[str] = mapped_column(Text, nullable=False, default="")
    match_reference: Mapped[dict | None] = mapped_column(JSON)
    target_url: Mapped[str | None] = mapped_column(String(2048))
    media_urls: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    instructions: Mapped[str] = mapped_column(Text, nullable=False, default="")
    completed_at: Mapped[datetime | None] = mapped_column(DateTime)
