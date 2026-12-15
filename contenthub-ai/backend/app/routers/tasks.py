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
from app.schemas.admin_task import (
    AdminTaskCreateRequest,
    AdminTaskListResponse,
    AdminTaskResponse,
    AdminTaskStatsResponse,
    AdminTaskSyncResponse,
    AdminTaskUpdateRequest,
    TaskCategory,
    TaskPriority,
    TaskSource,
)
from app.services.admin_task_service import AdminTaskService
from app.services.auth_service import AuthenticatedSession

router = APIRouter(prefix="/tasks", tags=["Admin Tasks"])


def get_admin_task_service(
    db: Annotated[Session, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> AdminTaskService:
    return AdminTaskService(db=db, timezone_name=settings.app_timezone)


Service = Annotated[AdminTaskService, Depends(get_admin_task_service)]
ReadAdmin = Annotated[AuthenticatedSession, Depends(require_admin)]
WriteAdmin = Annotated[AuthenticatedSession, Depends(require_csrf)]


@router.get("", response_model=AdminTaskListResponse)
def list_tasks(
    _admin: ReadAdmin,
    service: Service,
    sync: bool = Query(default=True),
    website_id: int | None = Query(default=None),
    source: TaskSource | None = Query(default=None),
    category: TaskCategory | None = Query(default=None),
    priority: TaskPriority | None = Query(default=None),
    search: str | None = Query(default=None, max_length=120),
) -> AdminTaskListResponse:
    return service.list_tasks(
        sync=sync,
        website_id=website_id,
        source=source,
        category=category,
        priority=priority,
        search=search,
    )


@router.get("/stats", response_model=AdminTaskStatsResponse)
def get_task_stats(
    _admin: ReadAdmin,
    service: Service,
    sync: bool = Query(default=False),
) -> AdminTaskStatsResponse:
    return service.stats(sync=sync)


@router.post("/sync", response_model=AdminTaskSyncResponse)
def sync_tasks(
    _admin: WriteAdmin,
    service: Service,
) -> AdminTaskSyncResponse:
    return service.sync_system_tasks()


@router.post("", response_model=AdminTaskResponse, status_code=status.HTTP_201_CREATED)
def create_task(
    payload: AdminTaskCreateRequest,
    admin: WriteAdmin,
    service: Service,
) -> AdminTaskResponse:
    actor = admin.user.display_name or admin.user.email or "admin"
    return service.create_task(payload, actor_label=actor)


@router.patch("/{task_id}", response_model=AdminTaskResponse)
def update_task(
    task_id: int,
    payload: AdminTaskUpdateRequest,
    admin: WriteAdmin,
    service: Service,
) -> AdminTaskResponse:
    actor = admin.user.display_name or admin.user.email or "admin"
    return service.update_task(task_id, payload, actor_label=actor)


@router.delete("/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_task(
    task_id: int,
    _admin: WriteAdmin,
    service: Service,
) -> Response:
    service.delete_task(task_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
