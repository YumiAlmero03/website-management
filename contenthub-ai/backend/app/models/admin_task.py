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
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import MYSQL_TABLE_ARGS, Base, TimestampMixin

ADMIN_TASK_STATUSES = ("pending", "done")
ADMIN_TASK_PRIORITIES = ("high", "normal", "low")
ADMIN_TASK_CATEGORIES = ("editorial", "error", "publishing", "backlinks", "maintenance", "general")
ADMIN_TASK_SOURCES = ("manual", "system", "assistant")


class AdminTask(TimestampMixin, Base):
    __tablename__ = "admin_tasks"
    __table_args__ = (
        UniqueConstraint("dedupe_key", name="uq_admin_tasks_dedupe_key"),
        Index("ix_admin_tasks_status_priority", "status", "priority", "due_at", "id"),
        Index("ix_admin_tasks_website_status", "website_id", "status"),
        Index("ix_admin_tasks_source_status", "source", "status"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="pending",
        server_default="pending",
    )
    priority: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="normal",
        server_default="normal",
    )
    category: Mapped[str] = mapped_column(
        String(40),
        nullable=False,
        default="general",
        server_default="general",
    )
    source: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="manual",
        server_default="manual",
    )
    created_by_label: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="admin",
        server_default="admin",
    )
    updated_by_label: Mapped[str | None] = mapped_column(String(64), nullable=True)
    website_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("websites.id", name="fk_admin_tasks_website_id", ondelete="SET NULL"),
        nullable=True,
    )
    action_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    dedupe_key: Mapped[str | None] = mapped_column(String(191), nullable=True)
    user_modified: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("0"),
    )
    due_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
