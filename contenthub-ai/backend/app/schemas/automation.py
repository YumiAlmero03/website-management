from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.base import ensure_utc
from app.schemas.common import PaginationMeta

Frequency = Literal["hourly", "daily", "weekly", "monthly", "interval", "specific_days"]
JobStatus = Literal[
    "pending",
    "scheduled",
    "queued",
    "running",
    "completed",
    "skipped",
    "failed",
    "deferred",
    "blocked",
    "cancelled",
    "needs_verification",
]
JobAction = Literal["pause", "resume", "cancel", "retry"]


class RuleSettings(BaseModel):
    enabled: bool = False
    frequency: Frequency = "daily"
    timezone: str = Field(default="Asia/Manila", max_length=64)
    notes: str = Field(default="", max_length=2000)
    time: str = Field(default="09:00", pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    weekdays: list[int] = Field(default_factory=list, max_length=7)
    day_of_month: int = Field(default=1, ge=1, le=28)
    interval_minutes: int = Field(default=60, ge=5, le=43200)
    priority: int = Field(default=50, ge=1, le=100)
    max_attempts: int = Field(default=3, ge=1, le=10)

    @field_validator("notes", mode="before")
    @classmethod
    def clean_notes(cls, value: Any) -> Any:
        if value is None:
            return ""
        return value.strip() if isinstance(value, str) else value

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError("Select a valid IANA timezone.") from exc
        return value

    @model_validator(mode="after")
    def match_weekdays(self) -> RuleSettings:
        if any(day not in range(7) for day in self.weekdays):
            raise ValueError("Weekdays range from 0 (Monday) to 6 (Sunday).")
        if len(set(self.weekdays)) != len(self.weekdays):
            raise ValueError("Each weekday may be selected once.")
        if self.frequency == "weekly" and len(self.weekdays) != 1:
            raise ValueError("Weekly schedules require one weekday.")
        if self.frequency == "specific_days" and not self.weekdays:
            raise ValueError("Select at least one weekday.")
        return self


class Readiness(BaseModel):
    ready: bool
    reason: str | None = None


class RuleResponse(RuleSettings):
    id: int | None
    scope: Literal["website", "global", "source", "medium"]
    review_reason: str | None
    approval_required: bool
    kind: str
    label: str
    readiness: Readiness
    status: str
    last_run_at: datetime | None
    next_run_at: datetime | None
    last_result: dict[str, Any] | None


class RulesResponse(BaseModel):
    items: list[RuleResponse]


class JobResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    website_id: int | None
    website_name: str | None = None
    position: int | None = None
    kind: str
    status: JobStatus
    progress: int
    priority: int
    attempt_count: int
    max_attempts: int
    scheduled_at: datetime
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    worker_id: str | None
    heartbeat_at: datetime | None
    lease_expires_at: datetime | None
    dry_run: bool
    trigger: str
    result: dict[str, Any] | None
    error: str | None
    error_code: str | None
    dependency_reason: str | None

    @field_validator(
        "scheduled_at",
        "created_at",
        "updated_at",
        "started_at",
        "finished_at",
        "heartbeat_at",
        "lease_expires_at",
    )
    @classmethod
    def utc_timestamps(cls, value: datetime | None) -> datetime | None:
        return ensure_utc(value)


class JobsResponse(BaseModel):
    items: list[JobResponse]
    meta: PaginationMeta


class RunRequest(BaseModel):
    dry_run: bool = False


class ControlRequest(BaseModel):
    paused: bool


class ControlResponse(ControlRequest):
    managed: bool
    scheduler_checked_at: datetime | None
    worker_checked_at: datetime | None
    retention_days: int
    worker_available: bool


class DispatchResponse(BaseModel):
    queued: int
