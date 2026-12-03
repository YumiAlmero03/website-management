from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import PaginationMeta


class SearchConsoleMetricResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    metric_date: date
    query: str | None
    page_url: str | None
    country: str | None
    device: str | None
    clicks: int
    impressions: int
    ctr: float
    average_position: float
    retrieved_at: datetime


class SearchConsolePerformanceResponse(BaseModel):
    website_id: int
    property_url: str
    date_range: str
    start_date: date
    end_date: date
    cached: bool
    state: Literal["data", "no_data", "not_loaded"]
    retrieved_at: datetime | None
    incomplete_data_note: str
    items: list[SearchConsoleMetricResponse]
    meta: PaginationMeta


class KeywordOpportunityResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    website_id: int
    keyword: str
    opportunity_type: str
    target_url: str | None
    score: float
    evidence_json: dict[str, Any]
    status: str
    last_computed_at: datetime
    created_at: datetime
    updated_at: datetime


class KeywordOpportunityListResponse(BaseModel):
    items: list[KeywordOpportunityResponse]
    meta: PaginationMeta
    score_disclaimer: str


class KeywordOpportunityStatusRequest(BaseModel):
    status: Literal["accepted", "saved", "dismissed"]


class KeywordResearchRequest(BaseModel):
    keyword: str = Field(min_length=2, max_length=255)


class KeywordResearchItem(BaseModel):
    keyword: str
    normalized_keyword: str
    search_intent: str
    source: str
    target_url: str | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)


class KeywordResearchResponse(BaseModel):
    website_id: int
    items: list[KeywordResearchItem]
    provider: str
    notice: str


class GoogleTrendsItem(BaseModel):
    keyword: str
    published_at: str | None = None


class GoogleTrendsResponse(BaseModel):
    website_id: int
    geo: str
    items: list[GoogleTrendsItem]
    source: str
    notice: str


class CannibalizationItem(BaseModel):
    keyword: str
    similarity: int
    search_intents: list[str]
    competing_urls: list[dict[str, str]]
    search_console_evidence: list[dict[str, Any]]
    mapping_evidence: str
    recommended_target_url: str | None
    recommendation: str
    status: str


class CannibalizationResponse(BaseModel):
    website_id: int
    items: list[CannibalizationItem]
    notice: str


class ContentGapItem(BaseModel):
    topic: str
    search_intent: str
    type: str
    evidence: dict[str, Any]


class ContentGapResponse(BaseModel):
    website_id: int
    items: list[ContentGapItem]
    notice: str
