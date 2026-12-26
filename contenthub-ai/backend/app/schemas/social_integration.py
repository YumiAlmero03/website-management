from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class SocialProviderCatalogItem(BaseModel):
    platform_key: str
    display_name: str
    auth_method: str
    supports_businesses: bool = False
    implemented: bool = False
    status_label: str
    required_scopes: list[str] = Field(default_factory=list)
    optional_scopes: list[str] = Field(default_factory=list)
    api_version: str | None = None
    notes: str = ""


class FacebookAppCredentialsStatusResponse(BaseModel):
    app_id_configured: bool = False
    app_secret_configured: bool = False
    app_id_masked: str | None = None
    app_secret_masked: str | None = None
    default_redirect_uri: str


class FacebookAppCredentialsUpdateRequest(BaseModel):
    app_id: str | None = Field(default=None, max_length=255)
    app_secret: str | None = Field(default=None, max_length=1000)


class SocialOAuthStartRequest(BaseModel):
    platform_key: str = Field(default="facebook", min_length=2, max_length=64)
    redirect_uri: str | None = Field(default=None, max_length=500)
    app_id: str | None = Field(default=None, max_length=255)
    app_secret: str | None = Field(default=None, max_length=1000)
    include_business_pages: bool = True
    reconnect_connection_id: int | None = Field(default=None, ge=1)


class SocialOAuthStartResponse(BaseModel):
    authorization_url: str
    state: str
    requested_scopes: list[str] = Field(default_factory=list)
    redirect_uri: str


class SocialOAuthCompleteRequest(BaseModel):
    state: str = Field(min_length=12, max_length=256)
    code: str | None = Field(default=None, max_length=4000)
    error: str | None = Field(default=None, max_length=200)
    error_description: str | None = Field(default=None, max_length=1000)


class SocialBusinessResponse(BaseModel):
    id: int
    platform_key: str
    external_business_id: str
    name: str
    page_count: int = 0
    last_synced_at: datetime | None = None


class SocialOAuthConnectionResponse(BaseModel):
    id: int
    platform_key: str
    external_user_id: str
    account_name: str
    account_email: str | None = None
    profile_image_url: str | None = None
    auth_method: str
    status: str
    include_business_pages: bool = True
    api_version: str | None = None
    granted_permissions: list[str] = Field(default_factory=list)
    missing_permissions: list[str] = Field(default_factory=list)
    token_expires_at: datetime | None = None
    expires_soon: bool = False
    last_synced_at: datetime | None = None
    last_tested_at: datetime | None = None
    last_error_code: str | None = None
    last_error_message: str | None = None
    business_count: int = 0
    discovered_accounts_count: int = 0
    publishing_permitted_count: int = 0
    migration_review_required: bool = False
    migration_note: str | None = None
    warnings: list[str] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class AccountAuthorizationSummary(BaseModel):
    id: int
    oauth_connection_id: int
    oauth_account_name: str
    oauth_status: str
    business_id: int | None = None
    business_name: str | None = None
    relationship_type: str
    publishing_permitted: bool = False
    status: str
    tasks: list[str] = Field(default_factory=list)
    granted_permissions: list[str] = Field(default_factory=list)
    token_expires_at: datetime | None = None
    last_verified_at: datetime | None = None
    last_error_message: str | None = None


class AssignedWebsiteSummary(BaseModel):
    website_id: int
    website_name: str
    assignment_id: int
    social_profile_id: int | None = None
    is_active: bool = True


class SocialPublishingAccountResponse(BaseModel):
    id: int
    platform_key: str
    platform_display_name: str
    external_account_id: str
    account_name: str
    account_type: str
    profile_url: str | None = None
    profile_image_url: str | None = None
    category: str | None = None
    medium_id: int | None = None
    medium_name: str | None = None
    backlink_frequency_label: str = "Not set"
    random_frequency_label: str = "Not set"
    is_active: bool = True
    status: str
    publishing_permitted: bool = False
    publishing_readiness_label: str
    permissions: list[str] = Field(default_factory=list)
    business_associations: list[dict[str, Any]] = Field(default_factory=list)
    authorizations: list[AccountAuthorizationSummary] = Field(default_factory=list)
    assigned_websites: list[AssignedWebsiteSummary] = Field(default_factory=list)
    is_assigned_to_current_website: bool = False
    last_synced_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class SocialPublishingAccountUpdateRequest(BaseModel):
    is_active: bool | None = None
    medium_id: int | None = Field(default=None, ge=1)
    clear_medium_id: bool = False


class SocialIntegrationsOverviewResponse(BaseModel):
    providers: list[SocialProviderCatalogItem] = Field(default_factory=list)
    facebook_app: FacebookAppCredentialsStatusResponse
    oauth_connections: list[SocialOAuthConnectionResponse] = Field(default_factory=list)
    businesses: list[SocialBusinessResponse] = Field(default_factory=list)
    publishing_accounts: list[SocialPublishingAccountResponse] = Field(default_factory=list)


class WebsiteSocialAccountAssignmentResponse(BaseModel):
    id: int
    website_id: int
    website_name: str
    publishing_account_id: int
    social_profile_id: int | None = None
    platform_key: str
    platform_display_name: str
    external_account_id: str
    account_name: str
    profile_url: str | None = None
    profile_image_url: str | None = None
    business_portfolios: list[str] = Field(default_factory=list)
    medium_id: int | None = None
    medium_name: str | None = None
    backlink_frequency_label: str = "Not set"
    random_frequency_label: str = "Not set"
    connection_status: str
    publishing_permitted: bool = False
    publishing_readiness_label: str
    authorizations: list[AccountAuthorizationSummary] = Field(default_factory=list)
    assigned_websites: list[AssignedWebsiteSummary] = Field(default_factory=list)
    is_active: bool = True
    website_instructions: str | None = None
    last_synced_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class WebsiteConnectAccountsRequest(BaseModel):
    publishing_account_ids: list[int] = Field(default_factory=list)


class WebsiteConnectAccountsResponse(BaseModel):
    added_count: int = 0
    removed_count: int = 0
    flagged_posts_count: int = 0
    assignments: list[WebsiteSocialAccountAssignmentResponse] = Field(default_factory=list)


class WebsiteAssignmentUpdateRequest(BaseModel):
    website_instructions: str | None = Field(default=None, max_length=5000)
    is_active: bool | None = None


class WebsiteAssignmentRemoveResponse(BaseModel):
    removed: bool = True
    flagged_posts_count: int = 0
    message: str
