from __future__ import annotations

import logging
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, File, Query, Request, Response, UploadFile, status
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.config import Settings
from app.core.dependencies import (
    get_app_settings,
    get_article_publishing_service,
    get_db_session,
    get_editorial_repo,
    get_login_rate_limiter,
    get_settings_repo,
    require_admin,
    require_csrf,
)
from app.core.exceptions import AuthenticationError, ConflictError, ValidationAppError
from app.core.logging import redact_text
from app.repositories.activity_log_repo import SQLAlchemyActivityLogRepository
from app.repositories.editorial_repo import EditorialRepositoryProtocol
from app.repositories.session_repo import SQLAlchemySessionRepository
from app.repositories.settings_repo import SettingsRepositoryProtocol
from app.repositories.user_repo import SQLAlchemyUserRepository
from app.schemas.editorial import ArticlePublicationResponse
from app.schemas.wordpress_com import (
    WordPressAppSettingsRequest,
    WordPressDefaultsRequest,
    WordPressOAuthCompleteRequest,
    WordPressOAuthStartRequest,
    WordPressPostUpdateRequest,
    WordPressRescheduleRequest,
)
from app.services.auth_service import AuthenticatedSession, AuthService
from app.services.editorial.article_publishing_service import ArticlePublishingService
from app.services.mediums import MediumService
from app.services.publishers.exceptions import PublisherError
from app.services.wordpress_com_service import WordPressComService, WordPressGlobalScopeRequired

router = APIRouter(prefix="/editorial/wordpress-com", tags=["WordPress.com"])
logger = logging.getLogger(__name__)


def _classify_oauth_provider_reason(exc: PublisherError) -> str:
    lower = redact_text(str(exc)).lower()
    if "redirect_uri" in lower or "redirect uri" in lower:
        return "redirect_uri_mismatch"
    if "client_id" in lower or "client_secret" in lower or "invalid_client" in lower:
        return "invalid_client"
    if "authorization_code" in lower or "invalid_grant" in lower:
        return "invalid_grant"
    if exc.error_category == "missing_permissions" or exc.http_status == 403:
        return "insufficient_permissions"
    if exc.error_category == "network_error":
        return "network_error"
    return "provider_error"


def get_wordpress_com_service(
    db: Annotated[Session, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    settings_repo: Annotated[SettingsRepositoryProtocol, Depends(get_settings_repo)],
    editorial_repo: Annotated[EditorialRepositoryProtocol, Depends(get_editorial_repo)],
) -> WordPressComService:
    return WordPressComService(
        db=db,
        settings=settings,
        settings_repo=settings_repo,
        editorial_repo=editorial_repo,
        medium_service=MediumService(db),
    )


Service = Annotated[WordPressComService, Depends(get_wordpress_com_service)]
ReadAdmin = Annotated[AuthenticatedSession, Depends(require_admin)]
WriteAdmin = Annotated[AuthenticatedSession, Depends(require_csrf)]


@router.get("/config")
def get_wordpress_com_config(
    _admin: ReadAdmin, service: Service
) -> dict[str, str]:
    return {
        "redirect_url": service.redirect_uri,
        "default_timezone": "Asia/Manila",
    }


@router.put("/mediums/{medium_id}/settings")
def update_wordpress_app_settings(
    medium_id: int,
    payload: WordPressAppSettingsRequest,
    _admin: WriteAdmin,
    service: Service,
) -> dict[str, Any]:
    return service.update_app_settings(
        medium_id,
        client_id=payload.client_id,
        client_secret=payload.client_secret,
        timezone=payload.timezone,
    )


def _resolve_callback_admin(
    request: Request,
    service: WordPressComService,
) -> AuthenticatedSession | None:
    override = request.app.dependency_overrides.get(require_admin)
    if override is not None:
        return override()
    raw_token = request.cookies.get(service.settings.session_cookie_name)
    if not raw_token:
        return None
    auth_service = AuthService(
        settings=service.settings,
        user_repo=SQLAlchemyUserRepository(service.db),
        session_repo=SQLAlchemySessionRepository(service.db),
        activity_repo=SQLAlchemyActivityLogRepository(service.db),
        rate_limiter=get_login_rate_limiter(service.settings),
    )
    return auth_service.resolve_session(raw_token)


@router.post("/mediums/{medium_id}/connect")
def begin_wordpress_oauth(
    medium_id: int,
    payload: WordPressOAuthStartRequest,
    request: Request,
    admin: WriteAdmin,
    service: Service,
) -> dict[str, str]:
    origin_hint = request.headers.get("origin") or request.headers.get("referer")
    return service.begin_oauth(
        medium_id,
        payload.website_id,
        admin.user.id,
        return_origin=origin_hint,
        request_global_scope=payload.request_global_scope,
    )


@router.get("/callback")
def wordpress_oauth_callback(
    request: Request,
    service: Service,
    state: str = Query(min_length=1, max_length=256),
    code: str | None = Query(default=None, max_length=4096),
    error: str | None = Query(default=None, max_length=128),
) -> RedirectResponse:
    admin = _resolve_callback_admin(request, service)
    target_origin = service.peek_pending_return_origin(state)
    if admin is None:
        if target_origin is None:
            raise AuthenticationError("Authentication required.")
        relay_params: dict[str, str] = {
            "wordpress_oauth_complete": "1",
            "state": state,
        }
        if code:
            relay_params["code"] = code
        if error:
            relay_params["error"] = error
        return RedirectResponse(
            f"{target_origin}/mediums?{urlencode(relay_params)}",
            status_code=status.HTTP_303_SEE_OTHER,
            headers={
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
            },
        )

    redirect_base = target_origin or service.settings.app_url.rstrip("/")
    params: dict[str, str] = {"wordpress_oauth": "connected"}
    try:
        service.complete_oauth(
            state=state,
            code=code,
            error=error,
            user_id=admin.user.id,
        )
    except WordPressGlobalScopeRequired as exc:
        params = {
            "wordpress_oauth": "error",
            "reason": "global_scope_required",
            "medium_id": str(exc.medium_id),
        }
    except ValidationAppError as exc:
        reason_map = {
            "OAUTH_ACCESS_DENIED": "denied",
            "OAUTH_STATE_EXPIRED": "expired",
            "OAUTH_STATE_INVALID": "state_invalid",
            "WORDPRESS_SITE_NOT_FOUND": "site_not_found",
            "WORDPRESS_SITE_MISMATCH": "site_mismatch",
            "WORDPRESS_SECRET_UNREADABLE": "secret_unreadable",
        }
        params = {
            "wordpress_oauth": "error",
            "reason": reason_map.get(exc.code, "invalid"),
        }
    except ConflictError:
        params = {"wordpress_oauth": "error", "reason": "state_mismatch"}
    except PublisherError as exc:
        reason = _classify_oauth_provider_reason(exc)
        logger.warning(
            "WordPress.com OAuth callback provider error reason=%s code=%s "
            "http_status=%s detail=%s",
            reason,
            exc.code,
            exc.http_status,
            redact_text(str(exc))[:300],
        )
        params = {"wordpress_oauth": "error", "reason": reason}
    query = urlencode(params)
    return RedirectResponse(
        f"{redirect_base}/mediums?{query}",
        status_code=status.HTTP_303_SEE_OTHER,
        headers={"Cache-Control": "no-store"},
    )


@router.post("/callback/complete", response_model=None)
def complete_wordpress_oauth_callback(
    payload: WordPressOAuthCompleteRequest,
    response: Response,
    admin: WriteAdmin,
    service: Service,
) -> dict[str, Any] | JSONResponse:
    response.headers["Cache-Control"] = "no-store"
    try:
        return service.complete_oauth_status(
            state=payload.state,
            code=payload.code,
            error=payload.error,
            user_id=admin.user.id,
        )
    except WordPressGlobalScopeRequired as exc:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "detail": exc.detail,
                "code": exc.code,
                "details": {"medium_id": exc.medium_id},
            },
            headers={"Cache-Control": "no-store"},
        )
    except PublisherError as exc:
        raise ValidationAppError(str(exc), code=exc.code) from exc


@router.get("/mediums/{medium_id}")
def get_wordpress_connection(
    medium_id: int, _admin: ReadAdmin, service: Service
) -> dict[str, Any]:
    return service.connection_status(medium_id)


@router.post("/mediums/{medium_id}/test")
def test_wordpress_connection(
    medium_id: int, _admin: WriteAdmin, service: Service
) -> dict[str, Any]:
    return service.test_connection(medium_id)


@router.delete("/mediums/{medium_id}")
def disconnect_wordpress(
    medium_id: int, _admin: WriteAdmin, service: Service
) -> dict[str, Any]:
    return service.disconnect(medium_id)


@router.put("/mediums/{medium_id}/defaults")
def update_wordpress_defaults(
    medium_id: int,
    payload: WordPressDefaultsRequest,
    _admin: WriteAdmin,
    service: Service,
) -> dict[str, Any]:
    return service.update_defaults(
        medium_id, categories=payload.categories, tags=payload.tags
    )


@router.get("/mediums/{medium_id}/taxonomy/{taxonomy}")
def get_wordpress_taxonomy(
    medium_id: int,
    taxonomy: str,
    _admin: ReadAdmin,
    service: Service,
) -> list[dict[str, Any]]:
    return service.list_taxonomy(medium_id, taxonomy)


@router.get("/mediums/{medium_id}/posts")
def get_wordpress_posts(
    medium_id: int,
    _admin: ReadAdmin,
    service: Service,
    post_status: str | None = Query(default=None, max_length=24),
) -> list[dict[str, Any]]:
    return service.list_posts(medium_id, status=post_status)


@router.get("/mediums/{medium_id}/posts/{post_id}")
def get_wordpress_post(
    medium_id: int,
    post_id: int,
    _admin: ReadAdmin,
    service: Service,
) -> dict[str, Any]:
    return service.get_post(medium_id, post_id)


@router.put("/mediums/{medium_id}/posts/{post_id}")
def update_wordpress_post(
    medium_id: int,
    post_id: int,
    payload: WordPressPostUpdateRequest,
    _admin: WriteAdmin,
    service: Service,
) -> dict[str, Any]:
    return service.update_post(
        medium_id,
        post_id,
        **payload.model_dump(exclude_unset=True),
    )


@router.post("/mediums/{medium_id}/media", status_code=status.HTTP_201_CREATED)
async def upload_wordpress_media(
    medium_id: int,
    _admin: WriteAdmin,
    service: Service,
    file: UploadFile = File(),
) -> dict[str, Any]:
    content_type = file.content_type or ""
    if content_type not in {"image/jpeg", "image/png", "image/gif", "image/webp"}:
        raise ValidationAppError("Featured image must be JPEG, PNG, GIF, or WebP.")
    content = await file.read(service.settings.media_max_file_bytes + 1)
    if len(content) > service.settings.media_max_file_bytes:
        raise ValidationAppError("Featured image exceeds the configured file size limit.")
    return service.upload_media(
        medium_id,
        filename=file.filename or "featured-image",
        content_type=content_type,
        content=content,
    )


@router.post("/mediums/{medium_id}/posts/{post_id}/cancel")
def cancel_wordpress_post(
    medium_id: int,
    post_id: int,
    _admin: WriteAdmin,
    service: Service,
) -> dict[str, Any]:
    return service.cancel_scheduled_post(medium_id, post_id)


@router.post("/mediums/{medium_id}/posts/{post_id}/reschedule")
def reschedule_wordpress_post(
    medium_id: int,
    post_id: int,
    payload: WordPressRescheduleRequest,
    _admin: WriteAdmin,
    service: Service,
) -> dict[str, Any]:
    return service.reschedule_post(medium_id, post_id, payload.scheduled_at)


@router.post(
    "/publications/{record_id}/reconcile",
    response_model=ArticlePublicationResponse,
)
def reconcile_wordpress_publication(
    record_id: int,
    _admin: WriteAdmin,
    publishing_service: Annotated[
        ArticlePublishingService, Depends(get_article_publishing_service)
    ],
) -> ArticlePublicationResponse:
    return ArticlePublicationResponse.model_validate(
        publishing_service.reconcile_wordpress_com_record(record_id)
    )
