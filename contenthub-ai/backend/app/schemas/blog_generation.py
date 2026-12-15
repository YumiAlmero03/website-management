from __future__ import annotations

from datetime import date, datetime, time
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

BlogCategorySource = Literal["manual", "website_scan"]
BlogCategoryApprovalStatus = Literal["approved", "suggested", "rejected"]


class BlogCategoryCreateRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=2, max_length=150)
    description: str | None = Field(default=None, max_length=500)
    is_enabled: bool = True


class BlogCategoryUpdateRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=2, max_length=150)
    description: str | None = Field(default=None, max_length=500)
    is_enabled: bool | None = None
    approval_status: BlogCategoryApprovalStatus | None = None


class BlogCategoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    website_id: int
    name: str
    normalized_name: str
    description: str | None = None
    source: BlogCategorySource = "manual"
    approval_status: BlogCategoryApprovalStatus = "approved"
    is_enabled: bool = True
    evidence_json: dict[str, Any] | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class BlogCategoryDiscoveryResponse(BaseModel):
    discovered_count: int
    skipped_existing_count: int
    used_localai: bool
    categories: list[BlogCategoryResponse] = Field(default_factory=list)


class BlogGenerationSettings(BaseModel):
    model_config = ConfigDict(from_attributes=True, str_strip_whitespace=True)

    posts: int = Field(default=1, ge=1, le=30)
    frequency: Literal["daily", "weekly", "monthly"] = "weekly"
    publication_time: time = time(9)
    automatic_generation_enabled: bool = False
    generation_day: int = Field(default=0, ge=0, le=6)
    generation_time: time = time(0)
    publishing_profile_id: int | None = Field(default=None, gt=0)
    article_language: str = Field(default="en", min_length=1, max_length=64)
    writing_instructions: str = Field(default="", max_length=4000)

    @field_validator("publication_time", "generation_time")
    @classmethod
    def local_minute(cls, value: time) -> time:
        if value.tzinfo is not None or value.second or value.microsecond:
            raise ValueError("Enter a local time in hours and minutes.")
        return value


class BlogGenerationSettingsResponse(BlogGenerationSettings):
    timezone: Literal["Asia/Manila"] = "Asia/Manila"


class BlogGenerationArticleResponse(BaseModel):
    id: int
    article_id: int | None
    topic_id: int
    planned_at: datetime
    scheduled_at: datetime | None
    actual_published_at: datetime | None
    primary_keyword: str
    seo_title: str
    blog_title: str
    status: str
    generation_status: str
    validation_status: str
    approval_status: str
    publishing_status: str
    keyword_status: str
    published_url: str | None
    google_index_status: str | None
    error_message: str | None
    eligible_for_approval: bool
    category_id: int | None = None
    category_name: str | None = None
    selection_reason: str | None = None
    research_audit: dict[str, Any] | None = None


class BlogGenerationWeekResponse(BaseModel):
    week_start: date
    week_end: date
    timezone: Literal["Asia/Manila"] = "Asia/Manila"
    unused_keyword_count: int
    planned_article_count: int
    pending_approval_count: int
    scheduled_article_count: int
    published_article_count: int
    shortage_count: int
    active_category_count: int = 0
    inventory_warning: str | None = None
    shortage_reasons: list[str] = Field(default_factory=list)
    rejected_candidates: list[dict[str, Any]] = Field(default_factory=list)
    available_categories: list[dict[str, Any]] = Field(default_factory=list)
    articles: list[BlogGenerationArticleResponse]


class BlogPreparationJobResponse(BaseModel):
    id: int
    status: str


class BlogApproveAllResponse(BaseModel):
    approved_count: int
    skipped_count: int
    errors: list[str]


class BlogPublicationTime(BaseModel):
    scheduled_at: datetime

    @field_validator("scheduled_at")
    @classmethod
    def requires_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("Include the publication time zone.")
        return value


class ArticleWebsiteBlogResponse(BaseModel):
    slot_id: int
    planned_at: datetime
    scheduled_at: datetime | None
    actual_published_at: datetime | None
    status: str
    error_message: str | None = None
