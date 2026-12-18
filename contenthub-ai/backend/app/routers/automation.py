from __future__ import annotations

from datetime import datetime
from math import ceil
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.config import Settings
from app.core.dependencies import get_app_settings, get_db_session, require_admin, require_csrf
from app.core.exceptions import ValidationAppError
from app.models.base import ensure_utc
from app.schemas.automation import (
    ControlRequest,
    ControlResponse,
    DispatchResponse,
    JobAction,
    JobResponse,
    JobsResponse,
    JobStatus,
    RuleResponse,
    RuleSettings,
    RulesResponse,
    RunRequest,
)
from app.schemas.common import PaginationMeta
from app.services.auth_service import AuthenticatedSession
from app.services.automation import PUBLISH_KINDS, AutomationService
from app.services.automation_handlers import HANDLER_CATALOG

router = APIRouter(prefix="/automation", tags=["Automation"])


def automation_service(
    settings: Annotated[Settings, Depends(get_app_settings)],
    db: Annotated[Session, Depends(get_db_session)],
) -> AutomationService:
    return AutomationService(settings, db)


ServiceDep = Annotated[AutomationService, Depends(automation_service)]
ReadAdmin = Annotated[AuthenticatedSession, Depends(require_admin)]
WriteAdmin = Annotated[AuthenticatedSession, Depends(require_csrf)]


@router.get("/settings", response_model=ControlResponse)
def get_settings(_admin: ReadAdmin, service: ServiceDep) -> ControlResponse:
    return service.control()


@router.put("/settings", response_model=ControlResponse)
def set_settings(
    admin: WriteAdmin,
    service: ServiceDep,
    data: ControlRequest,
) -> ControlResponse:
    return service.set_paused(data.paused, actor=f"admin:{admin.user.id}")


@router.get("/rules", response_model=RulesResponse)
def list_rules(_admin: ReadAdmin, service: ServiceDep) -> RulesResponse:
    return RulesResponse(items=service.list_rules())


@router.put("/rules/{kind}", response_model=RuleResponse)
def update_rule(
    kind: str,
    admin: WriteAdmin,
    service: ServiceDep,
    data: RuleSettings,
    approve_integration: bool = False,
) -> RuleResponse:
    return service.update_rule(
        kind, data, actor=f"admin:{admin.user.id}", approve_integration=approve_integration
    )


@router.post("/rules/{kind}/run", response_model=DispatchResponse)
def request_run(
    kind: str, admin: WriteAdmin, service: ServiceDep, data: RunRequest
) -> DispatchResponse:
    return DispatchResponse(
        queued=service.run_all(
            kind,
            dry_run=data.dry_run,
            actor=f"admin:{admin.user.id}",
        )
    )


@router.post("/run-due", response_model=DispatchResponse)
def run_due(admin: WriteAdmin, service: ServiceDep) -> DispatchResponse:
    return DispatchResponse(queued=service.dispatch(actor=f"admin:{admin.user.id}"))


@router.get("/jobs", response_model=JobsResponse)
def list_jobs(
    _admin: ReadAdmin,
    service: ServiceDep,
    view: Literal["queue", "history", "all"] = "all",
    kind: Annotated[str | None, Query(max_length=32)] = None,
    status: JobStatus | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    search: Annotated[str | None, Query(max_length=120)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 25,
) -> JobsResponse:
    start, end = ensure_utc(date_from), ensure_utc(date_to)
    if start and end and start > end:
        raise ValidationAppError("Start date must precede end date.")
    search = search.strip() if search else None
    jobs, total = service.repo.list_jobs(
        view=view,
        publishing=PUBLISH_KINDS,
        website_id=None,
        kind=kind,
        status=status,
        date_from=start.replace(tzinfo=None) if start else None,
        date_to=end.replace(tzinfo=None) if end else None,
        search=search,
        page=page,
        page_size=page_size,
        search_kinds=tuple(
            key
            for key, definition in HANDLER_CATALOG.items()
            if search and search.casefold() in definition.label.casefold()
        ),
    )
    return JobsResponse(
        items=[JobResponse.model_validate(job) for job in jobs],
        meta=PaginationMeta(
            page=page,
            page_size=page_size,
            total_items=total,
            total_pages=ceil(total / page_size),
        ),
    )


@router.get("/jobs/{job_id}", response_model=JobResponse)
def get_job(job_id: int, _admin: ReadAdmin, service: ServiceDep) -> JobResponse:
    return JobResponse.model_validate(service.get_job(job_id))


@router.post("/jobs/{job_id}/actions/{action}", response_model=JobResponse)
def operate_job(
    job_id: int,
    action: JobAction,
    admin: WriteAdmin,
    service: ServiceDep,
) -> JobResponse:
    return JobResponse.model_validate(
        service.operate(
            job_id,
            action,
            actor=f"admin:{admin.user.id}",
        )
    )
