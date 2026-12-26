from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class SocialProviderMetadata:
    platform_key: str
    display_name: str
    auth_method: str
    supports_businesses: bool
    implemented: bool
    status_label: str
    required_scopes: tuple[str, ...] = ()
    optional_scopes: tuple[str, ...] = ()
    api_version: str | None = None
    notes: str = ""


@dataclass(slots=True)
class DiscoveredUser:
    external_user_id: str
    account_name: str
    account_email: str | None = None
    profile_image_url: str | None = None


@dataclass(slots=True)
class DiscoveredBusiness:
    external_business_id: str
    name: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class DiscoveredPublishingAccount:
    external_account_id: str
    account_name: str
    account_type: str
    profile_url: str | None = None
    profile_image_url: str | None = None
    category: str | None = None
    relationship_type: str = "direct"
    business_external_ids: list[str] = field(default_factory=list)
    page_access_token: str | None = None
    token_expires_at: datetime | None = None
    tasks: list[str] = field(default_factory=list)
    granted_permissions: list[str] = field(default_factory=list)
    publishing_permitted: bool = False
    status: str = "discovered"
    error_message: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class OAuthExchangeDiscoveryResult:
    user: DiscoveredUser
    user_access_token: str
    user_refresh_token: str | None = None
    token_expires_at: datetime | None = None
    granted_permissions: list[str] = field(default_factory=list)
    missing_permissions: list[str] = field(default_factory=list)
    businesses: list[DiscoveredBusiness] = field(default_factory=list)
    accounts: list[DiscoveredPublishingAccount] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    api_version: str | None = None


@dataclass(slots=True)
class OAuthConnectionTestResult:
    valid: bool
    status: str
    user: DiscoveredUser | None = None
    granted_permissions: list[str] = field(default_factory=list)
    missing_permissions: list[str] = field(default_factory=list)
    token_expires_at: datetime | None = None
    error_code: str | None = None
    error_message: str | None = None


class SocialIntegrationAdapter(Protocol):
    metadata: SocialProviderMetadata

    def build_authorize_url(
        self,
        *,
        app_id: str,
        redirect_uri: str,
        state: str,
        include_business_pages: bool = True,
    ) -> tuple[str, list[str]]: ...

    def exchange_oauth_code(
        self,
        *,
        app_id: str,
        app_secret: str,
        code: str,
        redirect_uri: str,
        include_business_pages: bool = True,
    ) -> OAuthExchangeDiscoveryResult: ...

    def discover_assets(
        self,
        *,
        user_access_token: str,
        app_id: str | None = None,
        app_secret: str | None = None,
        include_business_pages: bool = True,
    ) -> tuple[
        list[DiscoveredBusiness],
        list[DiscoveredPublishingAccount],
        list[str],
        list[str],
        list[str],
        datetime | None,
    ]: ...

    def test_connection(
        self,
        *,
        user_access_token: str,
        app_id: str | None = None,
        app_secret: str | None = None,
        include_business_pages: bool = True,
    ) -> OAuthConnectionTestResult: ...


FUTURE_PROVIDER_CATALOG: tuple[SocialProviderMetadata, ...] = (
    SocialProviderMetadata(
        platform_key="instagram",
        display_name="Instagram",
        auth_method="oauth2",
        supports_businesses=True,
        implemented=False,
        status_label="Planned (Not yet implemented)",
        required_scopes=("instagram_basic", "instagram_content_publish", "pages_show_list"),
        notes=(
            "Requires an Instagram Professional account linked to a Facebook Page via Meta Graph."
        ),
    ),
    SocialProviderMetadata(
        platform_key="threads",
        display_name="Threads",
        auth_method="oauth2",
        supports_businesses=False,
        implemented=False,
        status_label="Planned (Not yet implemented)",
        required_scopes=("threads_basic", "threads_content_publish"),
        notes="Uses the official Threads Graph OAuth flow.",
    ),
    SocialProviderMetadata(
        platform_key="telegram",
        display_name="Telegram",
        auth_method="bot_token",
        supports_businesses=False,
        implemented=False,
        status_label="Planned (Not yet implemented)",
        notes="Uses BotFather bot tokens and channel/chat IDs instead of OAuth.",
    ),
    SocialProviderMetadata(
        platform_key="twitter",
        display_name="X / Twitter",
        auth_method="oauth2_pkce",
        supports_businesses=False,
        implemented=False,
        status_label="Planned (Not yet implemented)",
        required_scopes=("tweet.read", "tweet.write", "users.read", "offline.access"),
        notes="Uses OAuth 2.0 PKCE with paid API tier considerations.",
    ),
    SocialProviderMetadata(
        platform_key="youtube",
        display_name="YouTube",
        auth_method="oauth2",
        supports_businesses=False,
        implemented=False,
        status_label="Planned (Not yet implemented)",
        required_scopes=("https://www.googleapis.com/auth/youtube.upload",),
        notes="Uses Google OAuth 2.0 channel authorization.",
    ),
    SocialProviderMetadata(
        platform_key="linkedin",
        display_name="LinkedIn",
        auth_method="oauth2",
        supports_businesses=True,
        implemented=False,
        status_label="Planned (Not yet implemented)",
        required_scopes=("w_member_social", "w_organization_social"),
        notes="Uses LinkedIn OAuth 2.0 for member and organization Pages.",
    ),
    SocialProviderMetadata(
        platform_key="tiktok",
        display_name="TikTok",
        auth_method="oauth2",
        supports_businesses=False,
        implemented=False,
        status_label="Planned (Not yet implemented)",
        required_scopes=("video.publish", "user.info.basic"),
        notes="Uses TikTok Content Posting API OAuth 2.0.",
    ),
)
