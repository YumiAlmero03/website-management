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
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import MYSQL_TABLE_ARGS, Base, TimestampMixin, utc_now_naive


class AutomationControl(TimestampMixin, Base):
    __tablename__ = "automation_controls"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    paused: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    scheduler_checked_at: Mapped[datetime | None] = mapped_column(DateTime)
    worker_checked_at: Mapped[datetime | None] = mapped_column(DateTime)


class AutomationRule(TimestampMixin, Base):
    __tablename__ = "automation_rules"
    __table_args__ = (
        UniqueConstraint("global_kind", name="uq_automation_global_kind"),
        UniqueConstraint("website_id", "kind", name="uq_automation_rule_website_kind"),
        Index("ix_automation_rules_due", "enabled", "next_run_at", "id"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    website_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("websites.id", name="fk_automation_rule_website", ondelete="RESTRICT"),
        nullable=True,
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    global_kind: Mapped[str | None] = mapped_column(String(32))
    review_reason: Mapped[str | None] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    frequency: Mapped[str] = mapped_column(String(24), nullable=False, default="daily")
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="Asia/Manila")
    time: Mapped[str] = mapped_column(String(5), nullable=False, default="09:00")
    weekdays: Mapped[list[int]] = mapped_column(JSON, nullable=False, default=list)
    day_of_month: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    interval_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=50)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True, default="")
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime)


class AutomationJob(TimestampMixin, Base):
    __tablename__ = "automation_jobs"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_automation_job_idempotency"),
        UniqueConstraint("active_key", name="uq_automation_job_active"),
        Index("ix_automation_jobs_claim", "status", "scheduled_at", "priority", "id"),
        Index("ix_automation_jobs_lease", "status", "lease_expires_at"),
        Index("ix_automation_jobs_rule", "rule_id", "id"),
        Index("ix_automation_jobs_site_time", "website_id", "created_at"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    rule_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("automation_rules.id", name="fk_automation_job_rule", ondelete="RESTRICT"),
        nullable=False,
    )
    website_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("websites.id", name="fk_automation_job_website", ondelete="RESTRICT"),
        nullable=True,
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    progress: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    priority: Mapped[int] = mapped_column(Integer, nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    active_key: Mapped[str | None] = mapped_column(String(96))
    worker_id: Mapped[str | None] = mapped_column(String(96))
    claim_token: Mapped[str | None] = mapped_column(String(36))
    scheduled_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    dry_run: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    trigger: Mapped[str] = mapped_column(String(16), nullable=False)
    prerequisite_ids: Mapped[list[int] | None] = mapped_column(JSON)
    parameters: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(String(1024))
    error_code: Mapped[str | None] = mapped_column(String(64))
    dependency_reason: Mapped[str | None] = mapped_column(String(1024))


class AutomationEvent(Base):
    __tablename__ = "automation_events"
    __table_args__ = (
        Index("ix_automation_events_time", "created_at", "status"),
        Index("ix_automation_events_site_time", "website_id", "created_at"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    job_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("automation_jobs.id", name="fk_automation_event_job", ondelete="SET NULL"),
    )
    website_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("websites.id", name="fk_automation_event_website", ondelete="SET NULL"),
    )
    kind: Mapped[str | None] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64))
    detail: Mapped[str | None] = mapped_column(String(1024))
    actor: Mapped[str | None] = mapped_column(String(96))
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now_naive)
