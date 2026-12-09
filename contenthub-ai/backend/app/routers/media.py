from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import FileResponse, RedirectResponse

from app.config import Settings
from app.core.dependencies import get_app_settings, get_media_service, require_admin
from app.schemas.media import MediaAssetListResponse, MediaAssetResponse
from app.services.auth_service import AuthenticatedSession
from app.services.media_service import MediaService
from app.services.publishers.media import verify_editorial_media_signature

router = APIRouter(prefix="/media", tags=["Media"])


@router.get("/public/{media_id}/{signature}", response_model=None)
def get_public_editorial_media_file(
    media_id: int,
    signature: str,
    settings: Annotated[Settings, Depends(get_app_settings)],
    media_service: Annotated[MediaService, Depends(get_media_service)],
) -> Response:
    if not verify_editorial_media_signature(settings, media_id, signature):
        raise HTTPException(status_code=404, detail="Media file not found.")
    file_path, media_type = media_service.resolve_local_file(media_id)
    return FileResponse(
        path=file_path,
        media_type=media_type,
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


@router.get("", response_model=MediaAssetListResponse)
def list_media(
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    media_service: Annotated[MediaService, Depends(get_media_service)],
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    website_id: int | None = Query(default=None, ge=1),
) -> MediaAssetListResponse:
    return media_service.list_media(page=page, page_size=page_size, website_id=website_id)


@router.get("/{media_id}", response_model=MediaAssetResponse)
def get_media(
    media_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    media_service: Annotated[MediaService, Depends(get_media_service)],
) -> MediaAssetResponse:
    return media_service.get_media(media_id)


@router.get("/{media_id}/file", response_model=None)
def get_media_file(
    media_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    media_service: Annotated[MediaService, Depends(get_media_service)],
) -> Response:
    asset = media_service.media_repo.get_by_id(media_id)
    if (
        asset is not None
        and not asset.file_path
        and asset.source_url
        and (asset.source_url.startswith("https://") or asset.source_url.startswith("http://"))
    ):
        return RedirectResponse(url=asset.source_url, status_code=307)
    file_path, media_type = media_service.resolve_local_file(media_id)
    return FileResponse(path=file_path, media_type=media_type)
