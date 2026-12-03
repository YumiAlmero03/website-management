from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, HttpUrl, StringConstraints

MediumCategory = Literal["editorial", "social", "manual"]
PostType = Literal["backlink_post", "random_post"]
ReservationStatus = Literal["planned", "reserved", "published", "failed", "cancelled"]
MediumName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)]
PlatformName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]
PostingLimit = Annotated[int, Field(strict=True, ge=0, le=2_147_483_647)]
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
    backlink_posts_per_month: PostingLimit | None = None
    random_posts_per_day: PostingLimit | None = None
    random_posts_per_month: PostingLimit | None = None


class WebsiteAllocation(PostingLimits):
    model_config = ConfigDict(from_attributes=True)

    website_id: int


class MediumCreate(PostingLimits):
    account_name: MediumName
    platform_id: int = Field(gt=0)
    profile_url: HttpUrl | None = None
    notes: str = Field(default="", max_length=8000)
    is_active: bool = True
    assigned_website_ids: WebsiteIds = Field(default_factory=list)


class MediumUpdate(PostingLimits):
    account_name: MediumName | None = None
    platform_id: int | None = Field(default=None, gt=0)
    profile_url: HttpUrl | None = None
    notes: str | None = Field(default=None, max_length=8000)
    is_active: bool | None = None
    assigned_website_ids: WebsiteIds | None = None


class LegacyProfileLink(BaseModel):
    id: int
    website_id: int
    profile_name: str
    platform: str
    is_active: bool


class MediumResponse(PostingLimits):
    id: int
    account_name: str
    category: MediumCategory
    platform_id: int
    platform_key: str
    platform_name: str
    profile_url: str | None
    notes: str
    is_active: bool
    is_archived: bool
    assigned_website_ids: list[int]
    website_allocations: list[WebsiteAllocation]
    social_profiles: list[LegacyProfileLink]
    editorial_profiles: list[LegacyProfileLink]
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
    status: Literal["pending", "completed", "cancelled"]
    caption: str
    target_url: str | None
    media_urls: list[str]
    instructions: str
    published_url: str | None
    completed_at: datetime | None


class ManualTaskList(BaseModel):
    items: list[ManualTaskResponse]
