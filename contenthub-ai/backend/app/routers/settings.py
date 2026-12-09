from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, Response, status

from app.core.dependencies import (
    extract_client_ip,
    get_banned_word_service,
    get_settings_service,
    require_admin,
    require_csrf,
)
from app.schemas.banned_word import (
    BannedWordCreateRequest,
    BannedWordImportRequest,
    BannedWordImportResponse,
    BannedWordListResponse,
    BannedWordResponse,
    BannedWordUpdateRequest,
)
from app.schemas.settings import SettingsBulkUpdateRequest, SettingsListResponse
from app.services.auth_service import AuthenticatedSession
from app.services.banned_word_service import BannedWordService
from app.services.settings_service import SettingsService

router = APIRouter(prefix="/settings", tags=["Settings"])


@router.get("", response_model=SettingsListResponse)
def list_settings(
    response: Response,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    settings_service: Annotated[SettingsService, Depends(get_settings_service)],
) -> SettingsListResponse:
    response.headers["Cache-Control"] = "no-store"
    return settings_service.list_settings()


@router.put("", response_model=SettingsListResponse)
def update_settings(
    payload: SettingsBulkUpdateRequest,
    request: Request,
    response: Response,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    settings_service: Annotated[SettingsService, Depends(get_settings_service)],
) -> SettingsListResponse:
    response.headers["Cache-Control"] = "no-store"
    return settings_service.bulk_update(
        updates=payload.items,
        user_id=admin.user.id,
        ip_address=extract_client_ip(request),
    )


@router.get("/banned-words", response_model=BannedWordListResponse)
def list_banned_words(
    response: Response,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[BannedWordService, Depends(get_banned_word_service)],
    search: Annotated[str, Query(max_length=255)] = "",
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 50,
) -> BannedWordListResponse:
    response.headers["Cache-Control"] = "no-store"
    return service.list_entries(search=search, page=page, page_size=page_size)


@router.post(
    "/banned-words", response_model=BannedWordResponse, status_code=status.HTTP_201_CREATED
)
def create_banned_word(
    payload: BannedWordCreateRequest,
    _admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[BannedWordService, Depends(get_banned_word_service)],
) -> BannedWordResponse:
    return service.create(payload)


@router.post("/banned-words/import", response_model=BannedWordImportResponse)
def import_banned_words(
    payload: BannedWordImportRequest,
    _admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[BannedWordService, Depends(get_banned_word_service)],
) -> BannedWordImportResponse:
    return service.import_text(payload.text)


@router.patch("/banned-words/{entry_id}", response_model=BannedWordResponse)
def update_banned_word(
    entry_id: Annotated[int, Path(gt=0)],
    payload: BannedWordUpdateRequest,
    _admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[BannedWordService, Depends(get_banned_word_service)],
) -> BannedWordResponse:
    return service.update(entry_id, payload)


@router.delete("/banned-words/{entry_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_banned_word(
    entry_id: Annotated[int, Path(gt=0)],
    _admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[BannedWordService, Depends(get_banned_word_service)],
) -> Response:
    service.delete(entry_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
