from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.config import Settings
from app.core.dependencies import (
    get_app_settings,
    get_db_session,
    require_admin,
    require_csrf,
)
from app.schemas.notification import (
    AdminNotificationListResponse,
    AdminNotificationResponse,
    AdminNotificationUpdateRequest,
    MarkAllReadRequest,
    MarkAllReadResponse,
    NotificationRecheckResponse,
    NotificationSeverity,
    NotificationStatsResponse,
    NotificationStatusFilter,
    RunBacklinkLiveCheckRequest,
    RunBacklinkLiveCheckResponse,
)
from app.services.auth_service import AuthenticatedSession
from app.services.notification_service import NotificationService

router = APIRouter(prefix="/notifications", tags=["Notifications"])


def get_notification_service(
    db: Annotated[Session, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> NotificationService:
    return NotificationService(db=db, settings=settings)


Service = Annotated[NotificationService, Depends(get_notification_service)]
ReadAdmin = Annotated[AuthenticatedSession, Depends(require_admin)]
WriteAdmin = Annotated[AuthenticatedSession, Depends(require_csrf)]


@router.get("", response_model=AdminNotificationListResponse)
def list_notifications(
    _admin: ReadAdmin,
    service: Service,
    status_filter: Annotated[NotificationStatusFilter, Query(alias="status")] = "open",
    severity: NotificationSeverity | None = Query(default=None),
    category: str | None = Query(default=None, max_length=64),
    website_id: int | None = Query(default=None, gt=0),
    search: str | None = Query(default=None, max_length=160),
    limit: int = Query(default=100, ge=1, le=250),
    offset: int = Query(default=0, ge=0),
) -> AdminNotificationListResponse:
    return service.list_notifications(
        status=status_filter,
        severity=severity,
        category=category,
        website_id=website_id,
        search=search,
        limit=limit,
        offset=offset,
    )


@router.get("/stats", response_model=NotificationStatsResponse)
def get_notification_stats(
    _admin: ReadAdmin,
    service: Service,
    website_id: int | None = Query(default=None, gt=0),
    category: str | None = Query(default=None, max_length=64),
) -> NotificationStatsResponse:
    return service.stats(website_id=website_id, category=category)


@router.post("/mark-all-read", response_model=MarkAllReadResponse)
def mark_all_notifications_read(
    payload: MarkAllReadRequest,
    _admin: WriteAdmin,
    service: Service,
) -> MarkAllReadResponse:
    updated = service.mark_all_read(
        website_id=payload.website_id,
        category=payload.category,
    )
    return MarkAllReadResponse(updated_count=updated)


@router.post("/run-backlink-check", response_model=RunBacklinkLiveCheckResponse)
def run_backlink_live_check(
    payload: RunBacklinkLiveCheckRequest,
    _admin: WriteAdmin,
    service: Service,
) -> RunBacklinkLiveCheckResponse:
    return service.run_backlink_check(
        website_id=payload.website_id,
        sync_first=payload.sync_first,
        max_records_per_site=payload.max_records_per_site,
    )


@router.patch("/{notification_id}", response_model=AdminNotificationResponse)
def update_notification(
    notification_id: int,
    payload: AdminNotificationUpdateRequest,
    _admin: WriteAdmin,
    service: Service,
) -> AdminNotificationResponse:
    return service.update_status(notification_id, payload.status)


@router.post("/{notification_id}/recheck", response_model=NotificationRecheckResponse)
def recheck_notification_link(
    notification_id: int,
    _admin: WriteAdmin,
    service: Service,
) -> NotificationRecheckResponse:
    return service.recheck_notification(notification_id)


@router.delete("/{notification_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_notification(
    notification_id: int,
    _admin: WriteAdmin,
    service: Service,
) -> Response:
    service.delete_notification(notification_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
