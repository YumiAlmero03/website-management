from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from app.config import Settings
from app.core.dependencies import (
    get_app_settings,
    get_db_session,
    get_editorial_service,
    require_admin,
    require_csrf,
)
from app.core.exceptions import AppError, ConflictError
from app.repositories.blog_generation_repo import SQLAlchemyBlogGenerationRepository
from app.schemas.blog_generation import (
    BlogApproveAllResponse,
    BlogCategoryCreateRequest,
    BlogCategoryDiscoveryResponse,
    BlogCategoryResponse,
    BlogCategoryUpdateRequest,
    BlogGenerationSettings,
    BlogGenerationSettingsResponse,
    BlogGenerationWeekResponse,
    BlogPreparationJobResponse,
    BlogPublicationTime,
)
from app.schemas.editorial import ArticleResponse
from app.services.auth_service import AuthenticatedSession
from app.services.automation import AutomationService
from app.services.editorial.blog_category_service import BlogCategoryService
from app.services.editorial.editorial_service import EditorialService
from app.services.editorial.website_blog_publication import WebsiteBlogPublication
from app.services.editorial.weekly_blog_service import WeeklyBlogService

router = APIRouter(prefix="/blog-generation", tags=["Blog Generation"])
ReadAdmin = Annotated[AuthenticatedSession, Depends(require_admin)]
WriteAdmin = Annotated[AuthenticatedSession, Depends(require_csrf)]
Editorial = Annotated[EditorialService, Depends(get_editorial_service)]
Database = Annotated[Session, Depends(get_db_session)]
AppSettings = Annotated[Settings, Depends(get_app_settings)]


def blog_generation_service(db: Database, editorial: Editorial) -> WeeklyBlogService:
    return WeeklyBlogService(SQLAlchemyBlogGenerationRepository(db), editorial)


Service = Annotated[WeeklyBlogService, Depends(blog_generation_service)]


@router.get("/{website_id}/settings", response_model=BlogGenerationSettingsResponse)
def get_settings(
    website_id: int, _admin: ReadAdmin, service: Service,
) -> BlogGenerationSettingsResponse:
    return service.settings(website_id)


@router.put("/{website_id}/settings", response_model=BlogGenerationSettingsResponse)
def update_settings(
    website_id: int, data: BlogGenerationSettings, admin: WriteAdmin,
    service: Service, db: Database, settings: AppSettings,
) -> BlogGenerationSettingsResponse:
    if not settings.automation_managed_schedules and (
        data.automatic_generation_enabled or data.publishing_profile_id is not None
    ):
        raise ConflictError("Enable managed automation before configuring scheduled blog work.")
    automation = AutomationService(settings, db)
    automation.repo.control(lock=True)
    result = service.save_settings(website_id, data)
    automation.sync_website_blog_rules(
        website_id, data, actor=f"admin:{admin.user.id}",
    )
    return result


@router.get("/{website_id}/categories", response_model=list[BlogCategoryResponse])
def list_categories(
    website_id: int, _admin: ReadAdmin, db: Database, settings: AppSettings,
) -> list[BlogCategoryResponse]:
    return BlogCategoryService(db, settings).list_categories(website_id)


@router.post(
    "/{website_id}/categories",
    response_model=BlogCategoryResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_category(
    website_id: int, data: BlogCategoryCreateRequest,
    _admin: WriteAdmin, db: Database, settings: AppSettings,
) -> BlogCategoryResponse:
    return BlogCategoryService(db, settings).create_category(website_id, data)


@router.patch("/{website_id}/categories/{category_id}", response_model=BlogCategoryResponse)
def update_category(
    website_id: int, category_id: int, data: BlogCategoryUpdateRequest,
    _admin: WriteAdmin, db: Database, settings: AppSettings,
) -> BlogCategoryResponse:
    return BlogCategoryService(db, settings).update_category(website_id, category_id, data)


@router.delete("/{website_id}/categories/{category_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_category(
    website_id: int, category_id: int,
    _admin: WriteAdmin, db: Database, settings: AppSettings,
) -> Response:
    BlogCategoryService(db, settings).delete_category(website_id, category_id)
    return Response(status_code=204)


@router.post("/{website_id}/categories/discover", response_model=BlogCategoryDiscoveryResponse)
def discover_categories(
    website_id: int, _admin: WriteAdmin, db: Database, settings: AppSettings,
) -> BlogCategoryDiscoveryResponse:
    return BlogCategoryService(db, settings).discover_and_save_categories(website_id)


@router.get("/{website_id}/weeks/{monday}", response_model=BlogGenerationWeekResponse)
def get_week(
    website_id: int,
    monday: date,
    _admin: ReadAdmin,
    service: Service,
    category_id: int | None = Query(default=None, gt=0),
) -> BlogGenerationWeekResponse:
    return service.get_week(website_id, monday, category_id=category_id)


@router.post(
    "/{website_id}/weeks/{monday}/generate",
    response_model=BlogPreparationJobResponse, status_code=status.HTTP_202_ACCEPTED,
)
def generate_week(
    website_id: int, monday: date, admin: WriteAdmin, service: Service,
    db: Database, settings: AppSettings,
) -> BlogPreparationJobResponse:
    service.validate_week(monday)
    if service.website(website_id).status != "active":
        raise ConflictError("Activate this website before generating blogs.")
    job = AutomationService(settings, db).run_now(
        website_id, "website_blog_prepare", dry_run=False, actor=f"admin:{admin.user.id}",
        parameters={"week_start": monday.isoformat(), "user_id": admin.user.id},
    )
    return BlogPreparationJobResponse(id=job.id, status=job.status)


@router.post("/{website_id}/weeks/{monday}/approve-all", response_model=BlogApproveAllResponse)
def approve_week(
    website_id: int, monday: date, admin: WriteAdmin, service: Service, db: Database,
) -> BlogApproveAllResponse:
    rows = service.get_week(website_id, monday).articles
    publication = WebsiteBlogPublication(service.editorial)
    approved = 0
    errors: list[str] = []
    for row in rows:
        if row.article_id is None or not row.eligible_for_approval:
            continue
        try:
            publication.approve(website_id, row.article_id, user_id=admin.user.id)
        except AppError as err:
            db.rollback()
            errors.append(f"{row.blog_title}: {err}")
        else:
            approved += 1
    return BlogApproveAllResponse(
        approved_count=approved, skipped_count=len(rows) - approved, errors=errors,
    )


@router.post("/{website_id}/articles/{article_id}/approve", response_model=ArticleResponse)
def approve(
    website_id: int, article_id: int, admin: WriteAdmin, editorial: Editorial,
    data: BlogPublicationTime | None = None,
) -> ArticleResponse:
    article = WebsiteBlogPublication(editorial).approve(
        website_id, article_id, user_id=admin.user.id,
        scheduled_at=data.scheduled_at if data else None,
    )
    return ArticleResponse.model_validate(article)


@router.post(
    "/{website_id}/articles/{article_id}/reschedule",
    status_code=status.HTTP_204_NO_CONTENT,
)
def reschedule(
    website_id: int, article_id: int, data: BlogPublicationTime,
    _admin: WriteAdmin, editorial: Editorial,
) -> Response:
    WebsiteBlogPublication(editorial).reschedule(website_id, article_id, data.scheduled_at)
    return Response(status_code=204)


@router.post("/{website_id}/articles/{article_id}/cancel", status_code=status.HTTP_204_NO_CONTENT)
def cancel(
    website_id: int, article_id: int, admin: WriteAdmin, editorial: Editorial,
) -> Response:
    WebsiteBlogPublication(editorial).cancel(website_id, article_id, user_id=admin.user.id)
    return Response(status_code=204)


@router.post("/{website_id}/articles/{article_id}/reject", status_code=status.HTTP_204_NO_CONTENT)
def reject(
    website_id: int, article_id: int, admin: WriteAdmin, editorial: Editorial,
) -> Response:
    WebsiteBlogPublication(editorial).cancel(
        website_id, article_id, user_id=admin.user.id, reject=True,
    )
    return Response(status_code=204)


@router.get("/{website_id}/articles/{article_id}/export", response_class=PlainTextResponse)
def export_article(
    website_id: int, article_id: int, _admin: ReadAdmin, editorial: Editorial,
) -> PlainTextResponse:
    article = editorial.get_article(website_id, article_id)
    if not article.website_blog or article.website_blog["status"] != "ready_for_manual_posting":
        raise ConflictError("Approve this website article for manual posting before exporting it.")
    return PlainTextResponse(article.body_markdown, media_type="text/markdown")
