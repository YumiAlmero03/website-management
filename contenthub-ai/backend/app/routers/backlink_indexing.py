from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile
from fastapi.responses import PlainTextResponse

from app.core.dependencies import (
    extract_client_ip,
    get_backlink_indexing_service,
    require_admin,
    require_csrf,
)
from app.schemas.backlink_indexing import (
    BacklinkBankCreateRequest,
    BacklinkBankListResponse,
    BacklinkIndexingDetailResponse,
    BacklinkIndexingItem,
    BacklinkIndexingJobResponse,
    BacklinkIndexingListResponse,
    BacklinkUrlUpdateRequest,
    GeneralIndexingSettingsPayload,
    GoogleConfigCreate,
    GoogleConfigResponse,
    GoogleConfigUpdate,
    HostVerificationResponse,
    IndexingIntegrationsOverview,
    IndexNowConfigCreate,
    IndexNowConfigResponse,
    IndexNowConfigUpdate,
    RecordGoogleRequestPayload,
    RunBacklinkIndexingRequest,
    SubmitSitemapPayload,
    SubmitSitemapResponse,
    TwoIndexSettingsPayload,
    TwoIndexSettingsResponse,
    TwoIndexTestResponse,
)
from app.schemas.common import MessageResponse
from app.services.auth_service import AuthenticatedSession
from app.services.backlink_indexing.service import BacklinkIndexingManagerService

router = APIRouter(tags=["Backlink Indexing"])


@router.get(
    "/backlink-indexing",
    response_model=BacklinkIndexingListResponse,
)
def list_backlink_indexing(
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    website_id: int | None = Query(default=None, gt=0),
    medium_id: int | None = Query(default=None, gt=0),
    platform_key: str | None = Query(default=None, max_length=64),
    backlink_tier: str | None = Query(default=None, max_length=16),
    google_index_status: str | None = Query(default=None, max_length=32),
    indexnow_status: str | None = Query(default=None, max_length=32),
    sync: bool = Query(default=True),
) -> BacklinkIndexingListResponse:
    return service.list_backlinks(
        page=page,
        page_size=page_size,
        website_id=website_id,
        medium_id=medium_id,
        platform_key=platform_key,
        backlink_tier=backlink_tier,
        google_index_status=google_index_status,
        indexnow_status=indexnow_status,
        sync_first=sync,
    )


@router.get(
    "/backlink-indexing/jobs/{job_id}",
    response_model=BacklinkIndexingJobResponse,
)
def get_backlink_indexing_job(
    job_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
) -> BacklinkIndexingJobResponse:
    return service.get_job(job_id)


@router.post(
    "/backlink-indexing/run",
    response_model=BacklinkIndexingJobResponse,
)
def run_backlink_indexing(
    payload: RunBacklinkIndexingRequest,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
) -> BacklinkIndexingJobResponse:
    return service.start_run(payload, trigger="manual", user_id=admin.user.id)


@router.post(
    "/backlink-indexing/jobs/{job_id}/cancel",
    response_model=BacklinkIndexingJobResponse,
    dependencies=[Depends(require_csrf)],
)
def cancel_backlink_indexing_job(
    job_id: int,
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
) -> BacklinkIndexingJobResponse:
    return service.cancel_job(job_id)


@router.post(
    "/backlink-indexing/jobs/{job_id}/retry",
    response_model=BacklinkIndexingJobResponse,
    dependencies=[Depends(require_csrf)],
)
def retry_backlink_indexing_job(
    job_id: int,
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
) -> BacklinkIndexingJobResponse:
    return service.retry_job(job_id)


@router.get(
    "/backlink-indexing/{backlink_id}",
    response_model=BacklinkIndexingDetailResponse,
)
def get_backlink_indexing_detail(
    backlink_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
) -> BacklinkIndexingDetailResponse:
    return service.get_backlink_detail(backlink_id)


@router.patch(
    "/backlink-indexing/{backlink_id}",
    response_model=BacklinkIndexingItem,
    dependencies=[Depends(require_csrf)],
)
def update_backlink_url(
    backlink_id: int,
    payload: BacklinkUrlUpdateRequest,
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
) -> BacklinkIndexingItem:
    return service.update_backlink_url(backlink_id, payload)


@router.post(
    "/backlink-indexing/{backlink_id}/twoindex/status",
    response_model=BacklinkIndexingDetailResponse,
    dependencies=[Depends(require_csrf)],
)
def check_twoindex_backlink_status(
    backlink_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
) -> BacklinkIndexingDetailResponse:
    return service.check_twoindex_status(backlink_id)


@router.post(
    "/backlink-indexing/{backlink_id}/record-google-request",
    response_model=BacklinkIndexingItem,
)
def record_google_request(
    backlink_id: int,
    payload: RecordGoogleRequestPayload,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
) -> BacklinkIndexingItem:
    return service.record_google_request(
        backlink_id, note=payload.note, user_id=admin.user.id
    )


@router.post(
    "/backlink-indexing/submit-sitemap",
    response_model=SubmitSitemapResponse,
)
def submit_sitemap(
    payload: SubmitSitemapPayload,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
) -> SubmitSitemapResponse:
    return SubmitSitemapResponse(
        **service.submit_website_sitemap(
            payload.website_id,
            sitemap_url=payload.sitemap_url,
            user_id=admin.user.id,
        )
    )


@router.get(
    "/websites/{website_id}/backlink-bank",
    response_model=BacklinkBankListResponse,
)
def list_website_backlink_bank(
    website_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    backlink_tier: str | None = Query(default=None, max_length=16),
) -> BacklinkBankListResponse:
    return service.list_website_backlink_bank(
        website_id, page=page, page_size=page_size, backlink_tier=backlink_tier
    )


@router.post(
    "/websites/{website_id}/backlink-bank",
    response_model=BacklinkIndexingItem,
    dependencies=[Depends(require_csrf)],
)
def create_website_backlink_bank_record(
    website_id: int,
    payload: BacklinkBankCreateRequest,
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
) -> BacklinkIndexingItem:
    return service.create_website_backlink(website_id, payload)


# ---------------------------------------------------------------------------
# Centralized Settings > Indexing Integrations
# ---------------------------------------------------------------------------


@router.get(
    "/indexing-integrations",
    response_model=IndexingIntegrationsOverview,
)
def get_indexing_integrations(
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
) -> IndexingIntegrationsOverview:
    return service.get_integrations_overview()


@router.put(
    "/indexing-integrations/twoindex",
    response_model=TwoIndexSettingsResponse,
)
def update_twoindex_config(
    payload: TwoIndexSettingsPayload,
    request: Request,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
) -> TwoIndexSettingsResponse:
    return service.update_twoindex_settings(
        payload, user_id=admin.user.id, ip_address=extract_client_ip(request),
    )


@router.post(
    "/indexing-integrations/twoindex/test",
    response_model=TwoIndexTestResponse,
    dependencies=[Depends(require_csrf)],
)
def test_twoindex_config(
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
) -> TwoIndexTestResponse:
    return service.test_twoindex_settings()


@router.put(
    "/indexing-integrations/general",
    response_model=GeneralIndexingSettingsPayload,
)
def update_general_indexing_settings(
    request: Request,
    payload: GeneralIndexingSettingsPayload,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
) -> GeneralIndexingSettingsPayload:
    return service.update_general_settings(
        payload, user_id=admin.user.id, ip_address=extract_client_ip(request)
    )


@router.post(
    "/indexing-integrations/indexnow",
    response_model=IndexNowConfigResponse,
)
def create_indexnow_config(
    payload: IndexNowConfigCreate,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
) -> IndexNowConfigResponse:
    return service.create_indexnow_config(payload, user_id=admin.user.id)


@router.patch(
    "/indexing-integrations/indexnow/{config_id}",
    response_model=IndexNowConfigResponse,
)
def update_indexnow_config(
    config_id: int,
    payload: IndexNowConfigUpdate,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
) -> IndexNowConfigResponse:
    return service.update_indexnow_config(config_id, payload, user_id=admin.user.id)


@router.post(
    "/indexing-integrations/indexnow/{config_id}/generate-key",
    response_model=IndexNowConfigResponse,
)
def regenerate_indexnow_key(
    config_id: int,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
) -> IndexNowConfigResponse:
    return service.regenerate_indexnow_key(config_id, user_id=admin.user.id)


@router.get(
    "/indexing-integrations/indexnow/{config_id}/key-file",
    response_class=PlainTextResponse,
)
def download_indexnow_key_file(
    config_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
) -> PlainTextResponse:
    filename, content = service.download_indexnow_key_file(config_id)
    return PlainTextResponse(
        content=content,
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post(
    "/indexing-integrations/indexnow/{config_id}/verify",
    response_model=HostVerificationResponse,
)
def verify_indexnow_config(
    config_id: int,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
) -> HostVerificationResponse:
    return service.verify_indexnow_config(config_id, user_id=admin.user.id)


@router.delete(
    "/indexing-integrations/indexnow/{config_id}",
    response_model=MessageResponse,
)
def delete_indexnow_config(
    config_id: int,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
) -> MessageResponse:
    service.delete_indexnow_config(config_id, user_id=admin.user.id)
    return MessageResponse(message="IndexNow configuration deleted.")


@router.post(
    "/indexing-integrations/google",
    response_model=GoogleConfigResponse,
)
def create_google_config(
    payload: GoogleConfigCreate,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
) -> GoogleConfigResponse:
    return service.create_google_config(payload, user_id=admin.user.id)


@router.patch(
    "/indexing-integrations/google/{config_id}",
    response_model=GoogleConfigResponse,
)
def update_google_config(
    config_id: int,
    payload: GoogleConfigUpdate,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
) -> GoogleConfigResponse:
    return service.update_google_config(config_id, payload, user_id=admin.user.id)


@router.post(
    "/indexing-integrations/google/{config_id}/upload-service-account",
    response_model=GoogleConfigResponse,
)
async def upload_google_config_service_account(
    config_id: int,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
    file: UploadFile = File(...),
) -> GoogleConfigResponse:
    content = await file.read()
    return service.upload_google_service_account(
        config_id,
        filename=file.filename or "service-account.json",
        file_bytes=content,
        user_id=admin.user.id,
    )


@router.post(
    "/indexing-integrations/google/{config_id}/test",
    response_model=GoogleConfigResponse,
)
def test_google_config(
    config_id: int,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
) -> GoogleConfigResponse:
    return service.test_google_config(config_id, user_id=admin.user.id)


@router.delete(
    "/indexing-integrations/google/{config_id}",
    response_model=MessageResponse,
)
def delete_google_config(
    config_id: int,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)],
) -> MessageResponse:
    service.delete_google_config(config_id, user_id=admin.user.id)
    return MessageResponse(message="Google Search Console configuration deleted.")
