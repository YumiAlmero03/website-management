from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

NotificationStatus = Literal["unread", "read", "resolved"]
NotificationStatusFilter = Literal["open", "unread", "read", "resolved", "all"]
NotificationSeverity = Literal["error", "warning", "info"]


class AdminNotificationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    category: str
    notification_type: str
    severity: NotificationSeverity
    status: NotificationStatus
    dedupe_key: str | None = None
    website_id: int | None = None
    website_name: str | None = None
    backlink_record_id: int | None = None
    title: str
    message: str
    referring_url: str | None = None
    destination_url: str | None = None
    http_status: int | None = None
    verification_status: str | None = None
    action_url: str | None = None
    metadata_json: dict[str, Any] = Field(default_factory=dict)
    occurrences: int = 1
    first_detected_at: datetime
    last_detected_at: datetime
    read_at: datetime | None = None
    resolved_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class NotificationStatsResponse(BaseModel):
    unread_count: int = 0
    open_count: int = 0
    error_count: int = 0
    warning_count: int = 0
    removed_count: int = 0
    not_found_count: int = 0
    inaccessible_count: int = 0
    resolved_count: int = 0


class AdminNotificationListResponse(BaseModel):
    items: list[AdminNotificationResponse] = Field(default_factory=list)
    total: int = 0
    stats: NotificationStatsResponse = Field(default_factory=NotificationStatsResponse)


class AdminNotificationUpdateRequest(BaseModel):
    status: NotificationStatus


class MarkAllReadRequest(BaseModel):
    website_id: int | None = Field(default=None, gt=0)
    category: str | None = Field(default=None, max_length=64)


class MarkAllReadResponse(BaseModel):
    updated_count: int


class RunBacklinkLiveCheckRequest(BaseModel):
    website_id: int | None = Field(default=None, gt=0)
    sync_first: bool = True
    max_records_per_site: int = Field(default=100, ge=1, le=500)


class BacklinkLiveCheckWebsiteSummary(BaseModel):
    website_id: int
    website_name: str
    checked: int = 0
    verified: int = 0
    missing: int = 0
    removed: int = 0
    not_found: int = 0
    inaccessible: int = 0
    notifications_opened: int = 0
    notifications_resolved: int = 0


class RunBacklinkLiveCheckResponse(BaseModel):
    websites_checked: int = 0
    total_checked: int = 0
    total_verified: int = 0
    total_missing: int = 0
    notifications_opened: int = 0
    notifications_resolved: int = 0
    websites: list[BacklinkLiveCheckWebsiteSummary] = Field(default_factory=list)
    summary: str


class NotificationRecheckResponse(BaseModel):
    notification: AdminNotificationResponse
    verified: bool
    verification_status: str
    http_status: int | None = None
    message: str
