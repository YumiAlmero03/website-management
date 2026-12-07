from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.core.dependencies import (
    get_indexing_service,
    require_admin,
    require_csrf,
)
from app.schemas.indexing import (
    GoogleSubmissionResponse,
    IndexingAccountTestResponse,
    IndexingStatusResponse,
    RecordedIndexingRequest,
    RecordIndexingRequest,
)
from app.services.auth_service import AuthenticatedSession
from app.services.indexing_service import IndexingService

router = APIRouter(prefix="/indexing", tags=["Google Indexing"])


@router.post(
    "/websites/{website_id}/test-account",
    response_model=IndexingAccountTestResponse,
    dependencies=[Depends(require_csrf)],
)
def test_google_account(
    website_id: int,
    service: Annotated[IndexingService, Depends(get_indexing_service)],
) -> IndexingAccountTestResponse:
    return IndexingAccountTestResponse(**service.test_google_account(website_id))


@router.post("/websites/{website_id}/run", response_model=IndexingStatusResponse)
def run_indexing(
    website_id: int,
    request: Request,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[IndexingService, Depends(get_indexing_service)],
) -> IndexingStatusResponse:
    return IndexingStatusResponse(**service.start(website_id))


@router.post("/run-all", response_model=IndexingStatusResponse)
def run_all_indexing(
    request: Request,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[IndexingService, Depends(get_indexing_service)],
) -> IndexingStatusResponse:
    return IndexingStatusResponse(**service.run_daily_indexing(execute_inline=False))


@router.get("/websites/{website_id}/status", response_model=IndexingStatusResponse)
def indexing_status(
    website_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[IndexingService, Depends(get_indexing_service)],
) -> IndexingStatusResponse:
    return IndexingStatusResponse(**service.get_status(website_id))


@router.post("/websites/{website_id}/submit", response_model=GoogleSubmissionResponse)
def submit_website_to_google(
    website_id: int,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[IndexingService, Depends(get_indexing_service)],
) -> GoogleSubmissionResponse:
    return GoogleSubmissionResponse(**service.submit_website_to_google(website_id))


@router.post("/submit-scheduled")
def run_scheduled_google_submissions(
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[IndexingService, Depends(get_indexing_service)],
    force: bool = False,
) -> dict[str, object]:
    return service.run_scheduled_google_submissions(force=force)


@router.post(
    "/websites/{website_id}/requests",
    response_model=RecordedIndexingRequest,
    dependencies=[Depends(require_csrf)],
)
def record_indexing_request(
    website_id: int,
    payload: RecordIndexingRequest,
    service: Annotated[IndexingService, Depends(get_indexing_service)],
) -> RecordedIndexingRequest:
    return RecordedIndexingRequest(**service.record_indexing_request(
        website_id, payload.content_id, requested_at=payload.requested_at,
    ))
