from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from app.schemas.common import PaginationMeta

MAX_TWOINDEX_PROJECT_ID = (1 << 53) - 1
BacklinkRunMode = Literal["standard", "twoindex"]
BacklinkTier = Literal["unclassified", "tier_1", "tier_2", "tier_3"]
GoogleIndexStatus = Literal[
    "not_checked",
    "checking",
    "indexed",
    "not_indexed",
    "canonical_mismatch",
    "not_verifiable",
    "inspection_failed",
]
GoogleRequestStatus = Literal[
    "not_requested",
    "ready_to_request",
    "requested",
    "unsupported",
    "failed",
]
IndexNowStatus = Literal[
    "not_configured",
    "not_submitted",
    "queued",
    "accepted",
    "key_verification_pending",
    "unsupported",
    "rate_limited",
    "failed",
]
BacklinkVerificationStatus = Literal[
    "verified",
    "not_found",
    "inaccessible",
    "removed",
    "not_checked",
    "verification_failed",
]


class BacklinkIndexingSummary(BaseModel):
    total_published_backlinks: int = 0
    google_indexed: int = 0
    google_not_indexed: int = 0
    google_not_verifiable: int = 0
    pending_verification: int = 0
    indexnow_accepted: int = 0
    failed_submissions: int = 0
    non_indexable_pages: int = 0


class BacklinkIndexingFilterOption(BaseModel):
    value: str
    label: str


class BacklinkIndexingFiltersMeta(BaseModel):
    websites: list[dict[str, Any]] = Field(default_factory=list)
    mediums: list[dict[str, Any]] = Field(default_factory=list)
    platforms: list[BacklinkIndexingFilterOption] = Field(default_factory=list)
    tiers: list[BacklinkIndexingFilterOption] = Field(default_factory=list)


class BacklinkIndexingItem(BaseModel):
    id: int
    root_website_id: int
    root_website_name: str
    backlink_tier: str
    parent_backlink_id: int | None = None
    medium_id: int | None = None
    medium_account_name: str | None = None
    manual_platform_id: int | None = None
    duplicate_review_required: bool = False
    can_edit_url: bool = False
    platform_key: str
    referring_url: str
    referring_host: str
    destination_url: str | None = None
    target_content_id: int | None = None
    anchor_text: str | None = None
    link_rel: str | None = None
    source_kind: str
    published_at: datetime | None = None
    backlink_verification_status: str
    http_status: int | None = None
    http_accessible: bool | None = None
    is_indexable: bool | None = None
    non_indexable_reason: str | None = None
    google_index_status: str
    google_request_status: str
    indexnow_status: str
    last_checked_at: datetime | None = None
    last_submitted_at: datetime | None = None
    next_scheduled_check_at: datetime | None = None
    google_property_url: str | None = None
    gsc_verdict: str | None = None
    gsc_coverage_state: str | None = None
    gsc_indexing_state: str | None = None
    gsc_robots_txt_state: str | None = None
    gsc_page_fetch_state: str | None = None
    gsc_google_canonical: str | None = None
    gsc_user_canonical: str | None = None
    gsc_last_crawl_time: datetime | None = None
    gsc_inspection_result_url: str | None = None
    gsc_search_console_url: str | None = None
    google_requested_at: datetime | None = None
    indexnow_last_http_status: int | None = None
    indexnow_last_response: str | None = None
    twoindex_status: str = "not_submitted"
    twoindex_project_id: int | None = None
    twoindex_provider_status: str | None = None
    twoindex_last_http_status: int | None = None
    twoindex_last_response: str | None = None
    twoindex_retry_after_at: datetime | None = None
    twoindex_submitted_at: datetime | None = None
    fetch_method: str | None = None
    login_required: bool = False
    robots_txt_allowed: bool | None = None
    meta_robots: str | None = None
    x_robots_tag: str | None = None
    html_canonical_url: str | None = None
    found_destination_url: str | None = None
    found_anchor_text: str | None = None
    found_link_rel: str | None = None
    last_error: str | None = None


class IndexingSubmissionHistoryItem(BaseModel):
    id: int
    job_id: int | None = None
    backlink_record_id: int
    provider: str
    action: str
    url: str
    host: str | None = None
    outcome: str
    http_status: int | None = None
    retry_after_seconds: int | None = None
    request_payload_json: dict[str, Any] | None = None
    response_payload_json: dict[str, Any] | None = None
    error_message: str | None = None
    created_at: datetime


class BacklinkIndexingJobResponse(BaseModel):
    id: int
    job_uuid: str
    trigger: str
    status: str
    mode: BacklinkRunMode = "standard"
    requested_count: int = 0
    processed_count: int = 0
    progress_count: int = 0
    verified_count: int = 0
    google_indexed_count: int = 0
    indexnow_accepted_count: int = 0
    twoindex_accepted_count: int = 0
    skipped_count: int = 0
    failed_count: int = 0
    attempt_count: int = 0
    max_attempts: int = 3
    deferred_reason: str | None = None
    error_message: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    created_at: datetime | None = None


class BacklinkIndexingListResponse(BaseModel):
    items: list[BacklinkIndexingItem]
    meta: PaginationMeta
    summary: BacklinkIndexingSummary
    filters: BacklinkIndexingFiltersMeta
    active_job: BacklinkIndexingJobResponse | None = None
    twoindex_available: bool = False


class BacklinkIndexingDetailResponse(BaseModel):
    item: BacklinkIndexingItem
    history: list[IndexingSubmissionHistoryItem]


class RunBacklinkIndexingRequest(BaseModel):
    website_id: int | None = Field(default=None, gt=0)
    medium_id: int | None = Field(default=None, gt=0)
    platform_key: str | None = Field(default=None, max_length=64)
    backlink_tier: str | None = Field(default=None, max_length=16)
    google_index_status: str | None = Field(default=None, max_length=32)
    indexnow_status: str | None = Field(default=None, max_length=32)
    mode: BacklinkRunMode = "standard"


class RecordGoogleRequestPayload(BaseModel):
    note: str | None = Field(default=None, max_length=500)


class SubmitSitemapPayload(BaseModel):
    website_id: int = Field(gt=0)
    sitemap_url: str | None = Field(default=None, max_length=1000)


class SubmitSitemapResponse(BaseModel):
    website_id: int
    property_url: str
    submitted: int
    failed: int
    sitemap_urls: list[str]
    message: str


class BacklinkBankCreateRequest(BaseModel):
    referring_url: str | None = Field(default=None, min_length=8, max_length=2048)
    url: str | None = Field(default=None, min_length=8, max_length=2048)
    destination_url: str | None = Field(default=None, max_length=2048)
    target_content_id: int | None = Field(default=None, gt=0)
    anchor_text: str | None = Field(default=None, max_length=255)
    backlink_tier: BacklinkTier | None = None
    medium_id: int | None = Field(default=None, gt=0)
    parent_backlink_id: int | None = Field(default=None, gt=0)
    platform_key: str | None = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def _resolve_url(self) -> BacklinkBankCreateRequest:
        resolved = (self.referring_url or self.url or "").strip()
        if not resolved:
            raise ValueError("Published backlink URL is required.")
        self.referring_url = resolved
        self.url = resolved
        return self


class MediumBacklinkCreateRequest(BaseModel):
    website_id: int = Field(gt=0)
    url: str | None = Field(default=None, min_length=8, max_length=2048)
    referring_url: str | None = Field(default=None, min_length=8, max_length=2048)

    @model_validator(mode="after")
    def _resolve_url(self) -> MediumBacklinkCreateRequest:
        resolved = (self.referring_url or self.url or "").strip()
        if not resolved:
            raise ValueError("Published backlink URL is required.")
        self.referring_url = resolved
        self.url = resolved
        return self


class BacklinkUrlUpdateRequest(BaseModel):
    url: str | None = Field(default=None, min_length=8, max_length=2048)
    referring_url: str | None = Field(default=None, min_length=8, max_length=2048)

    @model_validator(mode="after")
    def _resolve_url(self) -> BacklinkUrlUpdateRequest:
        resolved = (self.referring_url or self.url or "").strip()
        if not resolved:
            raise ValueError("Published backlink URL is required.")
        self.referring_url = resolved
        self.url = resolved
        return self


class ExistingManualPlatformBacklink(BaseModel):
    backlink_id: int
    website_id: int
    referring_url: str
    duplicate_review_required: bool = False


class MediumBacklinkAvailabilityResponse(BaseModel):
    medium_id: int
    platform_id: int
    platform_key: str
    platform_name: str
    category: str
    registered_website_ids: list[int] = Field(default_factory=list)
    existing_backlinks: list[ExistingManualPlatformBacklink] = Field(default_factory=list)


class BacklinkBankListResponse(BaseModel):
    items: list[BacklinkIndexingItem]
    meta: PaginationMeta


class IndexNowConfigCreate(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    hostname: str = Field(min_length=3, max_length=255)
    indexnow_key: str | None = Field(default=None, max_length=128)
    key_location: str | None = Field(default=None, max_length=1000)
    api_endpoint: str = Field(default="https://api.indexnow.org/indexnow", max_length=500)
    is_enabled: bool = True


class IndexNowConfigUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=160)
    hostname: str | None = Field(default=None, min_length=3, max_length=255)
    indexnow_key: str | None = Field(default=None, max_length=128)
    key_location: str | None = Field(default=None, max_length=1000)
    api_endpoint: str | None = Field(default=None, max_length=500)
    is_enabled: bool | None = None


class HostVerificationResponse(BaseModel):
    id: int
    provider_config_id: int
    hostname: str
    verification_method: str
    key_location: str | None = None
    expected_key: str | None = None
    status: str
    http_status: int | None = None
    response_excerpt: str | None = None
    error_message: str | None = None
    checked_at: datetime


class IndexNowConfigResponse(BaseModel):
    id: int
    name: str
    hostname: str
    indexnow_key: str
    key_location: str
    api_endpoint: str
    is_enabled: bool
    host_verification_status: str
    last_verified_at: datetime | None = None
    last_verification_message: str | None = None
    instructions: list[str] = Field(default_factory=list)


class GoogleConfigCreate(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    auth_mode: Literal["service_account", "oauth", "website_reuse"] = "website_reuse"
    source_website_id: int | None = Field(default=None, gt=0)
    property_url: str | None = Field(default=None, max_length=500)
    service_account_json: str | None = Field(default=None, max_length=65_536)
    oauth_refresh_token: str | None = Field(default=None, max_length=4096)
    oauth_client_id: str | None = Field(default=None, max_length=500)
    oauth_client_secret: str | None = Field(default=None, max_length=500)
    oauth_account_email: str | None = Field(default=None, max_length=255)
    is_enabled: bool = True


class GoogleConfigUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=160)
    auth_mode: Literal["service_account", "oauth", "website_reuse"] | None = None
    source_website_id: int | None = Field(default=None, gt=0)
    property_url: str | None = Field(default=None, max_length=500)
    service_account_json: str | None = Field(default=None, max_length=65_536)
    oauth_refresh_token: str | None = Field(default=None, max_length=4096)
    oauth_client_id: str | None = Field(default=None, max_length=500)
    oauth_client_secret: str | None = Field(default=None, max_length=500)
    oauth_account_email: str | None = Field(default=None, max_length=255)
    is_enabled: bool | None = None


class GoogleConfigResponse(BaseModel):
    id: int
    name: str
    auth_mode: str
    source_website_id: int | None = None
    source_website_name: str | None = None
    has_credentials: bool
    account_label: str | None = None
    property_url: str | None = None
    property_type: str | None = None
    available_properties: list[dict[str, Any]] = Field(default_factory=list)
    connection_status: str
    is_enabled: bool
    last_verified_at: datetime | None = None
    last_verification_message: str | None = None


class GeneralIndexingSettingsPayload(BaseModel):
    max_urls_per_run: int = Field(ge=1, le=200)
    requests_per_day: int = Field(ge=1, le=2000)
    background_concurrency: int = Field(ge=1, le=5)
    recheck_frequency_hours: int = Field(ge=1, le=720)
    max_monitoring_days: int = Field(ge=1, le=365)
    auto_processing_enabled: bool
    skip_already_indexed: bool
    retry_limit: int = Field(ge=0, le=10)


class TwoIndexSettingsPayload(BaseModel):
    project_id: int | None = Field(strict=True, gt=0, le=MAX_TWOINDEX_PROJECT_ID)


class TwoIndexSettingsResponse(BaseModel):
    environment_enabled: bool = False
    token_configured: bool = False
    project_id: int | None = None
    ready: bool = False


class TwoIndexTestResponse(BaseModel):
    status: str
    message: str


class IndexingIntegrationsOverview(BaseModel):
    indexnow_configs: list[IndexNowConfigResponse]
    google_configs: list[GoogleConfigResponse]
    general: GeneralIndexingSettingsPayload
    reusable_websites: list[dict[str, Any]] = Field(default_factory=list)
    twoindex: TwoIndexSettingsResponse = Field(default_factory=TwoIndexSettingsResponse)
