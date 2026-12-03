from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.core.dependencies import (
    get_search_console_research_service,
    require_admin,
    require_csrf,
)
from app.schemas.seo import (
    CannibalizationResponse,
    ContentGapResponse,
    GoogleTrendsResponse,
    KeywordOpportunityListResponse,
    KeywordOpportunityResponse,
    KeywordOpportunityStatusRequest,
    KeywordResearchRequest,
    KeywordResearchResponse,
    SearchConsolePerformanceResponse,
)
from app.services.auth_service import AuthenticatedSession
from app.services.seo.research_service import SearchConsoleResearchService

router = APIRouter(prefix="/seo", tags=["SEO Research"])


@router.get(
    "/websites/{website_id}/search-console",
    response_model=SearchConsolePerformanceResponse,
)
def search_console_performance(
    website_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[SearchConsoleResearchService, Depends(get_search_console_research_service)],
    range_key: Annotated[str, Query(alias="range")] = "28d",
    start_date: date | None = None,
    end_date: date | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=100, ge=1, le=250),
) -> SearchConsolePerformanceResponse:
    return SearchConsolePerformanceResponse(
        **service.get_performance(
            website_id,
            range_key=range_key,
            start_date=start_date,
            end_date=end_date,
            page=page,
            page_size=page_size,
        )
    )


@router.post(
    "/websites/{website_id}/search-console/refresh",
    response_model=SearchConsolePerformanceResponse,
)
def refresh_search_console_performance(
    website_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[SearchConsoleResearchService, Depends(get_search_console_research_service)],
    range_key: Annotated[str, Query(alias="range")] = "28d",
    start_date: date | None = None,
    end_date: date | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=100, ge=1, le=250),
) -> SearchConsolePerformanceResponse:
    return SearchConsolePerformanceResponse(
        **service.get_performance(
            website_id,
            range_key=range_key,
            start_date=start_date,
            end_date=end_date,
            refresh=True,
            page=page,
            page_size=page_size,
        )
    )


@router.get(
    "/websites/{website_id}/opportunities",
    response_model=KeywordOpportunityListResponse,
)
def list_keyword_opportunities(
    website_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[SearchConsoleResearchService, Depends(get_search_console_research_service)],
    status: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
) -> KeywordOpportunityListResponse:
    return KeywordOpportunityListResponse(
        **service.list_opportunities(website_id, status=status, page=page, page_size=page_size)
    )


@router.post(
    "/websites/{website_id}/opportunities/recompute",
    response_model=KeywordOpportunityListResponse,
)
def recompute_keyword_opportunities(
    website_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[SearchConsoleResearchService, Depends(get_search_console_research_service)],
    range_key: Annotated[str, Query(alias="range")] = "90d",
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
) -> KeywordOpportunityListResponse:
    return KeywordOpportunityListResponse(
        **service.compute_opportunities(
            website_id, range_key=range_key, page=page, page_size=page_size
        )
    )


@router.patch(
    "/websites/{website_id}/opportunities/{opportunity_id}",
    response_model=KeywordOpportunityResponse,
)
def update_keyword_opportunity(
    website_id: int,
    opportunity_id: int,
    data: KeywordOpportunityStatusRequest,
    _admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[SearchConsoleResearchService, Depends(get_search_console_research_service)],
) -> KeywordOpportunityResponse:
    return KeywordOpportunityResponse.model_validate(
        service.update_opportunity_status(website_id, opportunity_id, data.status)
    )


@router.post(
    "/websites/{website_id}/keyword-research",
    response_model=KeywordResearchResponse,
)
def research_keyword(
    website_id: int,
    data: KeywordResearchRequest,
    _admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[SearchConsoleResearchService, Depends(get_search_console_research_service)],
) -> KeywordResearchResponse:
    return KeywordResearchResponse(**service.research_keyword(website_id, data.keyword))


@router.get(
    "/websites/{website_id}/trends",
    response_model=GoogleTrendsResponse,
)
def google_trends(
    website_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[SearchConsoleResearchService, Depends(get_search_console_research_service)],
    geo: str = Query(default="US", pattern=r"^[A-Za-z]{2}$"),
) -> GoogleTrendsResponse:
    return GoogleTrendsResponse(**service.google_trends(website_id, geo))


@router.get(
    "/websites/{website_id}/cannibalization",
    response_model=CannibalizationResponse,
)
def possible_cannibalization(
    website_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[SearchConsoleResearchService, Depends(get_search_console_research_service)],
) -> CannibalizationResponse:
    return CannibalizationResponse(**service.cannibalization(website_id))


@router.get(
    "/websites/{website_id}/content-gaps",
    response_model=ContentGapResponse,
)
def content_gaps(
    website_id: int,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[SearchConsoleResearchService, Depends(get_search_console_research_service)],
) -> ContentGapResponse:
    return ContentGapResponse(**service.content_gaps(website_id))
