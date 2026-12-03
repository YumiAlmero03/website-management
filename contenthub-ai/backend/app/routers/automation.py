from __future__ import annotations

from datetime import datetime
from math import ceil
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.config import Settings
from app.core.dependencies import get_app_settings, get_db_session, require_admin, require_csrf
from app.core.exceptions import ValidationAppError
from app.models.base import ensure_utc
from app.schemas.automation import (
    ControlRequest,
    ControlResponse,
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
from app.services.automation import AutomationService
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


@router.get("/websites/{website_id}/rules", response_model=RulesResponse)
def list_rules(website_id: int, _admin: ReadAdmin, service: ServiceDep) -> RulesResponse:
    return RulesResponse(items=service.list_rules(website_id))


@router.put("/websites/{website_id}/rules/{kind}", response_model=RuleResponse)
def update_rule(
    website_id: int,
    kind: str,
    admin: WriteAdmin,
    service: ServiceDep,
    data: RuleSettings,
) -> RuleResponse:
    return service.update_rule(website_id, kind, data, actor=f"admin:{admin.user.id}")


@router.post("/websites/{website_id}/rules/{kind}/run", response_model=JobResponse)
def request_run(
    website_id: int,
    kind: str,
    admin: WriteAdmin,
    service: ServiceDep,
    data: RunRequest,
) -> JobResponse:
    return JobResponse.model_validate(
        service.run_now(
            website_id,
            kind,
            dry_run=data.dry_run,
            actor=f"admin:{admin.user.id}",
        )
    )


@router.get("/jobs", response_model=JobsResponse)
def list_jobs(
    _admin: ReadAdmin,
    service: ServiceDep,
    website_id: Annotated[int | None, Query(gt=0)] = None,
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
        website_id=website_id,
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
