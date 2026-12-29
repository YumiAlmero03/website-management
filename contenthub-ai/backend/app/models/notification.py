from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import MYSQL_TABLE_ARGS, Base, TimestampMixin, utc_now_naive


class AdminNotification(TimestampMixin, Base):
    """Persistent operational notifications surfaced on the Notifications page."""

    __tablename__ = "admin_notifications"
    __table_args__ = (
        Index("ix_admin_notifications_status_time", "status", "last_detected_at"),
        Index("ix_admin_notifications_website_status", "website_id", "status"),
        Index("ix_admin_notifications_dedupe_status", "dedupe_key", "status"),
        Index("ix_admin_notifications_backlink", "backlink_record_id"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    category: Mapped[str] = mapped_column(
        String(64), nullable=False, default="backlink_monitor", server_default="backlink_monitor"
    )
    notification_type: Mapped[str] = mapped_column(String(64), nullable=False)
    severity: Mapped[str] = mapped_column(
        String(16), nullable=False, default="warning", server_default="warning"
    )
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="unread", server_default="unread"
    )
    dedupe_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    website_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("websites.id", name="fk_admin_notifications_website", ondelete="CASCADE"),
        nullable=True,
    )
    backlink_record_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "backlink_records.id",
            name="fk_admin_notifications_backlink",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    referring_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    destination_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    verification_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    action_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    occurrences: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    first_detected_at: Mapped[datetime] = mapped_column(
        DateTime(), nullable=False, default=utc_now_naive
    )
    last_detected_at: Mapped[datetime] = mapped_column(
        DateTime(), nullable=False, default=utc_now_naive
    )
    read_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
