from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.config import Settings
from app.core.dependencies import get_app_settings, get_db_session, require_admin, require_csrf
from app.schemas.automation import JobResponse
from app.schemas.content_source import (
    ManualSourceItem,
    ManualSportsItem,
    SourceItemResponse,
    SourceRefreshRequest,
    SourceResponse,
    SourceUpdate,
    SourceValues,
    SportsItemResponse,
)
from app.services.auth_service import AuthenticatedSession
from app.services.automation import AutomationService
from app.services.content_source import ContentSourceService

router = APIRouter(prefix="/content-sources", tags=["Content Sources"])


def source_service(
    db: Annotated[Session, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> ContentSourceService:
    return ContentSourceService(db, settings)


ServiceDep = Annotated[ContentSourceService, Depends(source_service)]
ReadAdmin = Annotated[AuthenticatedSession, Depends(require_admin)]
WriteAdmin = Annotated[AuthenticatedSession, Depends(require_csrf)]
Limit = Annotated[int, Query(ge=1, le=200)]


@router.get("", response_model=list[SourceResponse])
def list_sources(
    _admin: ReadAdmin,
    service: ServiceDep,
    website_id: Annotated[int | None, Query(gt=0)] = None,
) -> list[SourceResponse]:
    return service.list_sources(website_id)


@router.post("", response_model=SourceResponse, status_code=201)
def create_source(data: SourceValues, _admin: WriteAdmin, service: ServiceDep) -> SourceResponse:
    return service.create_source(data)


@router.get("/{source_id}", response_model=SourceResponse)
def get_source(source_id: int, _admin: ReadAdmin, service: ServiceDep) -> SourceResponse:
    return service.get_source(source_id)


@router.patch("/{source_id}", response_model=SourceResponse)
def update_source(
    source_id: int, data: SourceUpdate, _admin: WriteAdmin, service: ServiceDep
) -> SourceResponse:
    return service.update_source(source_id, data)


@router.post("/{source_id}/archive", response_model=SourceResponse)
def archive_source(source_id: int, _admin: WriteAdmin, service: ServiceDep) -> SourceResponse:
    return service.archive(source_id, archived=True)


@router.post("/{source_id}/restore", response_model=SourceResponse)
def restore_source(source_id: int, _admin: WriteAdmin, service: ServiceDep) -> SourceResponse:
    return service.archive(source_id, archived=False)


@router.post("/{source_id}/refresh", response_model=JobResponse)
def refresh_source(
    source_id: int,
    admin: WriteAdmin,
    service: ServiceDep,
    data: SourceRefreshRequest | None = None,
) -> JobResponse:
    website_id = service.resolve_refresh_website(data.website_id if data else None, source_id)
    service.require_assignment(source_id, website_id)
    automation = AutomationService(service.settings, service.db)
    return JobResponse.model_validate(
        automation.run_now(
            website_id, "content_source_refresh", dry_run=False, actor=f"admin:{admin.user.id}",
            parameters={"source_id": source_id},
        )
    )


@router.get("/{source_id}/items", response_model=list[SourceItemResponse])
def list_source_items(
    source_id: int, _admin: ReadAdmin, service: ServiceDep, limit: Limit = 100
) -> list[SourceItemResponse]:
    return service.list_items(source_id, limit)


@router.post("/{source_id}/items/manual", response_model=SourceItemResponse, status_code=201)
def add_manual_item(
    source_id: int, data: ManualSourceItem, _admin: WriteAdmin, service: ServiceDep
) -> SourceItemResponse:
    return service.add_manual_item(source_id, data)


@router.get("/{source_id}/sports", response_model=list[SportsItemResponse])
def list_sports(
    source_id: int, _admin: ReadAdmin, service: ServiceDep, limit: Limit = 100
) -> list[SportsItemResponse]:
    return service.list_sports(source_id, limit)


@router.post("/{source_id}/sports/manual", response_model=SportsItemResponse, status_code=201)
def add_manual_match(
    source_id: int, data: ManualSportsItem, _admin: WriteAdmin, service: ServiceDep
) -> SportsItemResponse:
    return service.add_manual_match(source_id, data)
