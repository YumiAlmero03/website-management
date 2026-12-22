from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    StringConstraints,
    model_validator,
)

MediumCategory = Literal["editorial", "social", "manual"]
PostType = Literal["backlink_post", "random_post"]
PostingFrequency = Literal["daily", "weekly", "monthly"]
POSTING_FREQUENCY_SUFFIXES: dict[PostingFrequency, str] = {
    "daily": "day",
    "weekly": "week",
    "monthly": "month",
}
ReservationStatus = Literal["planned", "reserved", "published", "failed", "cancelled"]
PublishedSourceKind = Literal["article", "social_post", "manual_task"]
MediumName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)]
PlatformName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]
PostingLimit = Annotated[int, Field(strict=True, ge=0, le=2_147_483_647)]
ArticleWordCount = Annotated[int, Field(strict=True, ge=300, le=3000)]
WebsiteIds = Annotated[list[Annotated[int, Field(gt=0)]], Field(max_length=250)]
IdempotencyKey = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9:_.-]+$",
    ),
]


class MediumPlatformCreate(BaseModel):
    category: MediumCategory
    key: Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=r"^[a-z0-9_]+$")]
    name: PlatformName
    is_active: bool = True


class MediumPlatformUpdate(BaseModel):
    name: PlatformName | None = None
    is_active: bool | None = None


class MediumPlatformResponse(MediumPlatformCreate):
    model_config = ConfigDict(from_attributes=True)

    id: int


class MediumPlatformList(BaseModel):
    items: list[MediumPlatformResponse]


class PostingLimits(BaseModel):
    backlink_posts_per_day: PostingLimit | None = None
    backlink_posts_per_week: PostingLimit | None = None
    backlink_posts_per_month: PostingLimit | None = None
    random_posts_per_day: PostingLimit | None = None
    random_posts_per_week: PostingLimit | None = None
    random_posts_per_month: PostingLimit | None = None


class WebsiteAllocation(PostingLimits):
    model_config = ConfigDict(from_attributes=True)

    website_id: int


class AccountPostingLimits(PostingLimits):
    backlink_post_count: PostingLimit | None = None
    backlink_post_frequency: PostingFrequency | None = None
    random_post_count: PostingLimit | None = None
    random_post_frequency: PostingFrequency | None = None


class MediumSettingsInput(AccountPostingLimits):
    article_min_words: ArticleWordCount | None = None
    article_max_words: ArticleWordCount | None = None
    featured_image_enabled: bool | None = None

    @model_validator(mode="after")
    def validate_article_length(self) -> MediumSettingsInput:
        supplied = self.model_fields_set.intersection({"article_min_words", "article_max_words"})
        if not supplied:
            return self
        minimum, maximum = self.article_min_words, self.article_max_words
        if len(supplied) != 2 or (minimum is None) != (maximum is None):
            raise ValueError("Set or clear both article length limits together.")
        if minimum is not None and maximum is not None and minimum > maximum:
            raise ValueError("Minimum article length must not exceed the maximum.")
        return self

    @model_validator(mode="after")
    def validate_posting_limits(self) -> MediumSettingsInput:
        for post in ("backlink", "random"):
            count_key = f"{post}_post_count"
            frequency_key = f"{post}_post_frequency"
            supplied = self.model_fields_set.intersection({count_key, frequency_key})
            if not supplied:
                continue
            if len(supplied) != 2 or (
                (getattr(self, count_key) is None) != (getattr(self, frequency_key) is None)
            ):
                raise ValueError(f"Set both {post} post count and frequency together.")
            if any(
                f"{post}_posts_per_{suffix}" in self.model_fields_set
                for suffix in POSTING_FREQUENCY_SUFFIXES.values()
            ):
                raise ValueError(f"Choose either the simplified or legacy {post} posting limits.")
        return self


class MediumCreate(MediumSettingsInput):
    backlink_post_count: PostingLimit | None = 0
    backlink_post_frequency: PostingFrequency | None = "daily"
    random_post_count: PostingLimit | None = 0
    random_post_frequency: PostingFrequency | None = "daily"
    account_name: MediumName
    platform_id: int = Field(gt=0)
    profile_url: HttpUrl | None = None
    notes: str = Field(default="", max_length=8000)
    ai_instructions: str | None = Field(default=None, max_length=8000)
    is_active: bool = True
    assigned_website_ids: WebsiteIds = Field(default_factory=list)


class MediumUpdate(MediumSettingsInput):
    account_name: MediumName | None = None
    platform_id: int | None = Field(default=None, gt=0)
    profile_url: HttpUrl | None = None
    notes: str | None = Field(default=None, max_length=8000)
    ai_instructions: str | None = Field(default=None, max_length=8000)
    is_active: bool | None = None
    assigned_website_ids: WebsiteIds | None = None


class LegacyProfileLink(BaseModel):
    id: int
    website_id: int
    profile_name: str
    platform: str
    is_active: bool


class TelegraphMediumConfig(BaseModel):
    short_name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=32)] = ""
    author_name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=128)] = ""
    author_url: HttpUrl | None = None
    access_token: Annotated[
        str | None, StringConstraints(strip_whitespace=True, max_length=512)
    ] = None
    enabled: bool | None = None
    auto_publish_enabled: bool | None = None


class TelegraphMediumStatus(BaseModel):
    configured: bool = False
    profile_id: int | None = None
    short_name: str | None = None
    author_name: str | None = None
    author_url: str | None = None
    has_credentials: bool = False
    enabled: bool = False
    auto_publish_enabled: bool = False
    connection_status: str = "not_tested"
    last_verified_at: datetime | None = None


class WordPressComMediumStatus(BaseModel):
    configured: bool = False
    connected: bool = False
    profile_id: int | None = None
    client_id: str | None = None
    has_client_secret: bool = False
    credentials_unreadable: bool = False
    credential_warning: str | None = None
    timezone: str = "Asia/Manila"
    site_id: str | None = None
    site_url: str | None = None
    connection_status: str = "not_connected"
    granted_scopes: list[str] = Field(default_factory=list)
    default_categories: list[int] = Field(default_factory=list)
    default_tags: list[int] = Field(default_factory=list)
    last_verified_at: datetime | None = None
    last_successful_publication: datetime | None = None


class MediumResponse(AccountPostingLimits):
    id: int
    account_name: str
    category: MediumCategory
    platform_id: int
    platform_key: str
    platform_name: str
    profile_url: str | None
    notes: str
    ai_instructions: str | None = None
    article_min_words: ArticleWordCount | None = None
    article_max_words: ArticleWordCount | None = None
    featured_image_enabled: bool = True
    is_active: bool
    is_archived: bool
    backlink_post_limits_need_review: bool = False
    random_post_limits_need_review: bool = False
    assigned_website_ids: list[int]
    website_allocations: list[WebsiteAllocation]
    social_profiles: list[LegacyProfileLink]
    editorial_profiles: list[LegacyProfileLink]
    telegraph: TelegraphMediumStatus | None = None
    wordpress_com: WordPressComMediumStatus | None = None
    published_count: int = 0
    created_at: datetime
    updated_at: datetime


class MediumList(BaseModel):
    items: list[MediumResponse]


class Counts(BaseModel):
    limit: int | None
    planned: int = 0
    reserved: int = 0
    published: int = 0
    failed: int = 0
    cancelled: int = 0
    remaining: int | None


class PostingPeriods(BaseModel):
    daily: Counts
    weekly: Counts
    monthly: Counts


class PostingTargetsResponse(BaseModel):
    medium_id: int
    timezone: str = "Asia/Manila"
    date: date
    backlink_post: PostingPeriods
    random_post: PostingPeriods


class ReservationCreate(BaseModel):
    website_id: int = Field(gt=0)
    post_type: PostType
    scheduled_at: AwareDatetime
    idempotency_key: IdempotencyKey


class ReservationResponse(BaseModel):
    id: int
    medium_id: int
    website_id: int
    post_type: PostType
    scheduled_at: datetime
    status: ReservationStatus
    published_at: datetime | None
    published_url: str | None


class ReservationList(BaseModel):
    items: list[ReservationResponse]


class SocialProfileLinkRequest(BaseModel):
    profile_id: int | None = Field(default=None, gt=0)


class ManualTaskCreate(ReservationCreate):
    caption: str = Field(min_length=1, max_length=60000)
    target_url: HttpUrl | None = None
    media_urls: list[HttpUrl] = Field(default_factory=list, max_length=16)
    instructions: str = Field(default="", max_length=8000)


class ManualTaskUpdate(BaseModel):
    caption: str | None = Field(default=None, min_length=1, max_length=60000)
    target_url: HttpUrl | None = None
    media_urls: list[HttpUrl] | None = Field(default=None, max_length=16)
    instructions: str | None = Field(default=None, max_length=8000)


class ManualTaskComplete(BaseModel):
    published_url: HttpUrl | None = None


class ManualTaskResponse(BaseModel):
    id: int
    reservation_id: int
    medium_id: int
    account_name: str
    profile_url: str | None
    website_id: int
    post_type: PostType
    scheduled_at: datetime
    status: Literal["pending", "completed", "cancelled", "awaiting_source_update"]
    caption: str
    target_url: str | None
    media_urls: list[str]
    instructions: str
    published_url: str | None
    completed_at: datetime | None


class ManualTaskList(BaseModel):
    items: list[ManualTaskResponse]


class MediumPublishedItem(BaseModel):
    id: str
    source_kind: PublishedSourceKind
    medium_id: int
    medium_name: str
    medium_category: MediumCategory
    platform_key: str
    platform_name: str
    website_id: int | None = None
    website_name: str | None = None
    post_type: PostType
    title: str
    excerpt: str
    published_url: str | None = None
    target_url: str | None = None
    status: Literal["published"] = "published"
    api_verified: bool = False
    administrator_reported: bool = False
    published_at: datetime | None = None
    article_id: int | None = None
    social_post_id: int | None = None
    manual_task_id: int | None = None
    editor_path: str | None = None


class MediumPublishedList(BaseModel):
    items: list[MediumPublishedItem]
    total: int
    page: int
    page_size: int
    total_pages: int
