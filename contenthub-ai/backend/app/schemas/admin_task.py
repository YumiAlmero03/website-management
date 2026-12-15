from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

TaskStatus = Literal["pending", "done"]
TaskPriority = Literal["high", "normal", "low"]
TaskCategory = Literal["editorial", "error", "publishing", "backlinks", "maintenance", "general"]
TaskSource = Literal["manual", "system", "assistant"]
CreatableTaskSource = Literal["manual", "assistant"]


class AdminTaskCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=5000)
    notes: str | None = Field(default=None, max_length=10000)
    priority: TaskPriority = "normal"
    category: TaskCategory = "general"
    source: CreatableTaskSource = "manual"
    website_id: int | None = None
    action_url: str | None = Field(default=None, max_length=500)
    due_at: datetime | None = None
    created_by_label: str | None = Field(default=None, max_length=64)


class AdminTaskUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=5000)
    notes: str | None = Field(default=None, max_length=10000)
    status: TaskStatus | None = None
    priority: TaskPriority | None = None
    category: TaskCategory | None = None
    website_id: int | None = None
    action_url: str | None = Field(default=None, max_length=500)
    due_at: datetime | None = None
    updated_by_label: str | None = Field(default=None, max_length=64)


class AdminTaskResponse(BaseModel):
    id: int
    title: str
    description: str | None = None
    notes: str | None = None
    status: TaskStatus
    priority: TaskPriority
    category: TaskCategory
    source: TaskSource
    created_by_label: str
    updated_by_label: str | None = None
    website_id: int | None = None
    website_name: str | None = None
    action_url: str | None = None
    dedupe_key: str | None = None
    user_modified: bool
    due_at: datetime | None = None
    completed_at: datetime | None = None
    metadata_json: dict[str, Any] | None = None
    created_at: datetime
    updated_at: datetime


class AdminTaskCountsResponse(BaseModel):
    pending: int
    done: int
    high_priority: int
    manual: int
    system: int
    assistant: int


class AdminTaskListResponse(BaseModel):
    pending: list[AdminTaskResponse]
    done: list[AdminTaskResponse]
    counts: AdminTaskCountsResponse
    synced_at: datetime | None = None


class AdminTaskStatsResponse(BaseModel):
    pending_count: int
    high_priority_count: int
    done_count: int


class AdminTaskSyncResponse(BaseModel):
    created: int
    updated: int
    resolved: int
    pending_count: int
