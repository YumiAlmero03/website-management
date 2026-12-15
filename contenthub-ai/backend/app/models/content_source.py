from __future__ import annotations

from datetime import datetime
from typing import Any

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
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import MYSQL_TABLE_ARGS, Base, TimestampMixin, utc_now_naive


class ContentSource(TimestampMixin, Base):
    __tablename__ = "content_sources"
    __table_args__ = (
        Index("ix_content_sources_refresh", "is_active", "archived_at", "last_checked_at"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    source_url: Mapped[str | None] = mapped_column(String(2048))
    usage_modes: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    instructions: Mapped[str | None] = mapped_column(Text)
    record_fetch_instructions: Mapped[str | None] = mapped_column(Text)
    last_refresh_counts: Mapped[dict[str, int] | None] = mapped_column(JSON)
    platform_instructions: Mapped[dict[str, str]] = mapped_column(
        JSON, default=dict, nullable=False
    )
    refresh_interval_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1440, server_default=text("1440")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("1")
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime)
    retry_after_at: Mapped[datetime | None] = mapped_column(DateTime)
    retrieval_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="not_checked", server_default="not_checked"
    )
    retrieval_message: Mapped[str | None] = mapped_column(String(600))
    etag: Mapped[str | None] = mapped_column(String(400))
    last_modified: Mapped[str | None] = mapped_column(String(120))


class ContentSourceWebsite(Base):
    __tablename__ = "content_source_website_assignments"
    __table_args__ = (
        Index("ix_content_source_website_site", "website_id", "source_id"),
        MYSQL_TABLE_ARGS,
    )

    source_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("content_sources.id", name="fk_source_website_source", ondelete="CASCADE"),
        primary_key=True,
    )
    website_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("websites.id", name="fk_source_website_site", ondelete="RESTRICT"),
        primary_key=True,
    )


class ContentSourceMedium(Base):
    __tablename__ = "content_source_medium_assignments"
    __table_args__ = (
        Index("ix_content_source_medium_medium", "medium_id", "source_id"),
        MYSQL_TABLE_ARGS,
    )

    source_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("content_sources.id", name="fk_source_medium_source", ondelete="CASCADE"),
        primary_key=True,
    )
    medium_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("mediums.id", name="fk_source_medium_medium", ondelete="RESTRICT"),
        primary_key=True,
    )


class ContentSourceItem(TimestampMixin, Base):
    __tablename__ = "content_source_items"
    __table_args__ = (
        UniqueConstraint("source_id", "identity_hash", name="uq_content_source_item_identity"),
        Index("ix_content_source_items_received", "source_id", "retrieved_at", "id"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("content_sources.id", name="fk_source_item_source", ondelete="RESTRICT"),
        nullable=False,
    )
    original_id: Mapped[str | None] = mapped_column(String(255))
    source_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    identity_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    extracted_text: Mapped[str] = mapped_column(Text, nullable=False)
    published_at: Mapped[datetime | None] = mapped_column(DateTime)
    retrieved_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now_naive, nullable=False)
    retrieval_method: Mapped[str] = mapped_column(String(32), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    structured_data: Mapped[dict[str, Any] | None] = mapped_column(JSON)


class SportsScheduleItem(TimestampMixin, Base):
    __tablename__ = "sports_schedule_items"
    __table_args__ = (
        UniqueConstraint("source_id", "identity_hash", name="uq_sports_schedule_item_identity"),
        Index("ix_sports_schedule_source_start", "source_id", "starts_at"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("content_sources.id", name="fk_sports_schedule_source", ondelete="RESTRICT"),
        nullable=False,
    )
    identity_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    original_id: Mapped[str] = mapped_column(String(255), nullable=False)
    source_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    sport: Mapped[str] = mapped_column(String(80), nullable=False)
    league: Mapped[str] = mapped_column(String(100), nullable=False)
    team_a: Mapped[str] = mapped_column(String(200), nullable=False)
    team_b: Mapped[str] = mapped_column(String(200), nullable=False)
    starts_at: Mapped[datetime | None] = mapped_column(DateTime)
    source_timezone: Mapped[str | None] = mapped_column(String(64))
    reported_date: Mapped[str | None] = mapped_column(String(100))
    reported_time: Mapped[str | None] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    venue: Mapped[str | None] = mapped_column(String(255))
