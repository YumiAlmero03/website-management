from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Annotated, Any, Literal

from pydantic import (
    AliasPath,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    field_validator,
    model_validator,
)

from app.models.base import ensure_utc
from app.schemas.ai import BannedWordViolationResponse, BlogEndingSection
from app.schemas.blog_generation import ArticleWebsiteBlogResponse
from app.schemas.common import PaginationMeta
from app.schemas.media import MediaAssetResponse

EditorialStatus = Literal[
    "idea",
    "planned",
    "in_progress",
    "draft",
    "pending_review",
    "needs_review",
    "awaiting_source_update",
    "approved",
    "scheduled",
    "published",
    "needs_update",
    "archived",
    "rejected",
]
SecondaryKeyword = Annotated[str, Field(min_length=1, max_length=255)]
MediumPostType = Literal["backlink_post", "random_post"]
ArticleScope = Literal["website", "medium"]


class EditorialSettings(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    primary_language: str = Field(default="en", min_length=2, max_length=32)
    secondary_languages: list[str] = Field(default_factory=list, max_length=10)
    target_country: str | None = Field(default=None, max_length=64)
    target_audience: str | None = Field(default=None, max_length=255)
    writing_tone: str | None = Field(default=None, max_length=120)
    content_categories: list[str] = Field(default_factory=list, max_length=30)
    default_article_length: int = Field(default=1200, ge=300, le=6000)
    articles_per_week: int = Field(default=2, ge=0, le=30)
    articles_per_month: int = Field(default=8, ge=0, le=100)
    publication_days: list[int] = Field(default_factory=list, max_length=7)
    publication_times: list[str] = Field(default_factory=list, max_length=7)
    default_author: str | None = Field(default=None, max_length=150)
    editorial_guidelines: str | None = Field(default=None, max_length=8000)
    restricted_topics: list[str] = Field(default_factory=list, max_length=50)
    required_disclaimers: list[str] = Field(default_factory=list, max_length=20)
    internal_linking_requirements: str | None = Field(default=None, max_length=2000)
    seo_preferences: dict[str, Any] = Field(default_factory=dict)
    article_structure_preferences: str | None = Field(default=None, max_length=4000)
    image_requirements: str | None = Field(default=None, max_length=2000)

    @field_validator("publication_days")
    @classmethod
    def validate_publication_days(cls, value: list[int]) -> list[int]:
        if any(day < 0 or day > 6 for day in value):
            raise ValueError("publication_days values must be between 0 (Monday) and 6 (Sunday).")
        return sorted(set(value))


class EditorialSettingsResponse(EditorialSettings):
    website_id: int
    inherited_website_profile: dict[str, Any] = Field(default_factory=dict)
    updated_at: datetime | None = None


class EditorialPlanGenerateRequest(BaseModel):
    plan_type: Literal["weekly", "monthly", "custom"] = "weekly"
    starts_at: datetime
    ends_at: datetime
    article_count: int | None = Field(default=None, ge=1, le=100)
    medium_id: int | None = Field(default=None, gt=0)
    post_type: MediumPostType | None = None

    @model_validator(mode="after")
    def validate_range(self) -> EditorialPlanGenerateRequest:
        if self.starts_at.utcoffset() is None or self.ends_at.utcoffset() is None:
            raise ValueError("Plan dates must include a timezone.")
        if self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be later than starts_at.")
        return self


class WeeklyPlanGenerateRequest(BaseModel):
    starts_at: datetime
    ends_at: datetime
    website_id: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def validate_range(self) -> WeeklyPlanGenerateRequest:
        if self.starts_at.utcoffset() is None or self.ends_at.utcoffset() is None:
            raise ValueError("Plan dates must include a timezone.")
        if self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be later than starts_at.")
        return self


class WeeklyPlanGenerateResponse(BaseModel):
    weekly_plan_id: int | None = None
    job_ids: list[int] = Field(default_factory=list)
    starts_at: datetime
    ends_at: datetime
    websites_processed: int = 0
    editorial_backlink_created: int = 0
    editorial_random_created: int = 0
    social_backlink_created: int = 0
    social_random_created: int = 0
    manual_backlink_created: int = 0
    manual_random_created: int = 0
    total_created: int = 0
    skipped_reasons: list[str] = Field(default_factory=list)


class WeeklySocialApproval(BaseModel):
    slot_id: int = Field(gt=0)
    job_id: int = Field(gt=0)


class WeeklySocialApprovalRequest(BaseModel):
    slots: list[WeeklySocialApproval] = Field(min_length=1, max_length=1000)


class WeeklySocialApprovalResponse(BaseModel):
    approved: int
    job_ids: list[int]


class WeeklyPlanClearRequest(BaseModel):
    starts_at: datetime
    ends_at: datetime
    website_id: int | None = Field(default=None, gt=0)
    medium_id: int | None = Field(default=None, gt=0)
    category: Literal["editorial", "social", "manual"] | None = None
    content_type: Literal["backlink", "random"] | None = None

    @model_validator(mode="after")
    def validate_range(self) -> WeeklyPlanClearRequest:
        if self.starts_at.utcoffset() is None or self.ends_at.utcoffset() is None:
            raise ValueError("Plan dates must include a timezone.")
        if self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be later than starts_at.")
        return self


class WeeklyPlanClearResponse(BaseModel):
    starts_at: datetime
    ends_at: datetime
    editorial_deleted: int = 0
    social_removed: int = 0
    manual_removed: int = 0
    total_cleared: int = 0
    skipped_published: int = 0


class WeeklyPlanRescheduleRequest(BaseModel):
    source_kind: Literal["editorial_topic", "social_post", "manual_task"]
    source_id: int = Field(gt=0)
    target_date: date | None = None
    target_publish_at: datetime | None = None
    display_timezone: str = Field(default="Asia/Manila", min_length=2, max_length=64)

    @model_validator(mode="after")
    def validate_target(self) -> WeeklyPlanRescheduleRequest:
        if self.target_date is None and self.target_publish_at is None:
            raise ValueError("Provide target_date or target_publish_at.")
        return self


class WeeklyPlanRescheduleResponse(BaseModel):
    source_kind: Literal["editorial_topic", "social_post", "manual_task"]
    source_id: int
    scheduled_at: datetime
    display_timezone: str = "Asia/Manila"

    @field_validator("scheduled_at")
    @classmethod
    def utc_scheduled_at(cls, value: datetime) -> datetime:
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class TopicSuggestRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    post_type: Literal["backlink_post", "random_post", "all"] = "all"
    medium_id: int | None = Field(default=None, gt=0)
    count: int = Field(default=5, ge=1, le=10)
    seed_hint: str | None = Field(default=None, max_length=240)


class TopicSuggestionItem(BaseModel):
    title: str
    focus_keyphrase: str = ""
    secondary_keywords: list[str] = Field(default_factory=list)
    content_category: str | None = None
    article_type: Literal["article", "content_update"] = "article"
    target_url: str | None = None
    post_type: MediumPostType = "backlink_post"
    angle: str = ""
    source: str = "localai"


class TopicSuggestResponse(BaseModel):
    items: list[TopicSuggestionItem] = Field(default_factory=list)
    used_localai: bool = False
    model_name: str | None = None
    message: str | None = None


class EditorialPlanResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    website_id: int
    medium_id: int | None = None
    post_type: MediumPostType | None = None
    title: str
    plan_type: str
    starts_at: datetime
    ends_at: datetime
    status: str
    created_at: datetime
    updated_at: datetime

    @field_validator("starts_at", "ends_at", "created_at", "updated_at")
    @classmethod
    def utc_timestamps(cls, value: datetime) -> datetime:
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class EditorialTopicCreateRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    title: str = Field(min_length=3, max_length=500)
    focus_keyphrase: str = Field(default="", max_length=255)
    secondary_keywords: list[SecondaryKeyword] = Field(default_factory=list, max_length=20)
    search_intent: Literal[
        "informational", "navigational", "commercial", "transactional", "unknown"
    ] = "unknown"
    content_category: str | None = Field(default=None, max_length=150)
    article_type: str = Field(default="article", max_length=32)
    target_publish_at: datetime | None = None
    medium_id: int | None = Field(default=None, gt=0)
    post_type: MediumPostType | None = None
    content_source_id: int | None = Field(default=None, gt=0)
    target_content_id: int | None = Field(default=None, gt=0)
    priority: Literal["low", "normal", "high", "urgent"] = "normal"
    target_platform: Literal[
        "wordpress", "wordpress_com", "blogger", "hashnode", "custom", "manual"
    ] = "manual"
    target_url: HttpUrl | None = None
    estimated_word_count: int | None = Field(default=None, ge=300, le=6000)
    author_name: str | None = Field(default=None, max_length=150)
    status: EditorialStatus = "idea"


class EditorialTopicUpdateRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    title: str | None = Field(default=None, min_length=3, max_length=500)
    focus_keyphrase: str | None = Field(default=None, max_length=255)
    secondary_keywords: list[SecondaryKeyword] | None = Field(default=None, max_length=20)
    search_intent: (
        Literal["informational", "navigational", "commercial", "transactional", "unknown"] | None
    ) = None
    content_category: str | None = Field(default=None, max_length=150)
    article_type: str | None = Field(default=None, max_length=32)
    target_publish_at: datetime | None = None
    medium_id: int | None = Field(default=None, gt=0)
    priority: Literal["low", "normal", "high", "urgent"] | None = None
    target_platform: (
        Literal["wordpress", "wordpress_com", "blogger", "hashnode", "custom", "manual"] | None
    ) = None
    target_url: HttpUrl | None = None
    estimated_word_count: int | None = Field(default=None, ge=300, le=6000)
    author_name: str | None = Field(default=None, max_length=150)
    status: EditorialStatus | None = None
    brief: dict[str, Any] | None = None


class EditorialTopicResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    website_id: int
    plan_id: int | None
    opportunity_id: int | None
    medium_id: int | None = None
    article_scope: ArticleScope = "website"
    post_type: MediumPostType | None = None
    content_source_id: int | None = None
    source_item_id: int | None = None
    target_content_id: int | None = None
    reservation_id: int | None = None
    title: str
    focus_keyphrase: str
    secondary_keywords_json: list[str]
    search_intent: str
    content_category: str | None
    article_type: str
    brief_json: dict[str, Any] | None
    target_publish_at: datetime | None
    priority: str
    target_platform: str
    target_url: str | None
    estimated_word_count: int
    author_name: str | None
    status: str
    created_at: datetime
    updated_at: datetime

    @field_validator("target_publish_at", "created_at", "updated_at")
    @classmethod
    def utc_timestamps(cls, value: datetime | None) -> datetime | None:
        return ensure_utc(value)

    @model_validator(mode="after")
    def _sync_article_scope(self) -> EditorialTopicResponse:
        self.article_scope = "medium" if self.medium_id is not None else "website"
        return self


class EditorialTopicListResponse(BaseModel):
    items: list[EditorialTopicResponse]
    meta: PaginationMeta


class BlogTopicSummary(BaseModel):
    id: int
    website_id: int
    website_name: str
    medium_id: int | None
    title: str
    status: str
    target_publish_at: datetime | None
    article_id: int | None
    article_title: str | None
    article_status: str | None
    focus_keyphrase: str
    weekly_blog: bool

    @field_validator("target_publish_at")
    @classmethod
    def utc_timestamp(cls, value: datetime | None) -> datetime | None:
        return ensure_utc(value)


class BlogTopicListResponse(BaseModel):
    items: list[BlogTopicSummary]
    meta: PaginationMeta


class ArticleSaveRequest(BaseModel):
    title: str = Field(min_length=1, max_length=500)
    slug: str = Field(default="", max_length=255)
    focus_keyphrase: str = Field(default="", max_length=255)
    secondary_keywords: list[str] = Field(default_factory=list, max_length=20)
    seo_title: str = Field(default="", max_length=255)
    meta_description: str = Field(default="", max_length=500)
    body_html: str = Field(default="", max_length=500_000)
    body_markdown: str = Field(default="", max_length=500_000)
    status: Literal[
        "draft", "pending_review", "needs_review", "awaiting_source_update", "archived"
    ] = "draft"
    featured_media_id: int | None = Field(default=None, ge=1)
    change_note: str | None = Field(default=None, max_length=500)


class ArticleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    website_id: int
    topic_id: int
    topic_target_publish_at: datetime | None = Field(
        default=None, validation_alias=AliasPath("topic", "target_publish_at")
    )
    medium_id: int | None = None
    article_scope: ArticleScope = "website"
    article_type: str = "article"
    featured_media_id: int | None
    featured_image_url: str | None = None
    title: str
    slug: str
    focus_keyphrase: str
    secondary_keywords_json: list[str]
    seo_title: str
    meta_description: str
    body_html: str
    body_markdown: str
    status: str
    created_at: datetime
    updated_at: datetime
    blog_planner: bool = False
    website_blog: ArticleWebsiteBlogResponse | None = None
    generation_issues: list[str] = Field(default_factory=list)
    generation_missing_information: list[str] = Field(default_factory=list)
    generation_ending_section: BlogEndingSection = "conclusion"
    banned_word_violations: list[BannedWordViolationResponse] = Field(default_factory=list)

    @field_validator("topic_target_publish_at")
    @classmethod
    def utc_topic_time(cls, value: datetime | None) -> datetime | None:
        return ensure_utc(value)

    @model_validator(mode="after")
    def _sync_article_scope(self) -> ArticleResponse:
        if self.medium_id is not None:
            self.article_scope = "medium"
        if self.featured_media_id is not None and not self.featured_image_url:
            self.featured_image_url = f"/api/v1/media/{self.featured_media_id}/file"
        return self


class EditorialArticleImageRequest(BaseModel):
    prompt: str | None = Field(default=None, max_length=1500)
    target: Literal["featured", "inline"] = "featured"
    alt_text: str | None = Field(default=None, max_length=255)


class EditorialArticleImageResponse(BaseModel):
    media: MediaAssetResponse
    public_url: str
    featured_media_id: int | None = None
    target: Literal["featured", "inline"] = "featured"


class BlogLinkSelectionRequest(BaseModel):
    page_ids: list[Annotated[int, Field(gt=0)]] = Field(default_factory=list, max_length=2)
    blog_ids: list[Annotated[int, Field(gt=0)]] = Field(default_factory=list, max_length=2)


class BlogLinkCandidateResponse(BaseModel):
    website_content_id: int
    url: str
    title: str
    content_type: str


class BlogSelectedLinkResponse(BaseModel):
    website_content_id: int | None
    url: str
    title: str
    content_type: str
    anchor_text: str
    placement: str
    reason: str


class BlogLinkSelectionResponse(BaseModel):
    homepage_url: str
    candidates: list[BlogLinkCandidateResponse]
    links: list[BlogSelectedLinkResponse]
    page_ids: list[int]
    blog_ids: list[int]
    required_link_count: int = 2


class ArticleListResponse(BaseModel):
    items: list[ArticleResponse]
    meta: PaginationMeta


class ArticleRevisionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    article_id: int
    revision_number: int
    content_json: dict[str, Any]
    change_note: str | None
    changed_by: int | None
    created_at: datetime


class ArticleSourceCreateRequest(BaseModel):
    source_url: HttpUrl | None = None
    reference_notes: str | None = Field(default=None, max_length=4000)

    @model_validator(mode="after")
    def require_source(self) -> ArticleSourceCreateRequest:
        if not self.source_url and not self.reference_notes:
            raise ValueError("Provide a source URL or reference notes.")
        return self


class ArticleSourceNotesRequest(BaseModel):
    title: str = Field(default="", max_length=500)
    publisher: str | None = Field(default=None, max_length=255)
    reference_notes: str = Field(min_length=1, max_length=4000)


class ArticleSourceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    article_id: int
    source_url: str | None
    title: str
    publisher: str | None
    retrieved_at: datetime | None
    published_at: datetime | None
    extracted_text: str
    reference_notes: str | None
    created_at: datetime


class SeoValidationResult(BaseModel):
    score: int
    score_disclaimer: str
    checks: list[dict[str, Any]]
    word_count: int
    generation_issues: list[str] | None = None
    banned_word_violations: list[BannedWordViolationResponse] = Field(default_factory=list)


class ArticleLinkResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    article_id: int
    target_website_content_id: int | None
    target_url: str
    anchor_text: str
    link_type: str
    rel_attribute: str | None
    status: str
    evidence_json: dict[str, Any]


class ArticlePublishingProfileCreateRequest(BaseModel):
    platform: Literal["wordpress", "telegraph", "blogger", "hashnode", "custom", "manual"]
    name: str = Field(min_length=1, max_length=150)
    medium_id: int | None = Field(default=None, gt=0)
    destination_url: HttpUrl | None = None
    api_url: HttpUrl | None = None
    account_id: str | None = Field(default=None, max_length=255)
    credentials: dict[str, str] = Field(default_factory=dict)
    settings: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = False
    auto_publish_enabled: bool = False


class ArticlePublishingProfileUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=150)
    destination_url: HttpUrl | None = None
    api_url: HttpUrl | None = None
    account_id: str | None = Field(default=None, max_length=255)
    credentials: dict[str, str] | None = None
    settings: dict[str, Any] | None = None
    enabled: bool | None = None
    auto_publish_enabled: bool | None = None


class ArticlePublishingProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    website_id: int
    medium_id: int | None = None
    platform: str
    name: str
    destination_url: str | None
    api_url: str | None
    account_id: str | None
    has_credentials: bool
    settings_json: dict[str, Any]
    enabled: bool
    auto_publish_enabled: bool = False
    connection_status: str
    last_verified_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ArticlePublishRequest(BaseModel):
    requested_status: Literal["draft", "publish", "schedule"] = "draft"
    featured_image_id: int | None = Field(default=None, gt=0)
    scheduled_at: datetime | None = None
    idempotency_key: str | None = Field(default=None, max_length=160)

    @model_validator(mode="after")
    def require_schedule_time(self) -> ArticlePublishRequest:
        if self.requested_status == "schedule" and (
            self.scheduled_at is None or self.scheduled_at.utcoffset() is None
        ):
            raise ValueError("Scheduled publication time must include a timezone.")
        if self.requested_status != "schedule" and self.scheduled_at is not None:
            raise ValueError("scheduled_at is only valid for scheduled publication.")
        return self


class TelegraphAccountCreateRequest(BaseModel):
    confirmed: Literal[True]


class ArticlePublicationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    article_id: int
    medium_id: int | None = None
    profile_id: int | None
    job_id: int | None
    idempotency_key: str
    platform: str
    wordpress_site_id: str | None = None
    external_id: str | None
    published_url: str | None
    publication_type: str | None = None
    status: str
    api_verified: bool
    administrator_reported: bool
    scheduled_at: datetime | None = None
    published_at: datetime | None
    retry_count: int = 0
    error_message: str | None = None
    response_json: dict[str, Any]

    @field_validator("scheduled_at", "published_at", mode="after")
    @classmethod
    def _ensure_utc(cls, value: datetime | None) -> datetime | None:
        return ensure_utc(value)


class ArticlePublicationJobResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    article_id: int
    profile_id: int
    idempotency_key: str
    status: str
    requested_status: str
    attempts: int
    available_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    error_message: str | None
    result_json: dict[str, Any] | None


class ManualArticlePublishRequest(BaseModel):
    published_url: HttpUrl


class ArticlePublishQueueResponse(BaseModel):
    job: ArticlePublicationJobResponse
    notice: str


class KeywordUsageMatchResponse(BaseModel):
    source: Literal[
        "keyword_bank",
        "website_content",
        "editorial_article",
        "editorial_topic",
        "blog_slot",
    ]
    label: str
    id: int | None = None
    title: str | None = None
    url: str | None = None
    status: str | None = None
    matched_keyword: str


class KeywordUsageCheckResponse(BaseModel):
    keyword: str
    normalized_keyword: str
    website_id: int
    already_used: bool
    in_planned_bank: bool = False
    match_count: int = 0
    matches: list[KeywordUsageMatchResponse] = Field(default_factory=list)
