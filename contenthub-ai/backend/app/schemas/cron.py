from datetime import datetime

from pydantic import BaseModel, Field


class CronRun(BaseModel):
    started_at: datetime
    finished_at: datetime | None = None
    status: str
    detail: str


class CronTask(BaseModel):
    id: str
    label: str
    interval_minutes: int
    status: str
    last_triggered_at: datetime | None = None
    runs: list[CronRun] = Field(default_factory=list)


class CronStatus(BaseModel):
    checked_at: datetime
    timezone: str
    indexing_time: str
    scheduler_status: str
    scheduler_last_checked_at: datetime | None
    google_submission_scheduler_status: str = "inactive"
    google_submission_scheduler_last_checked_at: datetime | None = None
    google_submission_poll_seconds: int = 60
    tasks: list[CronTask]
