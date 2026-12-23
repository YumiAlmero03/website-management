from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, Query, Request, Response, status

from app.core.dependencies import (
    extract_client_ip,
    get_ai_generation_service,
    get_article_publishing_service,
    get_editorial_service,
    require_admin,
    require_csrf,
)
from app.schemas.ai import AiGenerationJobResponse, GenerateArticleRequest
from app.schemas.editorial import (
    ArticleLinkResponse,
    ArticleListResponse,
    ArticlePublicationJobResponse,
    ArticlePublicationResponse,
    ArticlePublishingProfileCreateRequest,
    ArticlePublishingProfileResponse,
    ArticlePublishingProfileUpdateRequest,
    ArticlePublishQueueResponse,
    ArticlePublishRequest,
    ArticleResponse,
    ArticleRevisionResponse,
    ArticleSaveRequest,
    ArticleSourceCreateRequest,
    ArticleSourceResponse,
    BlogLinkSelectionRequest,
    BlogLinkSelectionResponse,
    BlogTopicListResponse,
    EditorialArticleImageRequest,
    EditorialArticleImageResponse,
    EditorialPlanGenerateRequest,
    EditorialPlanResponse,
    EditorialSettings,
    EditorialSettingsResponse,
    EditorialTopicCreateRequest,
    EditorialTopicListResponse,
    EditorialTopicResponse,
    EditorialTopicUpdateRequest,
    KeywordUsageCheckResponse,
    ManualArticlePublishRequest,
    SeoValidationResult,
    TelegraphAccountCreateRequest,
    TopicSuggestRequest,
    TopicSuggestResponse,
    WeeklyPlanClearRequest,
    WeeklyPlanClearResponse,
    WeeklyPlanGenerateRequest,
    WeeklyPlanGenerateResponse,
    WeeklyPlanRescheduleRequest,
    WeeklyPlanRescheduleResponse,
    WeeklySocialApprovalRequest,
    WeeklySocialApprovalResponse,
)
from app.services.ai.generation_service import AiGenerationService
from app.services.auth_service import AuthenticatedSession
from app.services.editorial.article_publishing_service import ArticlePublishingService
from app.services.editorial.editorial_service import EditorialService

router = APIRouter(prefix="/editorial", tags=["Editorial Planning"])


@router.get("/websites/{website_id}/settings", response_model=EditorialSettingsResponse)
def get_editorial_settings(
    website_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
) -> EditorialSettingsResponse:
    return EditorialSettingsResponse(**service.get_settings(website_id))


@router.put(
    "/websites/{website_id}/settings",
    response_model=EditorialSettingsResponse,
    dependencies=[Depends(require_csrf)],
)
def update_editorial_settings(
    website_id: int,
    data: EditorialSettings,
    admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
) -> EditorialSettingsResponse:
    return EditorialSettingsResponse(
        **service.update_settings(website_id, data.model_dump(), user_id=admin.user.id)
    )


@router.get(
    "/websites/{website_id}/publishing-profiles",
    response_model=list[ArticlePublishingProfileResponse],
)
def list_article_publishing_profiles(
    website_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[ArticlePublishingService, Depends(get_article_publishing_service)],
    scope: Literal["website", "medium"] | None = Query(default=None),
) -> list[ArticlePublishingProfileResponse]:
    return service.list_profiles(website_id, scope=scope)


@router.post(
    "/websites/{website_id}/publishing-profiles",
    response_model=ArticlePublishingProfileResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
def create_article_publishing_profile(
    website_id: int,
    data: ArticlePublishingProfileCreateRequest,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[ArticlePublishingService, Depends(get_article_publishing_service)],
) -> ArticlePublishingProfileResponse:
    return service.create_profile(website_id, data.model_dump())


@router.patch(
    "/websites/{website_id}/publishing-profiles/{profile_id}",
    response_model=ArticlePublishingProfileResponse,
    dependencies=[Depends(require_csrf)],
)
def update_article_publishing_profile(
    website_id: int,
    profile_id: int,
    data: ArticlePublishingProfileUpdateRequest,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[ArticlePublishingService, Depends(get_article_publishing_service)],
) -> ArticlePublishingProfileResponse:
    return service.update_profile(website_id, profile_id, data.model_dump(exclude_unset=True))


@router.post(
    "/websites/{website_id}/publishing-profiles/{profile_id}/test",
    response_model=ArticlePublishingProfileResponse,
    dependencies=[Depends(require_csrf)],
)
def test_article_publishing_profile(
    website_id: int,
    profile_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[ArticlePublishingService, Depends(get_article_publishing_service)],
) -> ArticlePublishingProfileResponse:
    return service.test_profile(website_id, profile_id)


@router.post(
    "/websites/{website_id}/publishing-profiles/{profile_id}/telegraph-account",
    response_model=ArticlePublishingProfileResponse,
    dependencies=[Depends(require_csrf)],
)
def create_telegraph_account(
    website_id: int,
    profile_id: int,
    _data: TelegraphAccountCreateRequest,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[ArticlePublishingService, Depends(get_article_publishing_service)],
) -> ArticlePublishingProfileResponse:
    return service.create_telegraph_account(website_id, profile_id)


@router.get("/websites/{website_id}/publishing-profiles/{profile_id}/blogger-blogs")
def list_blogger_blogs(
    website_id: int,
    profile_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[ArticlePublishingService, Depends(get_article_publishing_service)],
) -> list[dict[str, str]]:
    return service.list_blogger_blogs(website_id, profile_id)


@router.get("/websites/{website_id}/plans", response_model=list[EditorialPlanResponse])
def list_editorial_plans(
    website_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
    limit: int = Query(default=100, ge=1, le=250),
) -> list[EditorialPlanResponse]:
    return [
        EditorialPlanResponse.model_validate(row)
        for row in service.list_plans(website_id, limit=limit)
    ]


@router.post(
    "/weekly-plans",
    response_model=WeeklyPlanGenerateResponse,
    dependencies=[Depends(require_csrf)],
)
def generate_weekly_plan_unified(
    data: WeeklyPlanGenerateRequest,
    admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
) -> WeeklyPlanGenerateResponse:
    result = service.generate_weekly_plan(
        starts_at=data.starts_at,
        ends_at=data.ends_at,
        website_id=data.website_id,
        user_id=admin.user.id,
    )
    return WeeklyPlanGenerateResponse.model_validate(result)


@router.get("/weekly-plans/progress")
def weekly_progress(
    starts_at: datetime, ends_at: datetime,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
    website_id: int | None = None,
) -> dict:
    from app.services.editorial.weekly_planning import WeeklyPlanning

    return WeeklyPlanning(service).progress(
        service._to_utc_naive(starts_at), service._to_utc_naive(ends_at), website_id
    )


@router.post(
    "/weekly-plans/slots/approve",
    response_model=WeeklySocialApprovalResponse,
    dependencies=[Depends(require_csrf)],
    status_code=202,
)
def approve_weekly_social(
    data: WeeklySocialApprovalRequest,
    admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
) -> WeeklySocialApprovalResponse:
    from app.services.editorial.weekly_planning import WeeklyPlanning

    result = WeeklyPlanning(service).approve(data.slots, admin.user.id)
    return WeeklySocialApprovalResponse.model_validate(result)


@router.post("/weekly-plans/slots/{slot_id}/retry", dependencies=[Depends(require_csrf)])
def retry_weekly_slot(
    slot_id: int, admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
) -> dict:
    from app.services.editorial.weekly_planning import WeeklyPlanning

    return WeeklyPlanning(service).retry(slot_id, admin.user.id)


@router.post(
    "/weekly-plans/clear",
    response_model=WeeklyPlanClearResponse,
    dependencies=[Depends(require_csrf)],
)
def clear_weekly_plan_unified(
    data: WeeklyPlanClearRequest,
    admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
) -> WeeklyPlanClearResponse:
    result = service.clear_weekly_plan(
        starts_at=data.starts_at,
        ends_at=data.ends_at,
        website_id=data.website_id,
        medium_id=data.medium_id,
        category=data.category,
        content_type=data.content_type,
        user_id=admin.user.id,
    )
    return WeeklyPlanClearResponse.model_validate(result)


@router.post(
    "/weekly-plans/reschedule",
    response_model=WeeklyPlanRescheduleResponse,
    dependencies=[Depends(require_csrf)],
)
def reschedule_weekly_plan_item(
    data: WeeklyPlanRescheduleRequest,
    admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
) -> WeeklyPlanRescheduleResponse:
    result = service.reschedule_weekly_plan_item(
        source_kind=data.source_kind,
        source_id=data.source_id,
        target_date=data.target_date,
        target_publish_at=data.target_publish_at,
        display_timezone=data.display_timezone,
        user_id=admin.user.id,
    )
    return WeeklyPlanRescheduleResponse.model_validate(result)


@router.post(
    "/websites/{website_id}/plans",
    response_model=EditorialPlanResponse,
    dependencies=[Depends(require_csrf)],
)
def generate_editorial_plan(
    website_id: int,
    data: EditorialPlanGenerateRequest,
    admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
) -> EditorialPlanResponse:
    result = service.generate_plan(
        website_id,
        plan_type=data.plan_type,
        starts_at=data.starts_at,
        ends_at=data.ends_at,
        article_count=data.article_count,
        user_id=admin.user.id,
        medium_id=data.medium_id,
        post_type=data.post_type,
    )
    return EditorialPlanResponse.model_validate(result["plan"])


@router.get("/blog-topics", response_model=BlogTopicListResponse)
def list_blog_topics(
    scope: Literal["website", "medium"],
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
    view: Literal["pending", "articles"] = "pending",
    medium_id: int | None = Query(default=None, ge=1),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
) -> BlogTopicListResponse:
    return BlogTopicListResponse(**service.list_blog_topics(
        scope=scope, view=view, medium_id=medium_id, page=page, page_size=page_size,
    ))


@router.get("/websites/{website_id}/topics", response_model=EditorialTopicListResponse)
def list_editorial_topics(
    website_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
    status: str | None = None,
    scope: Literal["website", "medium"] | None = Query(default=None),
    medium_id: int | None = Query(default=None, ge=1),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
) -> EditorialTopicListResponse:
    return EditorialTopicListResponse(
        **service.list_topics(
            website_id,
            status=status,
            scope=scope,
            medium_id=medium_id,
            page=page,
            page_size=page_size,
        )
    )


@router.post(
    "/websites/{website_id}/topics",
    response_model=EditorialTopicResponse,
    dependencies=[Depends(require_csrf)],
)
def create_editorial_topic(
    website_id: int,
    data: EditorialTopicCreateRequest,
    admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
) -> EditorialTopicResponse:
    return EditorialTopicResponse.model_validate(
        service.create_topic(website_id, data.model_dump(), user_id=admin.user.id)
    )


@router.post(
    "/websites/{website_id}/topics/suggest",
    response_model=TopicSuggestResponse,
    dependencies=[Depends(require_csrf)],
)
def suggest_editorial_topics(
    website_id: int,
    data: TopicSuggestRequest,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
) -> TopicSuggestResponse:
    return TopicSuggestResponse.model_validate(
        service.suggest_topics(
            website_id,
            post_type=data.post_type,
            medium_id=data.medium_id,
            count=data.count,
            seed_hint=data.seed_hint,
        )
    )


@router.patch(
    "/websites/{website_id}/topics/{topic_id}",
    response_model=EditorialTopicResponse,
    dependencies=[Depends(require_csrf)],
)
def update_editorial_topic(
    website_id: int,
    topic_id: int,
    data: EditorialTopicUpdateRequest,
    admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
) -> EditorialTopicResponse:
    return EditorialTopicResponse.model_validate(
        service.update_topic(
            website_id,
            topic_id,
            data.model_dump(exclude_unset=True),
            user_id=admin.user.id,
        )
    )


@router.delete(
    "/websites/{website_id}/topics/{topic_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf)],
)
def delete_editorial_topic(
    website_id: int,
    topic_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
) -> Response:
    service.delete_topic(website_id, topic_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/websites/{website_id}/topics/{topic_id}/brief",
    response_model=EditorialTopicResponse,
    dependencies=[Depends(require_csrf)],
)
def generate_editorial_topic_brief(
    website_id: int,
    topic_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
) -> EditorialTopicResponse:
    return EditorialTopicResponse.model_validate(service.generate_topic_brief(website_id, topic_id))


@router.get("/websites/{website_id}/articles", response_model=ArticleListResponse)
def list_editorial_articles(
    website_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
    scope: Literal["website", "medium"] | None = Query(default=None),
    medium_id: int | None = Query(default=None, ge=1),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
) -> ArticleListResponse:
    return ArticleListResponse(
        **service.list_articles(
            website_id,
            scope=scope,
            medium_id=medium_id,
            page=page,
            page_size=page_size,
        )
    )


@router.get("/websites/{website_id}/keyword-usage", response_model=KeywordUsageCheckResponse)
def check_editorial_keyword_usage(
    website_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
    keyword: str = Query(..., min_length=1, max_length=255),
    exclude_article_id: int | None = Query(default=None, ge=1),
    exclude_topic_id: int | None = Query(default=None, ge=1),
    scope: Literal["website", "medium"] | None = Query(default=None),
) -> KeywordUsageCheckResponse:
    return KeywordUsageCheckResponse(
        **service.check_keyword_usage(
            website_id,
            keyword,
            exclude_article_id=exclude_article_id,
            exclude_topic_id=exclude_topic_id,
            scope=scope,
        )
    )


@router.post(
    "/websites/{website_id}/topics/{topic_id}/article",
    response_model=ArticleResponse,
    dependencies=[Depends(require_csrf)],
)
def create_article_workspace(
    website_id: int,
    topic_id: int,
    admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
) -> ArticleResponse:
    return ArticleResponse.model_validate(
        service.create_article(website_id, topic_id, user_id=admin.user.id)
    )


@router.get("/websites/{website_id}/articles/{article_id}", response_model=ArticleResponse)
def get_editorial_article(
    website_id: int,
    article_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
) -> ArticleResponse:
    return ArticleResponse.model_validate(service.get_article(website_id, article_id))


@router.post(
    "/websites/{website_id}/articles/{article_id}/reject",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf)],
)
def reject_editorial_article(
    website_id: int,
    article_id: int,
    admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
) -> Response:
    service.reject_article(website_id, article_id, user_id=admin.user.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/websites/{website_id}/articles/{article_id}/generation",
    response_model=AiGenerationJobResponse | None,
)
def get_editorial_article_generation(
    website_id: int,
    article_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[AiGenerationService, Depends(get_ai_generation_service)],
) -> AiGenerationJobResponse | None:
    return service.get_article_generation(website_id, article_id)


@router.post(
    "/websites/{website_id}/articles/{article_id}/generate",
    response_model=AiGenerationJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_csrf)],
)
def generate_editorial_article(
    website_id: int,
    article_id: int,
    request: Request,
    admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[AiGenerationService, Depends(get_ai_generation_service)],
    payload: Annotated[GenerateArticleRequest | None, Body()] = None,
) -> AiGenerationJobResponse:
    return service.enqueue_article_generation(
        website_id,
        article_id,
        provider_id=(payload.provider_id if payload else None),
        user_id=admin.user.id,
        ip_address=extract_client_ip(request),
        ending_section=payload.ending_section if payload else None,
        force_regenerate=bool(payload.force_regenerate if payload else False),
    )


@router.post(
    "/websites/{website_id}/articles/{article_id}/fix-with-ai",
    response_model=AiGenerationJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_csrf)],
)
def fix_blog_article(
    website_id: int,
    article_id: int,
    request: Request,
    admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[AiGenerationService, Depends(get_ai_generation_service)],
    payload: Annotated[GenerateArticleRequest | None, Body()] = None,
) -> AiGenerationJobResponse:
    return service.enqueue_article_generation(
        website_id, article_id, provider_id=payload.provider_id if payload else None,
        user_id=admin.user.id, ip_address=extract_client_ip(request),
        ending_section=payload.ending_section if payload else None, fix_with_ai=True,
    )


@router.get(
    "/websites/{website_id}/articles/{article_id}/generation-links",
    response_model=BlogLinkSelectionResponse,
)
def get_blog_article_links(
    website_id: int,
    article_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[AiGenerationService, Depends(get_ai_generation_service)],
) -> BlogLinkSelectionResponse:
    return BlogLinkSelectionResponse.model_validate(
        service.blog_link_selection(website_id, article_id)
    )


@router.put(
    "/websites/{website_id}/articles/{article_id}/generation-links",
    response_model=BlogLinkSelectionResponse,
    dependencies=[Depends(require_csrf)],
)
def save_blog_article_links(
    website_id: int,
    article_id: int,
    data: BlogLinkSelectionRequest,
    admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[AiGenerationService, Depends(get_ai_generation_service)],
) -> BlogLinkSelectionResponse:
    return BlogLinkSelectionResponse.model_validate(service.blog_link_selection(
        website_id, article_id, selection=(data.page_ids, data.blog_ids), user_id=admin.user.id,
    ))


@router.put(
    "/websites/{website_id}/articles/{article_id}",
    response_model=ArticleResponse,
    dependencies=[Depends(require_csrf)],
)
def save_editorial_article(
    website_id: int,
    article_id: int,
    data: ArticleSaveRequest,
    admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
) -> ArticleResponse:
    return ArticleResponse.model_validate(
        service.save_article(
            website_id,
            article_id,
            data.model_dump(),
            user_id=admin.user.id,
        )
    )


@router.post(
    "/websites/{website_id}/articles/{article_id}/generate-image",
    response_model=EditorialArticleImageResponse,
    status_code=status.HTTP_201_CREATED,
)
def generate_editorial_article_image(
    website_id: int,
    article_id: int,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
    payload: Annotated[EditorialArticleImageRequest | None, Body()] = None,
) -> EditorialArticleImageResponse:
    req = payload or EditorialArticleImageRequest()
    return EditorialArticleImageResponse.model_validate(
        service.generate_article_image(
            website_id,
            article_id,
            prompt=req.prompt,
            target=req.target,
            alt_text=req.alt_text,
            user_id=admin.user.id,
        )
    )


@router.post(
    "/websites/{website_id}/articles/{article_id}/approve",
    response_model=ArticleResponse,
    dependencies=[Depends(require_csrf)],
)
def approve_editorial_article(
    website_id: int,
    article_id: int,
    admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
) -> ArticleResponse:
    return ArticleResponse.model_validate(
        service.approve_article(website_id, article_id, user_id=admin.user.id)
    )


@router.post(
    "/websites/{website_id}/articles/{article_id}/publish/{profile_id}",
    response_model=ArticlePublishQueueResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_csrf)],
)
def publish_editorial_article(
    website_id: int,
    article_id: int,
    profile_id: int,
    data: ArticlePublishRequest,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[ArticlePublishingService, Depends(get_article_publishing_service)],
) -> ArticlePublishQueueResponse:
    return service.enqueue_publication(
        website_id,
        article_id,
        profile_id,
        requested_status=data.requested_status,
        available_at=data.scheduled_at,
        featured_image_id=data.featured_image_id,
    )


@router.get(
    "/publication-jobs/{job_id}",
    response_model=ArticlePublicationJobResponse,
)
def get_article_publication_job(
    job_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[ArticlePublishingService, Depends(get_article_publishing_service)],
) -> ArticlePublicationJobResponse:
    return service.get_job(job_id)


@router.get(
    "/websites/{website_id}/articles/{article_id}/publication-jobs",
    response_model=list[ArticlePublicationJobResponse],
)
def list_article_publication_jobs(
    website_id: int,
    article_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[ArticlePublishingService, Depends(get_article_publishing_service)],
) -> list[ArticlePublicationJobResponse]:
    return [
        ArticlePublicationJobResponse.model_validate(job)
        for job in service.list_article_jobs(website_id, article_id)
    ]


@router.post(
    "/publication-jobs/{job_id}/retry",
    response_model=ArticlePublicationJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_csrf)],
)
def retry_article_publication_job(
    job_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[ArticlePublishingService, Depends(get_article_publishing_service)],
) -> ArticlePublicationJobResponse:
    return service.retry_job(job_id)


@router.get(
    "/websites/{website_id}/articles/{article_id}/validation",
    response_model=SeoValidationResult,
)
def validate_editorial_article(
    website_id: int,
    article_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
) -> SeoValidationResult:
    return SeoValidationResult(**service.validate_article(website_id, article_id))


@router.get(
    "/websites/{website_id}/articles/{article_id}/revisions",
    response_model=list[ArticleRevisionResponse],
)
def list_article_revisions(
    website_id: int,
    article_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
) -> list[ArticleRevisionResponse]:
    return [
        ArticleRevisionResponse.model_validate(row)
        for row in service.list_revisions(website_id, article_id)
    ]


@router.get(
    "/websites/{website_id}/articles/{article_id}/sources",
    response_model=list[ArticleSourceResponse],
)
def list_article_sources(
    website_id: int,
    article_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
) -> list[ArticleSourceResponse]:
    return [
        ArticleSourceResponse.model_validate(row)
        for row in service.list_sources(website_id, article_id)
    ]


@router.post(
    "/websites/{website_id}/articles/{article_id}/sources",
    response_model=ArticleSourceResponse,
    dependencies=[Depends(require_csrf)],
)
def add_article_source(
    website_id: int,
    article_id: int,
    data: ArticleSourceCreateRequest,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
) -> ArticleSourceResponse:
    return ArticleSourceResponse.model_validate(
        service.add_source(
            website_id,
            article_id,
            source_url=str(data.source_url) if data.source_url else None,
            reference_notes=data.reference_notes,
        )
    )


@router.get(
    "/websites/{website_id}/articles/{article_id}/links",
    response_model=list[ArticleLinkResponse],
)
def list_article_links(
    website_id: int,
    article_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
) -> list[ArticleLinkResponse]:
    return [
        ArticleLinkResponse.model_validate(row)
        for row in service.list_links(website_id, article_id)
    ]


@router.post(
    "/websites/{website_id}/articles/{article_id}/links/recommend",
    response_model=list[ArticleLinkResponse],
    dependencies=[Depends(require_csrf)],
)
def recommend_article_links(
    website_id: int,
    article_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
) -> list[ArticleLinkResponse]:
    return [
        ArticleLinkResponse.model_validate(row)
        for row in service.recommend_internal_links(website_id, article_id)
    ]


@router.get(
    "/websites/{website_id}/articles/{article_id}/publications",
    response_model=list[ArticlePublicationResponse],
)
def list_article_publications(
    website_id: int,
    article_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
) -> list[ArticlePublicationResponse]:
    return [
        ArticlePublicationResponse.model_validate(row)
        for row in service.list_publication_records(website_id, article_id)
    ]


@router.post(
    "/websites/{website_id}/articles/{article_id}/manual-publication",
    response_model=ArticlePublicationResponse,
    dependencies=[Depends(require_csrf)],
)
def record_manual_article_publication(
    website_id: int,
    article_id: int,
    data: ManualArticlePublishRequest,
    admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[EditorialService, Depends(get_editorial_service)],
) -> ArticlePublicationResponse:
    record = service.record_manual_publication(
        website_id,
        article_id,
        str(data.published_url),
        user_id=admin.user.id,
    )
    return ArticlePublicationResponse.model_validate(record)
