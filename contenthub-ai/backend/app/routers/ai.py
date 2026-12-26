from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Depends, Query, Request, Response, status

from app.config import Settings
from app.core.dependencies import (
    extract_client_ip,
    get_ai_generation_service,
    get_ai_management_service,
    get_ai_repo,
    get_app_settings,
    get_knowledge_profile_service,
    get_prompt_manager_service,
    get_settings_repo,
    get_settings_service,
    require_admin,
    require_csrf,
)
from app.repositories.ai_repo import AiRepositoryProtocol
from app.repositories.settings_repo import SettingsRepositoryProtocol
from app.schemas.ai import (
    AiFunctionResponse,
    AiFunctionUpdateRequest,
    AiGenerationJobListResponse,
    AiGenerationJobResponse,
    AiGenerationLogListResponse,
    AiPromptLogDetailResponse,
    AiProviderCreateRequest,
    AiProviderModelsResponse,
    AiProviderResponse,
    AiProviderTestRequest,
    AiProviderTestResponse,
    AiProviderUpdateRequest,
    AiUsageSummaryResponse,
    CacheInvalidateRequest,
    CacheStatsResponse,
    KnowledgeProfileGenerateRequest,
    KnowledgeProfileResponse,
    KnowledgeProfileRevisionResponse,
    KnowledgeProfileUpdateRequest,
    LocalAiHealthResponse,
    PromptPreviewRequest,
    PromptPreviewResponse,
    PromptTemplateCreateRequest,
    PromptTemplateResponse,
    PromptTemplateRevisionResponse,
    PromptTemplateUpdateRequest,
    WebFetchSettingsResponse,
    WebFetchSettingsUpdateRequest,
    WebFetchTestRequest,
    WebFetchTestResponse,
)
from app.schemas.common import MessageResponse
from app.schemas.settings import SettingUpdateItem
from app.services.ai.generation_service import AiGenerationService
from app.services.ai.knowledge_service import KnowledgeProfileService
from app.services.ai.localai import LocalAiProvider
from app.services.ai.management_service import AiManagementService
from app.services.ai.prompt_service import PromptManagerService
from app.services.auth_service import AuthenticatedSession
from app.services.settings_service import SettingsService
from app.services.web_fetch_service import (
    WebFetchError,
    WebFetchService,
    clear_web_fetch_caches,
    get_effective_web_fetch_config,
    resolve_localai_runtime_config,
)

router = APIRouter(tags=["AI Management"])


@router.get("/ai/functions", response_model=list[AiFunctionResponse])
def list_ai_functions(
    response: Response,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[AiManagementService, Depends(get_ai_management_service)],
) -> list[AiFunctionResponse]:
    response.headers["Cache-Control"] = "no-store"
    return service.list_functions()


@router.patch("/ai/functions", response_model=list[AiFunctionResponse])
def update_ai_functions(
    payload: AiFunctionUpdateRequest,
    request: Request,
    response: Response,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[AiManagementService, Depends(get_ai_management_service)],
) -> list[AiFunctionResponse]:
    response.headers["Cache-Control"] = "no-store"
    return service.update_functions(
        payload, user_id=admin.user.id, ip_address=extract_client_ip(request)
    )


# ==============================================================================
# Gemini Provider Configuration, Connection Testing & Model Selection
# ==============================================================================
@router.get("/ai/providers", response_model=list[AiProviderResponse])
def list_ai_providers(
    response: Response,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[AiManagementService, Depends(get_ai_management_service)],
) -> list[AiProviderResponse]:
    response.headers["Cache-Control"] = "no-store"
    return service.list_providers()


@router.post(
    "/ai/providers",
    response_model=AiProviderResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_ai_provider(
    payload: AiProviderCreateRequest,
    request: Request,
    response: Response,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[AiManagementService, Depends(get_ai_management_service)],
) -> AiProviderResponse:
    response.headers["Cache-Control"] = "no-store"
    return service.create_provider(
        payload, user_id=admin.user.id, ip_address=extract_client_ip(request)
    )


@router.patch("/ai/providers/{provider_id}", response_model=AiProviderResponse)
def update_ai_provider(
    provider_id: int,
    payload: AiProviderUpdateRequest,
    request: Request,
    response: Response,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[AiManagementService, Depends(get_ai_management_service)],
) -> AiProviderResponse:
    response.headers["Cache-Control"] = "no-store"
    return service.update_provider(
        provider_id, payload, user_id=admin.user.id, ip_address=extract_client_ip(request)
    )


@router.delete("/ai/providers/{provider_id}", response_model=MessageResponse)
def delete_ai_provider(
    provider_id: int,
    request: Request,
    response: Response,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[AiManagementService, Depends(get_ai_management_service)],
) -> MessageResponse:
    response.headers["Cache-Control"] = "no-store"
    return service.delete_provider(
        provider_id, user_id=admin.user.id, ip_address=extract_client_ip(request)
    )


@router.post("/ai/providers/{provider_id}/test", response_model=AiProviderTestResponse)
def test_ai_provider(
    provider_id: int,
    request: Request,
    response: Response,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[AiManagementService, Depends(get_ai_management_service)],
    payload: Annotated[AiProviderTestRequest | None, Body()] = None,
) -> AiProviderTestResponse:
    response.headers["Cache-Control"] = "no-store"
    req = payload or AiProviderTestRequest()
    return service.test_provider(
        provider_id,
        verify_generation=req.verify_generation,
        user_id=admin.user.id,
        ip_address=extract_client_ip(request),
    )


@router.get("/ai/providers/{provider_id}/models", response_model=AiProviderModelsResponse)
def list_ai_provider_models(
    provider_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[AiManagementService, Depends(get_ai_management_service)],
    refresh: bool = Query(default=True),
) -> AiProviderModelsResponse:
    return service.list_provider_models(provider_id, refresh=refresh)


# ==============================================================================
# Website Knowledge Profile
# ==============================================================================
@router.get("/websites/{website_id}/knowledge-profile", response_model=KnowledgeProfileResponse)
def get_website_knowledge_profile(
    website_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[KnowledgeProfileService, Depends(get_knowledge_profile_service)],
) -> KnowledgeProfileResponse:
    return service.get_profile(website_id)


@router.patch("/websites/{website_id}/knowledge-profile", response_model=KnowledgeProfileResponse)
def update_website_knowledge_profile(
    website_id: int,
    payload: KnowledgeProfileUpdateRequest,
    request: Request,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[KnowledgeProfileService, Depends(get_knowledge_profile_service)],
) -> KnowledgeProfileResponse:
    return service.update_profile(
        website_id, payload, user_id=admin.user.id, ip_address=extract_client_ip(request)
    )


@router.post(
    "/websites/{website_id}/knowledge-profile/generate",
    response_model=KnowledgeProfileResponse,
)
def generate_website_knowledge_profile(
    website_id: int,
    request: Request,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[KnowledgeProfileService, Depends(get_knowledge_profile_service)],
    payload: Annotated[KnowledgeProfileGenerateRequest | None, Body()] = None,
) -> KnowledgeProfileResponse:
    req = payload or KnowledgeProfileGenerateRequest()
    return service.generate_profile(
        website_id, req, user_id=admin.user.id, ip_address=extract_client_ip(request)
    )


@router.get(
    "/websites/{website_id}/knowledge-profile/revisions",
    response_model=list[KnowledgeProfileRevisionResponse],
)
def list_website_knowledge_revisions(
    website_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[KnowledgeProfileService, Depends(get_knowledge_profile_service)],
) -> list[KnowledgeProfileRevisionResponse]:
    return service.list_revisions(website_id)


# ==============================================================================
# Prompt Manager
# ==============================================================================
@router.get("/ai/prompts", response_model=list[PromptTemplateResponse])
def list_prompts(
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[PromptManagerService, Depends(get_prompt_manager_service)],
    task_type: str | None = Query(default=None, max_length=64),
    website_id: int | None = Query(default=None, ge=1),
    social_profile_id: int | None = Query(default=None, ge=1),
) -> list[PromptTemplateResponse]:
    return service.list_prompts(
        task_type=task_type, website_id=website_id, social_profile_id=social_profile_id
    )


@router.post(
    "/ai/prompts",
    response_model=PromptTemplateResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_prompt(
    payload: PromptTemplateCreateRequest,
    request: Request,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[PromptManagerService, Depends(get_prompt_manager_service)],
) -> PromptTemplateResponse:
    return service.create_prompt(
        payload, user_id=admin.user.id, ip_address=extract_client_ip(request)
    )


@router.patch("/ai/prompts/{prompt_id}", response_model=PromptTemplateResponse)
def update_prompt(
    prompt_id: int,
    payload: PromptTemplateUpdateRequest,
    request: Request,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[PromptManagerService, Depends(get_prompt_manager_service)],
) -> PromptTemplateResponse:
    return service.update_prompt(
        prompt_id, payload, user_id=admin.user.id, ip_address=extract_client_ip(request)
    )


@router.delete("/ai/prompts/{prompt_id}", response_model=MessageResponse)
def delete_prompt(
    prompt_id: int,
    request: Request,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[PromptManagerService, Depends(get_prompt_manager_service)],
) -> MessageResponse:
    return service.delete_prompt(
        prompt_id, user_id=admin.user.id, ip_address=extract_client_ip(request)
    )


@router.post("/ai/prompts/{prompt_id}/preview", response_model=PromptPreviewResponse)
def preview_prompt(
    prompt_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[PromptManagerService, Depends(get_prompt_manager_service)],
    payload: Annotated[PromptPreviewRequest | None, Body()] = None,
) -> PromptPreviewResponse:
    return service.preview_prompt(prompt_id, payload or PromptPreviewRequest())


@router.get(
    "/ai/prompts/{prompt_id}/revisions",
    response_model=list[PromptTemplateRevisionResponse],
)
def list_prompt_revisions(
    prompt_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[PromptManagerService, Depends(get_prompt_manager_service)],
) -> list[PromptTemplateRevisionResponse]:
    return service.list_revisions(prompt_id)


# ==============================================================================
# Background AI Generation Jobs, Usage, History & Cache
# ==============================================================================
@router.get("/ai/jobs", response_model=AiGenerationJobListResponse)
def list_ai_jobs(
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[AiGenerationService, Depends(get_ai_generation_service)],
    website_id: int | None = Query(default=None, ge=1),
    status_filter: str | None = Query(default=None, alias="status", max_length=32),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> AiGenerationJobListResponse:
    return service.list_jobs(
        website_id=website_id, status=status_filter, page=page, page_size=page_size
    )


@router.get("/ai/jobs/{job_id}", response_model=AiGenerationJobResponse)
def get_ai_job(
    job_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[AiGenerationService, Depends(get_ai_generation_service)],
) -> AiGenerationJobResponse:
    return service.get_job(job_id)


@router.post(
    "/ai/jobs/{job_id}/retry",
    response_model=AiGenerationJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def retry_ai_job(
    job_id: int,
    request: Request,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[AiGenerationService, Depends(get_ai_generation_service)],
) -> AiGenerationJobResponse:
    return service.retry_job(
        job_id, user_id=admin.user.id, ip_address=extract_client_ip(request)
    )


@router.post("/ai/jobs/{job_id}/cancel", response_model=AiGenerationJobResponse)
def cancel_ai_job(
    job_id: int,
    request: Request,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[AiGenerationService, Depends(get_ai_generation_service)],
) -> AiGenerationJobResponse:
    return service.cancel_job(
        job_id, user_id=admin.user.id, ip_address=extract_client_ip(request)
    )


@router.get("/ai/usage", response_model=AiUsageSummaryResponse)
def get_ai_usage(
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[AiManagementService, Depends(get_ai_management_service)],
) -> AiUsageSummaryResponse:
    return service.get_usage_summary()


@router.get("/ai/history", response_model=AiGenerationLogListResponse)
def list_ai_history(
    response: Response,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[AiManagementService, Depends(get_ai_management_service)],
    website_id: int | None = Query(default=None, ge=1),
    provider_id: int | None = Query(default=None, ge=1),
    task_type: str | None = Query(default=None, max_length=64),
    status_filter: str | None = Query(default=None, alias="status", max_length=32),
    model_search: str | None = Query(default=None, min_length=1, max_length=120),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
) -> AiGenerationLogListResponse:
    response.headers["Cache-Control"] = "no-store"
    return service.list_history(
        website_id=website_id,
        provider_id=provider_id,
        task_type=task_type,
        status=status_filter,
        model_search=model_search,
        page=page,
        page_size=page_size,
    )


@router.get("/ai/prompt-logs/{log_id}", response_model=AiPromptLogDetailResponse)
def get_ai_prompt_log_detail(
    log_id: int,
    response: Response,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[AiManagementService, Depends(get_ai_management_service)],
) -> AiPromptLogDetailResponse:
    response.headers["Cache-Control"] = "no-store"
    return service.get_prompt_log_detail(log_id)


@router.get("/ai/history/export")
def export_ai_history_csv(
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[AiManagementService, Depends(get_ai_management_service)],
    website_id: int | None = Query(default=None, ge=1),
    provider_id: int | None = Query(default=None, ge=1),
    task_type: str | None = Query(default=None, max_length=64),
    status_filter: str | None = Query(default=None, alias="status", max_length=32),
) -> Response:
    csv_text = service.export_history_csv(
        website_id=website_id,
        provider_id=provider_id,
        task_type=task_type,
        status=status_filter,
    )
    return Response(
        content=csv_text,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="contenthub-ai-history.csv"'},
    )


@router.get("/ai/cache/stats", response_model=CacheStatsResponse)
def get_ai_cache_stats(
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[AiManagementService, Depends(get_ai_management_service)],
    website_id: int | None = Query(default=None, ge=1),
) -> CacheStatsResponse:
    return service.get_cache_stats(website_id=website_id)


@router.post("/ai/cache/invalidate", response_model=MessageResponse)
def invalidate_ai_cache(
    request: Request,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[AiManagementService, Depends(get_ai_management_service)],
    payload: Annotated[CacheInvalidateRequest | None, Body()] = None,
) -> MessageResponse:
    removed = service.invalidate_cache(
        payload or CacheInvalidateRequest(),
        user_id=admin.user.id,
        ip_address=extract_client_ip(request),
    )
    return MessageResponse(message=f"Cleared {removed} cached response(s).")


# ==============================================================================
# LocalAI Health & Centralized Web Fetch Settings / Testing
# ==============================================================================
@router.get("/ai/localai/health", response_model=LocalAiHealthResponse)
def get_localai_health(
    response: Response,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    ai_repo: Annotated[AiRepositoryProtocol, Depends(get_ai_repo)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> LocalAiHealthResponse:
    response.headers["Cache-Control"] = "no-store"
    try:
        cfg = resolve_localai_runtime_config(None, settings, ai_repo=ai_repo)
    except WebFetchError as exc:
        if exc.code == "LOCALAI_NOT_CONFIGURED":
            return LocalAiHealthResponse(
                enabled=False,
                source="unconfigured",
                base_url=settings.localai_base_url,
                selected_model=settings.localai_model or None,
                error_code=exc.code,
                error_detail=exc.detail,
            )
        return LocalAiHealthResponse(
            enabled=True,
            source="database",
            base_url=settings.localai_base_url,
            error_code=exc.code,
            error_detail=exc.detail,
        )

    health = LocalAiProvider().check_health(
        base_url=cfg["base_url"],
        api_key=cfg["api_key"],
        timeout_seconds=min(cfg["timeout_seconds"], 15),
    )
    return LocalAiHealthResponse(
        enabled=True,
        provider_type=cfg["provider_type"],
        source=cfg["source"],
        reachable=bool(health["reachable"]),
        ready=bool(health["ready"]),
        authenticated=bool(health["authenticated"]),
        base_url=health["base_url"],
        selected_model=cfg["model_name"],
        request_timeout_seconds=cfg["timeout_seconds"],
        latency_ms=health["latency_ms"],
        models=list(health["models"]),
        error_code=health["error_code"],
        error_detail=health["error_detail"],
    )


@router.get("/ai/web-fetch/settings", response_model=WebFetchSettingsResponse)
def get_web_fetch_settings(
    response: Response,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    settings_repo: Annotated[SettingsRepositoryProtocol, Depends(get_settings_repo)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> WebFetchSettingsResponse:
    response.headers["Cache-Control"] = "no-store"
    cfg = get_effective_web_fetch_config(None, settings, settings_repo=settings_repo)
    return WebFetchSettingsResponse(
        enabled=cfg.enabled,
        playwright_fallback=cfg.playwright_fallback,
        timeout_seconds=cfg.timeout_seconds,
        cache_ttl_seconds=cfg.cache_ttl_seconds,
        max_content_size=cfg.max_content_size,
    )


@router.put("/ai/web-fetch/settings", response_model=WebFetchSettingsResponse)
def update_web_fetch_settings(
    payload: WebFetchSettingsUpdateRequest,
    request: Request,
    response: Response,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    settings_repo: Annotated[SettingsRepositoryProtocol, Depends(get_settings_repo)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    settings_service: Annotated[SettingsService, Depends(get_settings_service)],
) -> WebFetchSettingsResponse:
    response.headers["Cache-Control"] = "no-store"
    settings_service.bulk_update(
        updates=[
            SettingUpdateItem(key="web_fetch.enabled", value=payload.enabled),
            SettingUpdateItem(
                key="web_fetch.playwright_fallback", value=payload.playwright_fallback
            ),
            SettingUpdateItem(
                key="web_fetch.timeout_seconds", value=payload.timeout_seconds
            ),
            SettingUpdateItem(
                key="web_fetch.cache_ttl_seconds", value=payload.cache_ttl_seconds
            ),
            SettingUpdateItem(
                key="web_fetch.max_content_size", value=payload.max_content_size
            ),
        ],
        user_id=admin.user.id,
        ip_address=extract_client_ip(request),
    )
    clear_web_fetch_caches()
    cfg = get_effective_web_fetch_config(None, settings, settings_repo=settings_repo)
    return WebFetchSettingsResponse(
        enabled=cfg.enabled,
        playwright_fallback=cfg.playwright_fallback,
        timeout_seconds=cfg.timeout_seconds,
        cache_ttl_seconds=cfg.cache_ttl_seconds,
        max_content_size=cfg.max_content_size,
    )


@router.post("/ai/web-fetch/test", response_model=WebFetchTestResponse)
def test_web_fetch(
    payload: WebFetchTestRequest,
    response: Response,
    _admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    ai_repo: Annotated[AiRepositoryProtocol, Depends(get_ai_repo)],
    settings_repo: Annotated[SettingsRepositoryProtocol, Depends(get_settings_repo)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> WebFetchTestResponse:
    response.headers["Cache-Control"] = "no-store"
    service = WebFetchService(
        db=None,
        settings=settings,
        ai_repo=ai_repo,
        settings_repo=settings_repo,
    )
    try:
        result = service.fetch_and_analyze(
            payload.url,
            instructions=payload.instructions,
            expect_json=payload.expect_json,
            use_tool_calling=payload.use_tool_calling,
            bypass_cache=payload.bypass_cache,
            force_playwright=payload.force_playwright,
        )
        return WebFetchTestResponse(
            ok=result.error_code is None,
            requested_url=result.page.requested_url,
            http_status=result.page.http_status,
            final_url=result.page.final_url,
            fetch_method=result.page.fetch_method,
            cached=result.page.cached,
            ai_cached=result.ai_cached,
            title=result.page.title or None,
            meta_description=result.page.meta_description or None,
            extracted_content_preview=result.page.content_preview or None,
            localai_response=result.localai_response,
            json_output=result.json_output,
            model_name=result.model_name,
            tool_calls_used=result.tool_calls_used,
            fetch_duration_ms=result.page.duration_ms,
            ai_duration_ms=result.ai_duration_ms,
            total_duration_ms=result.total_duration_ms,
            error_code=result.error_code,
            error_detail=result.error_detail,
        )
    except WebFetchError as exc:
        return WebFetchTestResponse(
            ok=False,
            requested_url=payload.url.strip(),
            http_status=exc.http_status,
            final_url=exc.final_url,
            fetch_method=exc.fetch_method,
            error_code=exc.code,
            error_detail=exc.detail,
        )
    finally:
        service.close()
