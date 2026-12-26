from __future__ import annotations

import contextlib
import secrets
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.core.logging import redact_text
from app.core.security import decrypt_secret, encrypt_secret, hash_token, mask_secret_hint
from app.core.social_identity import normalize_social_platform_key
from app.models.base import ensure_utc, utc_now, utc_now_naive
from app.models.medium import Medium, MediumPlatform
from app.models.platform import Platform
from app.models.publishing import PublishingJob, PublishingSchedule, SocialProfileConnection
from app.models.setting import ApplicationSetting
from app.models.social_integration import (
    SocialAccountAuthorization,
    SocialBusiness,
    SocialOAuthConnection,
    SocialPublishingAccount,
    WebsiteSocialAccountAssignment,
)
from app.models.social_post import SocialPost
from app.models.social_profile import SocialProfile
from app.models.website import Website
from app.repositories.activity_log_repo import ActivityLogRepositoryProtocol
from app.repositories.social_integration_repo import SQLAlchemySocialIntegrationRepository
from app.schemas.social_integration import (
    AccountAuthorizationSummary,
    AssignedWebsiteSummary,
    FacebookAppCredentialsStatusResponse,
    FacebookAppCredentialsUpdateRequest,
    SocialBusinessResponse,
    SocialIntegrationsOverviewResponse,
    SocialOAuthCompleteRequest,
    SocialOAuthConnectionResponse,
    SocialOAuthStartRequest,
    SocialOAuthStartResponse,
    SocialProviderCatalogItem,
    SocialPublishingAccountResponse,
    SocialPublishingAccountUpdateRequest,
    WebsiteAssignmentRemoveResponse,
    WebsiteAssignmentUpdateRequest,
    WebsiteConnectAccountsRequest,
    WebsiteConnectAccountsResponse,
    WebsiteSocialAccountAssignmentResponse,
)
from app.services.publishers.exceptions import PublisherError
from app.services.social.base import DiscoveredBusiness, DiscoveredPublishingAccount
from app.services.social.registry import SocialIntegrationRegistry

FB_APP_ID_SETTING_KEY = "social.facebook.app_id"
FB_APP_SECRET_SETTING_KEY = "social.facebook.app_secret"
EXPIRING_SOON_DAYS = 7
MAX_URL_COLUMN_LENGTH = 2048

ACCOUNT_STATUS_LABELS: dict[str, str] = {
    "publishing_permitted": "Publishing permitted",
    "connected": "Connected",
    "discovered": "Discovered (no Page publish token)",
    "missing_permissions": "Missing permissions",
    "reauthorization_required": "Reauthorization required",
    "disconnected": "Disconnected",
}


def _safe_text(value: str | None, max_len: int) -> str | None:
    if value is None:
        return None
    cleaned = str(value).strip()
    if not cleaned:
        return None
    return cleaned[:max_len]


def _safe_url(value: str | None, max_len: int = MAX_URL_COLUMN_LENGTH) -> str | None:
    """Keep valid URLs intact up to column capacity; never slice signed CDN URLs mid-query."""
    if value is None:
        return None
    cleaned = str(value).strip()
    if not cleaned or len(cleaned) > max_len:
        return None
    return cleaned


def _safe_page_url(
    value: str | None,
    platform_key: str,
    external_account_id: str,
    max_len: int = MAX_URL_COLUMN_LENGTH,
) -> str | None:
    valid = _safe_url(value, max_len=max_len)
    if valid is not None:
        return valid
    if platform_key == "facebook" and external_account_id:
        return f"https://www.facebook.com/{external_account_id}"[:max_len]
    return None


def _format_medium_frequency(medium: Medium | None, kind: str) -> str:
    if medium is None:
        return "Not assigned"
    count = getattr(medium, f"{kind}_count", None)
    freq = getattr(medium, f"{kind}_frequency", None)
    if count is not None and freq:
        if count == 0:
            return "Disabled (0)"
        return f"{count} / {freq}"
    for unit, label in (("day", "daily"), ("week", "weekly"), ("month", "monthly")):
        val = getattr(medium, f"{kind}s_per_{unit}", None)
        if val is not None:
            return "Disabled (0)" if val == 0 else f"{val} / {label}"
    return "Not set"


class SocialIntegrationService:
    """Centralized OAuth, Business/Page discovery, account registry, and website connections."""

    def __init__(
        self,
        *,
        db: Session,
        settings: Settings,
        activity_repo: ActivityLogRepositoryProtocol,
        registry: SocialIntegrationRegistry | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.activity_repo = activity_repo
        self.repo = SQLAlchemySocialIntegrationRepository(db)
        self.registry = registry or SocialIntegrationRegistry(settings=settings)

    # ---- Settings-level Encrypted Meta App Credentials ----
    def _get_setting_secret(self, key: str) -> str | None:
        row = self.db.scalar(
            select(ApplicationSetting).where(ApplicationSetting.setting_key == key)
        )
        if row is None or not row.encrypted_value:
            return None
        try:
            return decrypt_secret(row.encrypted_value, self.settings.app_encryption_key)
        except Exception:
            return None

    def _upsert_setting_secret(
        self, key: str, value: str, *, label: str, description: str, user_id: int | None
    ) -> None:
        del label
        encrypted = encrypt_secret(value.strip(), self.settings.app_encryption_key)
        row = self.db.scalar(
            select(ApplicationSetting).where(ApplicationSetting.setting_key == key)
        )
        if row is None:
            row = ApplicationSetting(
                setting_key=key,
                category="social_integrations",
                description=description[:255],
                is_secret=True,
                value_json=None,
                encrypted_value=encrypted,
                updated_by=user_id,
            )
            self.db.add(row)
        else:
            row.encrypted_value = encrypted
            row.updated_by = user_id
        self.db.commit()

    def _default_redirect_uri(self) -> str:
        return f"{self.settings.app_url.rstrip('/')}/settings?social_oauth_callback=1"

    def _validate_redirect_uri(self, raw_uri: str | None) -> str:
        candidate = (raw_uri or self._default_redirect_uri()).strip()
        parsed = urlparse(candidate)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValidationAppError("OAuth redirect URI must be a valid http/https URL.")
        host = (parsed.hostname or "").lower()
        app_host = (urlparse(self.settings.app_url).hostname or "").lower()
        allowed_hosts = {app_host, "127.0.0.1", "localhost"} | (
            self.settings.oauth_allowed_redirect_host_set
        )
        if host not in allowed_hosts:
            raise ValidationAppError(
                f"Untrusted OAuth redirect host '{host}'. Register host via APP_URL or "
                "OAUTH_ALLOWED_REDIRECT_HOSTS."
            )
        if host not in {"127.0.0.1", "localhost"} and parsed.scheme != "https":
            raise ValidationAppError(
                "Non-local OAuth redirect URIs must use HTTPS."
            )
        return candidate

    def get_facebook_app_status(self) -> FacebookAppCredentialsStatusResponse:
        app_id = self._get_setting_secret(FB_APP_ID_SETTING_KEY)
        app_secret = self._get_setting_secret(FB_APP_SECRET_SETTING_KEY)
        if not app_id or not app_secret:
            for conn in self.repo.list_oauth_connections(platform_key="facebook"):
                if not app_id and conn.encrypted_app_id:
                    with contextlib.suppress(Exception):
                        app_id = decrypt_secret(
                            conn.encrypted_app_id, self.settings.app_encryption_key
                        )
                if not app_secret and conn.encrypted_app_secret:
                    with contextlib.suppress(Exception):
                        app_secret = decrypt_secret(
                            conn.encrypted_app_secret, self.settings.app_encryption_key
                        )
        return FacebookAppCredentialsStatusResponse(
            app_id_configured=bool(app_id),
            app_secret_configured=bool(app_secret),
            app_id_masked=mask_secret_hint(app_id) if app_id else None,
            app_secret_masked=mask_secret_hint(app_secret) if app_secret else None,
            default_redirect_uri=self._default_redirect_uri(),
        )

    def save_facebook_app_credentials(
        self,
        payload: FacebookAppCredentialsUpdateRequest,
        *,
        user_id: int | None,
        ip_address: str | None,
    ) -> FacebookAppCredentialsStatusResponse:
        changed = False
        if payload.app_id is not None and payload.app_id.strip():
            self._upsert_setting_secret(
                FB_APP_ID_SETTING_KEY,
                payload.app_id,
                label="Meta / Facebook App ID",
                description="Encrypted Meta App ID used for centralized Facebook OAuth.",
                user_id=user_id,
            )
            changed = True
        if payload.app_secret is not None and payload.app_secret.strip():
            self._upsert_setting_secret(
                FB_APP_SECRET_SETTING_KEY,
                payload.app_secret,
                label="Meta / Facebook App Secret",
                description="Encrypted Meta App Secret used for centralized Facebook OAuth.",
                user_id=user_id,
            )
            changed = True
        if changed:
            self.activity_repo.create(
                user_id=user_id,
                actor_type="admin",
                category="social_integrations",
                action="social_integrations.facebook_app_updated",
                level="info",
                message="Updated encrypted Meta App credentials in Settings.",
                metadata={"platform_key": "facebook"},
                ip_address=ip_address,
            )
        return self.get_facebook_app_status()

    def _resolve_facebook_app_creds(
        self,
        *,
        override_app_id: str | None = None,
        override_app_secret: str | None = None,
        connection: SocialOAuthConnection | None = None,
    ) -> tuple[str | None, str | None]:
        app_id = (override_app_id or "").strip() or None
        app_secret = (override_app_secret or "").strip() or None
        if not app_id and connection and connection.encrypted_app_id:
            with contextlib.suppress(Exception):
                app_id = decrypt_secret(
                    connection.encrypted_app_id, self.settings.app_encryption_key
                )
        if not app_secret and connection and connection.encrypted_app_secret:
            with contextlib.suppress(Exception):
                app_secret = decrypt_secret(
                    connection.encrypted_app_secret, self.settings.app_encryption_key
                )
        if not app_id:
            app_id = self._get_setting_secret(FB_APP_ID_SETTING_KEY)
        if not app_secret:
            app_secret = self._get_setting_secret(FB_APP_SECRET_SETTING_KEY)
        if not app_id or not app_secret:
            for conn in self.repo.list_oauth_connections(platform_key="facebook"):
                if not app_id and conn.encrypted_app_id:
                    with contextlib.suppress(Exception):
                        app_id = decrypt_secret(
                            conn.encrypted_app_id, self.settings.app_encryption_key
                        )
                if not app_secret and conn.encrypted_app_secret:
                    with contextlib.suppress(Exception):
                        app_secret = decrypt_secret(
                            conn.encrypted_app_secret, self.settings.app_encryption_key
                        )
        return app_id, app_secret

    # ---- Overview & Serialization ----
    def _platform_map(self) -> dict[str, Platform]:
        rows = list(self.db.scalars(select(Platform)).all())
        return {row.platform_key: row for row in rows}

    def _default_social_medium_for_platform(self, platform_key: str) -> Medium | None:
        norm = normalize_social_platform_key(platform_key)
        rows = list(
            self.db.execute(
                select(Medium, MediumPlatform)
                .join(MediumPlatform, MediumPlatform.id == Medium.platform_id)
                .where(
                    MediumPlatform.category == "social",
                    MediumPlatform.is_active.is_(True),
                    Medium.is_active.is_(True),
                    Medium.is_archived.is_(False),
                )
                .order_by(Medium.id.asc())
            ).tuples()
        )
        matching = [
            medium
            for medium, mp in rows
            if normalize_social_platform_key(mp.key) == norm
        ]
        return matching[0] if matching else None

    def _serialize_oauth_connection(
        self,
        conn: SocialOAuthConnection,
        *,
        auths: list[SocialAccountAuthorization],
    ) -> SocialOAuthConnectionResponse:
        now = utc_now_naive()
        expires_soon = bool(
            conn.token_expires_at is not None
            and now < conn.token_expires_at <= now + timedelta(days=EXPIRING_SOON_DAYS)
        )
        effective_status = conn.status
        if (
            conn.token_expires_at is not None
            and conn.token_expires_at <= now
            and conn.status in {"connected", "expiring_soon"}
        ):
            effective_status = "reauthorization_required"
        elif expires_soon and conn.status == "connected":
            effective_status = "expiring_soon"

        biz_ids = {a.business_id for a in auths if a.business_id is not None}
        active_auths = [a for a in auths if a.status != "disconnected"]
        permitted = sum(1 for a in active_auths if a.publishing_permitted)
        meta = dict(conn.metadata_json or {})
        return SocialOAuthConnectionResponse(
            id=conn.id,
            platform_key=conn.platform_key,
            external_user_id=conn.external_user_id,
            account_name=conn.account_name,
            account_email=conn.account_email,
            profile_image_url=conn.profile_image_url,
            auth_method=conn.auth_method,
            status=effective_status,
            include_business_pages=bool(conn.include_business_pages),
            api_version=conn.api_version,
            granted_permissions=list(conn.granted_permissions_json or []),
            missing_permissions=list(conn.missing_permissions_json or []),
            token_expires_at=ensure_utc(conn.token_expires_at),
            expires_soon=expires_soon,
            last_synced_at=ensure_utc(conn.last_synced_at),
            last_tested_at=ensure_utc(conn.last_tested_at),
            last_error_code=conn.last_error_code,
            last_error_message=conn.last_error_message,
            business_count=len(biz_ids),
            discovered_accounts_count=len(active_auths),
            publishing_permitted_count=permitted,
            migration_review_required=bool(meta.get("migration_review_required")),
            migration_note=meta.get("migration_note"),
            warnings=[str(w) for w in (meta.get("warnings") or []) if str(w).strip()],
            created_at=ensure_utc(conn.created_at) or utc_now(),
            updated_at=ensure_utc(conn.updated_at) or utc_now(),
        )

    def _serialize_publishing_account(
        self,
        account: SocialPublishingAccount,
        *,
        platforms_by_key: dict[str, Platform],
        oauth_by_id: dict[int, SocialOAuthConnection],
        biz_by_id: dict[int, SocialBusiness],
        websites_by_id: dict[int, Website],
        mediums_by_id: dict[int, Medium],
        current_website_id: int | None = None,
    ) -> SocialPublishingAccountResponse:
        auth_rows = self.repo.list_authorizations_for_account(account.id)
        auth_summaries = [
            AccountAuthorizationSummary(
                id=a.id,
                oauth_connection_id=a.oauth_connection_id,
                oauth_account_name=(
                    oauth_by_id[a.oauth_connection_id].account_name
                    if a.oauth_connection_id in oauth_by_id
                    else f"OAuth #{a.oauth_connection_id}"
                ),
                oauth_status=(
                    oauth_by_id[a.oauth_connection_id].status
                    if a.oauth_connection_id in oauth_by_id
                    else "disconnected"
                ),
                business_id=a.business_id,
                business_name=(
                    biz_by_id[a.business_id].name
                    if a.business_id and a.business_id in biz_by_id
                    else None
                ),
                relationship_type=a.relationship_type,
                publishing_permitted=bool(a.publishing_permitted),
                status=a.status,
                tasks=list(a.tasks_json or []),
                granted_permissions=list(a.granted_permissions_json or []),
                token_expires_at=ensure_utc(a.token_expires_at),
                last_verified_at=ensure_utc(a.last_verified_at),
                last_error_message=a.last_error_message,
            )
            for a in auth_rows
        ]
        assign_rows = self.repo.list_assignments_for_account(account.id)
        assigned_websites = [
            AssignedWebsiteSummary(
                website_id=row.website_id,
                website_name=(
                    websites_by_id[row.website_id].name
                    if row.website_id in websites_by_id
                    else f"Website #{row.website_id}"
                ),
                assignment_id=row.id,
                social_profile_id=row.social_profile_id,
                is_active=bool(row.is_active),
            )
            for row in assign_rows
        ]
        medium = mediums_by_id.get(account.medium_id) if account.medium_id else None
        if medium is None:
            medium = self._default_social_medium_for_platform(account.platform_key)
        plat = platforms_by_key.get(account.platform_key)
        readiness_label = ACCOUNT_STATUS_LABELS.get(
            account.status, account.status.replace("_", " ").title()
        )
        return SocialPublishingAccountResponse(
            id=account.id,
            platform_key=account.platform_key,
            platform_display_name=plat.display_name if plat else account.platform_key.title(),
            external_account_id=account.external_account_id,
            account_name=account.account_name,
            account_type=account.account_type,
            profile_url=account.profile_url,
            profile_image_url=account.profile_image_url,
            category=account.category,
            medium_id=medium.id if medium else account.medium_id,
            medium_name=medium.account_name if medium else None,
            backlink_frequency_label=_format_medium_frequency(medium, "backlink_post"),
            random_frequency_label=_format_medium_frequency(medium, "random_post"),
            is_active=bool(account.is_active),
            status=account.status,
            publishing_permitted=bool(account.publishing_permitted),
            publishing_readiness_label=readiness_label,
            permissions=list(account.permissions_json or []),
            business_associations=list(account.business_associations_json or []),
            authorizations=auth_summaries,
            assigned_websites=assigned_websites,
            is_assigned_to_current_website=any(
                a.website_id == current_website_id for a in assigned_websites
            )
            if current_website_id is not None
            else False,
            last_synced_at=ensure_utc(account.last_synced_at),
            created_at=ensure_utc(account.created_at) or utc_now(),
            updated_at=ensure_utc(account.updated_at) or utc_now(),
        )

    def get_overview(
        self, *, platform_key: str | None = None
    ) -> SocialIntegrationsOverviewResponse:
        providers = [
            SocialProviderCatalogItem(
                platform_key=p.platform_key,
                display_name=p.display_name,
                auth_method=p.auth_method,
                supports_businesses=p.supports_businesses,
                implemented=p.implemented,
                status_label=p.status_label,
                required_scopes=list(p.required_scopes),
                optional_scopes=list(p.optional_scopes),
                api_version=p.api_version,
                notes=p.notes,
            )
            for p in self.registry.catalog()
        ]
        oauth_rows = self.repo.list_oauth_connections(platform_key=platform_key)
        oauth_by_id = {row.id: row for row in oauth_rows}
        biz_rows = self.repo.list_businesses(platform_key=platform_key)
        biz_by_id = {row.id: row for row in biz_rows}
        account_rows = self.repo.list_publishing_accounts(platform_key=platform_key)
        platforms_by_key = self._platform_map()
        websites_by_id = {w.id: w for w in self.db.scalars(select(Website)).all()}
        mediums_by_id = {m.id: m for m in self.db.scalars(select(Medium)).all()}

        auths_by_oauth: dict[int, list[SocialAccountAuthorization]] = {
            row.id: self.repo.list_authorizations_for_oauth(row.id) for row in oauth_rows
        }
        pages_by_biz: dict[int, set[int]] = {}
        for auths in auths_by_oauth.values():
            for a in auths:
                if a.business_id is not None and a.status != "disconnected":
                    pages_by_biz.setdefault(a.business_id, set()).add(a.publishing_account_id)

        return SocialIntegrationsOverviewResponse(
            providers=providers,
            facebook_app=self.get_facebook_app_status(),
            oauth_connections=[
                self._serialize_oauth_connection(c, auths=auths_by_oauth.get(c.id, []))
                for c in oauth_rows
            ],
            businesses=[
                SocialBusinessResponse(
                    id=b.id,
                    platform_key=b.platform_key,
                    external_business_id=b.external_business_id,
                    name=b.name,
                    page_count=len(pages_by_biz.get(b.id, set())),
                    last_synced_at=ensure_utc(b.last_synced_at),
                )
                for b in biz_rows
            ],
            publishing_accounts=[
                self._serialize_publishing_account(
                    acc,
                    platforms_by_key=platforms_by_key,
                    oauth_by_id=oauth_by_id,
                    biz_by_id=biz_by_id,
                    websites_by_id=websites_by_id,
                    mediums_by_id=mediums_by_id,
                )
                for acc in account_rows
            ],
        )

    # ---- Centralized OAuth Flows ----
    def start_oauth(
        self,
        payload: SocialOAuthStartRequest,
        *,
        user_id: int | None,
        ip_address: str | None,
    ) -> SocialOAuthStartResponse:
        platform_key = payload.platform_key.strip().lower()
        adapter = self.registry.get(platform_key)
        redirect_uri = self._validate_redirect_uri(payload.redirect_uri)

        reconnect_conn: SocialOAuthConnection | None = None
        if payload.reconnect_connection_id is not None:
            reconnect_conn = self.repo.get_oauth_connection(payload.reconnect_connection_id)
            if reconnect_conn is None or reconnect_conn.platform_key != platform_key:
                raise NotFoundError(
                    f"OAuth connection #{payload.reconnect_connection_id} not found."
                )

        if payload.app_id and payload.app_id.strip():
            self._upsert_setting_secret(
                FB_APP_ID_SETTING_KEY,
                payload.app_id,
                label="Meta / Facebook App ID",
                description="Encrypted Meta App ID used for centralized Facebook OAuth.",
                user_id=user_id,
            )
        if payload.app_secret and payload.app_secret.strip():
            self._upsert_setting_secret(
                FB_APP_SECRET_SETTING_KEY,
                payload.app_secret,
                label="Meta / Facebook App Secret",
                description="Encrypted Meta App Secret used for centralized Facebook OAuth.",
                user_id=user_id,
            )

        app_id, app_secret = self._resolve_facebook_app_creds(
            override_app_id=payload.app_id,
            override_app_secret=payload.app_secret,
            connection=reconnect_conn,
        )
        if not app_id or not app_secret:
            raise ValidationAppError(
                "Configure Meta App ID and App Secret in Settings > Social Media Integrations "
                "before connecting a Facebook account."
            )

        raw_state = secrets.token_urlsafe(32)
        try:
            auth_url, requested_scopes = adapter.build_authorize_url(
                app_id=app_id,
                redirect_uri=redirect_uri,
                state=raw_state,
                include_business_pages=payload.include_business_pages,
            )
        except PublisherError as exc:
            raise ValidationAppError(str(exc)) from exc

        self.repo.create_state_session(
            {
                "state_hash": hash_token(raw_state),
                "platform_key": platform_key,
                "oauth_connection_id": reconnect_conn.id if reconnect_conn else None,
                "redirect_uri": redirect_uri,
                "include_business_pages": payload.include_business_pages,
                "encrypted_app_id": encrypt_secret(app_id, self.settings.app_encryption_key),
                "encrypted_app_secret": encrypt_secret(
                    app_secret, self.settings.app_encryption_key
                ),
                "requested_scopes_json": requested_scopes,
                "status": "pending",
                "initiated_by": user_id,
                "expires_at": utc_now_naive() + timedelta(minutes=15),
            }
        )
        self.activity_repo.create(
            user_id=user_id,
            actor_type="admin",
            category="social_integrations",
            action="social_oauth.started",
            level="info",
            message=(
                f"Initiated centralized {adapter.metadata.display_name} OAuth flow"
                + (
                    f" (reconnect #{reconnect_conn.id})"
                    if reconnect_conn
                    else " (new account)"
                )
                + "."
            ),
            metadata={"platform_key": platform_key},
            ip_address=ip_address,
        )
        return SocialOAuthStartResponse(
            authorization_url=auth_url,
            state=raw_state,
            requested_scopes=requested_scopes,
            redirect_uri=redirect_uri,
        )

    def complete_oauth(
        self,
        payload: SocialOAuthCompleteRequest,
        *,
        user_id: int | None,
        ip_address: str | None,
    ) -> SocialOAuthConnectionResponse:
        state_row = self.repo.get_state_by_hash(hash_token(payload.state))
        now = utc_now_naive()
        if state_row is None or state_row.status != "pending":
            raise ValidationAppError("OAuth state token is invalid or has already been used.")
        if state_row.expires_at < now:
            self.repo.mark_state_status(state_row.id, "expired", consumed_at=now)
            raise ValidationAppError("OAuth state session expired. Restart Connect Account.")

        if payload.error:
            self.repo.mark_state_status(state_row.id, "failed", consumed_at=now)
            safe_err = redact_text(payload.error_description or payload.error)[:500]
            raise ValidationAppError(f"Authorization failed: {safe_err}")
        if not payload.code or not payload.code.strip():
            self.repo.mark_state_status(state_row.id, "failed", consumed_at=now)
            raise ValidationAppError("OAuth callback did not include an authorization code.")

        self.repo.mark_state_status(state_row.id, "consumed", consumed_at=now)
        adapter = self.registry.get(state_row.platform_key)

        app_id = (
            decrypt_secret(state_row.encrypted_app_id, self.settings.app_encryption_key)
            if state_row.encrypted_app_id
            else self._get_setting_secret(FB_APP_ID_SETTING_KEY)
        )
        app_secret = (
            decrypt_secret(state_row.encrypted_app_secret, self.settings.app_encryption_key)
            if state_row.encrypted_app_secret
            else self._get_setting_secret(FB_APP_SECRET_SETTING_KEY)
        )
        if not app_id or not app_secret:
            raise ValidationAppError(
                "Stored Meta App credentials are unavailable for OAuth exchange."
            )

        state_platform_key = state_row.platform_key
        state_redirect_uri = state_row.redirect_uri
        state_include_business_pages = bool(state_row.include_business_pages)
        state_oauth_connection_id = state_row.oauth_connection_id

        # Release the DB transaction before external Meta Graph API calls so pool_pre_ping
        # guarantees a fresh MySQL connection even if asset discovery takes tens of seconds.
        self.db.rollback()

        try:
            result = adapter.exchange_oauth_code(
                app_id=app_id,
                app_secret=app_secret,
                code=payload.code.strip(),
                redirect_uri=state_redirect_uri,
                include_business_pages=state_include_business_pages,
            )
        except PublisherError as exc:
            raise ValidationAppError(redact_text(str(exc))[:500]) from exc

        oauth_status = (
            "missing_permissions"
            if any(
                s in result.missing_permissions for s in adapter.metadata.required_scopes
            )
            else "connected"
        )
        conn = self.repo.upsert_oauth_connection(
            platform_key=state_platform_key,
            external_user_id=result.user.external_user_id[:255],
            connection_id=state_oauth_connection_id,
            data={
                "account_name": _safe_text(result.user.account_name, 255)
                or f"Facebook User {result.user.external_user_id}"[:255],
                "account_email": _safe_text(result.user.account_email, 255),
                "profile_image_url": _safe_url(result.user.profile_image_url),
                "auth_method": adapter.metadata.auth_method[:32],
                "status": oauth_status[:32],
                "include_business_pages": state_include_business_pages,
                "api_version": _safe_text(result.api_version, 32),
                "granted_permissions_json": result.granted_permissions,
                "missing_permissions_json": result.missing_permissions,
                "encrypted_app_id": encrypt_secret(app_id, self.settings.app_encryption_key),
                "encrypted_app_secret": encrypt_secret(
                    app_secret, self.settings.app_encryption_key
                ),
                "encrypted_access_token": encrypt_secret(
                    result.user_access_token, self.settings.app_encryption_key
                ),
                "encrypted_refresh_token": (
                    encrypt_secret(result.user_refresh_token, self.settings.app_encryption_key)
                    if result.user_refresh_token
                    else None
                ),
                "token_expires_at": result.token_expires_at,
                "last_synced_at": now,
                "last_tested_at": now,
                "last_error_code": None,
                "last_error_message": None,
                "metadata_json": {
                    "warnings": result.warnings,
                    "migration_review_required": False,
                },
            },
        )
        self._persist_discovered_assets(
            conn=conn,
            businesses=result.businesses,
            accounts=result.accounts,
            synced_at=now,
        )
        self.db.commit()
        self.activity_repo.create(
            user_id=user_id,
            actor_type="admin",
            category="social_integrations",
            action="social_oauth.connected",
            level="info",
            message=(
                f"Connected {adapter.metadata.display_name} account '{conn.account_name}': "
                f"discovered {len(result.businesses)} business(es) and "
                f"{len(result.accounts)} page(s)."
            ),
            metadata={
                "oauth_connection_id": conn.id,
                "platform_key": conn.platform_key,
                "businesses_discovered": len(result.businesses),
                "accounts_discovered": len(result.accounts),
            },
            ip_address=ip_address,
        )
        return self._serialize_oauth_connection(
            conn, auths=self.repo.list_authorizations_for_oauth(conn.id)
        )

    def _persist_discovered_assets(
        self,
        *,
        conn: SocialOAuthConnection,
        businesses: list[DiscoveredBusiness],
        accounts: list[DiscoveredPublishingAccount],
        synced_at: datetime,
    ) -> None:
        biz_by_ext: dict[str, SocialBusiness] = {}
        for biz in businesses:
            biz_row = self.repo.upsert_business(
                platform_key=conn.platform_key,
                external_business_id=biz.external_business_id[:255],
                name=_safe_text(biz.name, 255) or biz.external_business_id[:255],
                metadata=biz.metadata,
            )
            biz_by_ext[biz.external_business_id] = biz_row

        default_medium = self._default_social_medium_for_platform(conn.platform_key)
        touched_account_ids: set[int] = set()
        seen_ext_ids: set[str] = set()

        for disc in accounts:
            ext_id = disc.external_account_id[:255]
            seen_ext_ids.add(ext_id)
            existing_acc = self.repo.get_publishing_account_by_external(
                conn.platform_key, ext_id
            )
            acc_data: dict[str, Any] = {
                "account_name": _safe_text(disc.account_name, 255) or ext_id,
                "account_type": _safe_text(disc.account_type, 64) or "facebook_page",
                "profile_url": _safe_page_url(disc.profile_url, conn.platform_key, ext_id),
                "profile_image_url": _safe_url(disc.profile_image_url),
                "category": _safe_text(disc.category, 150),
                "last_synced_at": synced_at,
                "metadata_json": {
                    **((existing_acc.metadata_json or {}) if existing_acc else {}),
                    **disc.metadata,
                },
            }
            if existing_acc is None:
                acc_data["is_active"] = True
                acc_data["medium_id"] = default_medium.id if default_medium else None
                acc_data["status"] = disc.status[:32]
                acc_data["publishing_permitted"] = disc.publishing_permitted
                acc_data["permissions_json"] = disc.granted_permissions
                acc_data["business_associations_json"] = []
            elif existing_acc.medium_id is None and default_medium is not None:
                acc_data["medium_id"] = default_medium.id

            acc_row = self.repo.upsert_publishing_account(
                platform_key=conn.platform_key,
                external_account_id=ext_id,
                data=acc_data,
            )
            touched_account_ids.add(acc_row.id)

            primary_biz_id = (
                biz_by_ext[disc.business_external_ids[0]].id
                if disc.business_external_ids and disc.business_external_ids[0] in biz_by_ext
                else None
            )
            # Merge business associations cleanly across all discoveries
            existing_assocs = list(acc_row.business_associations_json or [])
            assoc_by_ext = {
                str(item.get("external_business_id")): item
                for item in existing_assocs
                if isinstance(item, dict) and item.get("external_business_id")
            }
            for ext_biz_id in disc.business_external_ids:
                biz_obj = biz_by_ext.get(ext_biz_id)
                if biz_obj is not None:
                    assoc_by_ext[ext_biz_id] = {
                        "business_id": biz_obj.id,
                        "external_business_id": biz_obj.external_business_id,
                        "name": biz_obj.name,
                        "relationship_type": disc.relationship_type,
                    }
            acc_row.business_associations_json = list(assoc_by_ext.values())

            self.repo.upsert_authorization(
                publishing_account_id=acc_row.id,
                oauth_connection_id=conn.id,
                data={
                    "business_id": primary_biz_id,
                    "relationship_type": _safe_text(disc.relationship_type, 32) or "direct",
                    "encrypted_page_access_token": (
                        encrypt_secret(disc.page_access_token, self.settings.app_encryption_key)
                        if disc.page_access_token
                        else None
                    ),
                    "token_expires_at": disc.token_expires_at or conn.token_expires_at,
                    "tasks_json": disc.tasks,
                    "granted_permissions_json": disc.granted_permissions,
                    "publishing_permitted": disc.publishing_permitted,
                    "status": disc.status[:32],
                    "last_verified_at": synced_at,
                    "last_error_message": _safe_text(disc.error_message, 500),
                },
            )

        # Any previously discovered authorization on this OAuth connection no longer returned
        for existing_auth in self.repo.list_authorizations_for_oauth(conn.id):
            acc = self.repo.get_publishing_account(existing_auth.publishing_account_id)
            if acc is None:
                continue
            if acc.external_account_id not in seen_ext_ids:
                existing_auth.status = "reauthorization_required"
                existing_auth.publishing_permitted = False
                existing_auth.encrypted_page_access_token = None
                existing_auth.last_error_message = (
                    "Page was not returned during the latest refresh for this OAuth account."
                )
                touched_account_ids.add(acc.id)

        for acc_id in touched_account_ids:
            self._recompute_account_status_and_sync_profiles(acc_id)

    def _recompute_account_status_and_sync_profiles(self, publishing_account_id: int) -> None:
        account = self.repo.get_publishing_account(publishing_account_id)
        if account is None:
            return
        auths = self.repo.list_authorizations_for_account(account.id)
        oauth_map = {
            c.id: c
            for c in self.repo.list_oauth_connections(platform_key=account.platform_key)
        }
        now = utc_now_naive()

        valid_permitted: list[SocialAccountAuthorization] = []
        valid_connected: list[SocialAccountAuthorization] = []
        valid_discovered: list[SocialAccountAuthorization] = []
        missing_perm: list[SocialAccountAuthorization] = []
        reauth_needed: list[SocialAccountAuthorization] = []
        merged_perms: list[str] = []

        for auth in auths:
            oauth = oauth_map.get(auth.oauth_connection_id)
            oauth_expired = bool(
                oauth
                and oauth.token_expires_at is not None
                and oauth.token_expires_at <= now
            )
            if oauth is None or oauth.status == "disconnected" or auth.status == "disconnected":
                continue
            for p in auth.granted_permissions_json or []:
                if p not in merged_perms:
                    merged_perms.append(p)
            if oauth.status in {"reauthorization_required", "expired"} or oauth_expired:
                reauth_needed.append(auth)
            elif auth.publishing_permitted and auth.encrypted_page_access_token:
                valid_permitted.append(auth)
            elif auth.status == "missing_permissions":
                missing_perm.append(auth)
            elif auth.status == "connected":
                valid_connected.append(auth)
            elif auth.status == "discovered":
                valid_discovered.append(auth)
            else:
                reauth_needed.append(auth)

        if valid_permitted:
            account.status = "publishing_permitted"
            account.publishing_permitted = True
        elif valid_connected:
            account.status = "connected"
            account.publishing_permitted = False
        elif missing_perm:
            account.status = "missing_permissions"
            account.publishing_permitted = False
        elif valid_discovered:
            account.status = "discovered"
            account.publishing_permitted = False
        elif reauth_needed:
            account.status = "reauthorization_required"
            account.publishing_permitted = False
        else:
            account.status = "disconnected"
            account.publishing_permitted = False
        account.permissions_json = merged_perms
        self.db.flush()

        # Sync bridged website SocialProfile & SocialProfileConnection rows
        best_auth = valid_permitted[0] if valid_permitted else None
        conn_status = (
            "connected"
            if account.status == "publishing_permitted"
            else "configured"
            if account.status in {"connected", "discovered"}
            else "missing_permissions"
            if account.status == "missing_permissions"
            else "expired"
            if account.status == "reauthorization_required"
            else "disconnected"
        )
        elig_status = (
            "eligible"
            if account.publishing_permitted
            else "restricted"
            if account.status in {"missing_permissions", "discovered"}
            else "ineligible"
        )
        elig_notes = _safe_text(
            best_auth.last_error_message
            if best_auth
            else ACCOUNT_STATUS_LABELS.get(account.status, account.status),
            500,
        )

        assignments = self.repo.list_assignments_for_account(account.id)
        for assign in assignments:
            if not assign.social_profile_id:
                continue
            prof = self.db.get(SocialProfile, assign.social_profile_id)
            if prof is None:
                continue
            prof.profile_name = account.account_name[:150]
            prof.profile_url = _safe_page_url(
                account.profile_url, account.platform_key, account.external_account_id
            )
            prof.external_account_id = account.external_account_id[:255]
            prof.profile_image_url = _safe_url(account.profile_image_url)
            prof.publishing_account_id = account.id
            if account.medium_id is not None:
                prof.medium_id = account.medium_id
                assign.medium_id = account.medium_id
            prof.is_active = bool(account.is_active and assign.is_active)
            prof.publishing_method = "api"
            prof.credential_status = (
                "configured" if account.status != "disconnected" else "not_configured"
            )
            prof.publishing_eligibility_status = elig_status
            prof.publishing_eligibility_reason = elig_notes
            prof.granted_permissions_json = list(account.permissions_json or [])

            # Keep bridged SocialProfileConnection synced for publishing/preflight checks.
            spc = self.db.scalar(
                select(SocialProfileConnection).where(
                    SocialProfileConnection.social_profile_id == prof.id
                )
            )
            if spc is not None:
                spc.connection_status = conn_status
                spc.eligibility_status = elig_status
                spc.eligibility_notes = elig_notes
                spc.external_account_id = account.external_account_id[:255]
                spc.external_display_name = account.account_name[:255]
                spc.target_resource_id = account.external_account_id[:255]
                spc.target_resource_name = account.account_name[:255]
                spc.profile_url = _safe_page_url(
                    account.profile_url, account.platform_key, account.external_account_id
                )
                spc.granted_permissions_json = list(account.permissions_json or [])
                spc.last_verified_at = account.last_synced_at
        self.db.flush()

    def refresh_oauth_connection(
        self,
        connection_id: int,
        *,
        user_id: int | None,
        ip_address: str | None,
    ) -> SocialOAuthConnectionResponse:
        conn = self.repo.get_oauth_connection(connection_id)
        if conn is None:
            raise NotFoundError(f"OAuth connection #{connection_id} not found.")
        if conn.status == "disconnected" or not conn.encrypted_access_token:
            raise ConflictError(
                "This account is disconnected. Click Reconnect Account to authorize it again."
            )
        platform_key = conn.platform_key
        include_business_pages = bool(conn.include_business_pages)
        adapter = self.registry.get(platform_key)
        user_token = decrypt_secret(
            conn.encrypted_access_token, self.settings.app_encryption_key
        )
        app_id, app_secret = self._resolve_facebook_app_creds(connection=conn)
        # Release DB connection during external Meta Graph API calls so long paginated
        # discovery never hits MySQL wait_timeout inside an open transaction.
        self.db.rollback()
        now = utc_now_naive()
        try:
            (
                businesses,
                accounts,
                granted,
                missing,
                warnings,
                expires_at,
            ) = adapter.discover_assets(
                user_access_token=user_token,
                app_id=app_id,
                app_secret=app_secret,
                include_business_pages=include_business_pages,
            )
        except PublisherError as exc:
            conn = self.repo.get_oauth_connection(connection_id)
            if conn is None:
                raise NotFoundError(f"OAuth connection #{connection_id} not found.") from exc
            err_status = (
                "reauthorization_required"
                if exc.error_category in {"expired_credentials", "invalid_credentials"}
                else "error"
            )
            conn.status = err_status
            conn.last_error_code = _safe_text(exc.code, 64)
            conn.last_error_message = redact_text(str(exc))[:500]
            conn.last_tested_at = now
            self.db.flush()
            for auth in self.repo.list_authorizations_for_oauth(conn.id):
                self._recompute_account_status_and_sync_profiles(auth.publishing_account_id)
            self.db.commit()
            raise ValidationAppError(conn.last_error_message) from exc

        conn = self.repo.get_oauth_connection(connection_id)
        if conn is None:
            raise NotFoundError(f"OAuth connection #{connection_id} not found.")
        conn.status = (
            "missing_permissions"
            if any(s in missing for s in adapter.metadata.required_scopes)
            else "connected"
        )
        conn.granted_permissions_json = granted
        conn.missing_permissions_json = missing
        if expires_at is not None:
            conn.token_expires_at = expires_at
        conn.last_synced_at = now
        conn.last_tested_at = now
        conn.last_error_code = None
        conn.last_error_message = None
        conn.metadata_json = {**(conn.metadata_json or {}), "warnings": warnings}
        self._persist_discovered_assets(
            conn=conn, businesses=businesses, accounts=accounts, synced_at=now
        )
        self.db.commit()
        self.activity_repo.create(
            user_id=user_id,
            actor_type="admin",
            category="social_integrations",
            action="social_oauth.refreshed",
            level="info",
            message=(
                f"Refreshed {conn.account_name}: {len(businesses)} business(es) and "
                f"{len(accounts)} page(s)."
            )[:500],
            metadata={"oauth_connection_id": conn.id},
            ip_address=ip_address,
        )
        return self._serialize_oauth_connection(
            conn, auths=self.repo.list_authorizations_for_oauth(conn.id)
        )

    def test_oauth_connection(
        self,
        connection_id: int,
        *,
        user_id: int | None,
        ip_address: str | None,
    ) -> SocialOAuthConnectionResponse:
        conn = self.repo.get_oauth_connection(connection_id)
        if conn is None:
            raise NotFoundError(f"OAuth connection #{connection_id} not found.")
        if not conn.encrypted_access_token:
            raise ConflictError("No OAuth token is stored for this account. Reconnect Account.")
        platform_key = conn.platform_key
        include_business_pages = bool(conn.include_business_pages)
        adapter = self.registry.get(platform_key)
        user_token = decrypt_secret(
            conn.encrypted_access_token, self.settings.app_encryption_key
        )
        app_id, app_secret = self._resolve_facebook_app_creds(connection=conn)
        self.db.rollback()
        result = adapter.test_connection(
            user_access_token=user_token,
            app_id=app_id,
            app_secret=app_secret,
            include_business_pages=include_business_pages,
        )
        conn = self.repo.get_oauth_connection(connection_id)
        if conn is None:
            raise NotFoundError(f"OAuth connection #{connection_id} not found.")
        now = utc_now_naive()
        conn.status = result.status[:32]
        if result.user is not None:
            conn.account_name = _safe_text(result.user.account_name, 255) or conn.account_name
            conn.account_email = _safe_text(result.user.account_email, 255)
            conn.profile_image_url = _safe_url(result.user.profile_image_url)
        if result.granted_permissions:
            conn.granted_permissions_json = result.granted_permissions
            conn.missing_permissions_json = result.missing_permissions
        if result.token_expires_at is not None:
            conn.token_expires_at = result.token_expires_at
        conn.last_tested_at = now
        conn.last_error_code = _safe_text(result.error_code, 64)
        conn.last_error_message = _safe_text(result.error_message, 500)
        self.db.flush()
        for auth in self.repo.list_authorizations_for_oauth(conn.id):
            self._recompute_account_status_and_sync_profiles(auth.publishing_account_id)
        self.db.commit()
        self.activity_repo.create(
            user_id=user_id,
            actor_type="admin",
            category="social_integrations",
            action="social_oauth.tested",
            level="info" if result.valid else "warning",
            message=f"Tested OAuth connection '{conn.account_name}': {conn.status}."[:500],
            metadata={"oauth_connection_id": conn.id, "status": conn.status},
            ip_address=ip_address,
        )
        return self._serialize_oauth_connection(
            conn, auths=self.repo.list_authorizations_for_oauth(conn.id)
        )

    def disconnect_oauth_connection(
        self,
        connection_id: int,
        *,
        user_id: int | None,
        ip_address: str | None,
    ) -> SocialOAuthConnectionResponse:
        conn = self.repo.get_oauth_connection(connection_id)
        if conn is None:
            raise NotFoundError(f"OAuth connection #{connection_id} not found.")
        conn.status = "disconnected"
        conn.encrypted_access_token = None
        conn.encrypted_refresh_token = None
        conn.token_expires_at = None
        conn.last_error_code = None
        conn.last_error_message = "Disconnected by administrator."
        auths = self.repo.list_authorizations_for_oauth(conn.id)
        affected_account_ids: set[int] = set()
        for auth in auths:
            auth.status = "disconnected"
            auth.publishing_permitted = False
            auth.encrypted_page_access_token = None
            auth.last_error_message = "OAuth connection was disconnected."
            affected_account_ids.add(auth.publishing_account_id)
        self.db.flush()
        for acc_id in affected_account_ids:
            # Automatically checks whether another valid OAuth authorization exists (failover).
            self._recompute_account_status_and_sync_profiles(acc_id)
        self.db.commit()
        self.activity_repo.create(
            user_id=user_id,
            actor_type="admin",
            category="social_integrations",
            action="social_oauth.disconnected",
            level="info",
            message=(
                f"Disconnected OAuth account '{conn.account_name}'. Website assignments and "
                "publication history were preserved."
            ),
            metadata={
                "oauth_connection_id": conn.id,
                "affected_accounts": len(affected_account_ids),
            },
            ip_address=ip_address,
        )
        return self._serialize_oauth_connection(conn, auths=auths)

    # ---- Centralized Publishing Account Controls ----
    def update_publishing_account(
        self,
        account_id: int,
        payload: SocialPublishingAccountUpdateRequest,
        *,
        user_id: int | None,
        ip_address: str | None,
    ) -> SocialPublishingAccountResponse:
        account = self.repo.get_publishing_account(account_id)
        if account is None:
            raise NotFoundError(f"Publishing account #{account_id} not found.")
        if payload.is_active is not None:
            account.is_active = bool(payload.is_active)
        if payload.clear_medium_id:
            account.medium_id = None
        elif payload.medium_id is not None:
            medium_pair = self.db.execute(
                select(Medium, MediumPlatform)
                .join(MediumPlatform, MediumPlatform.id == Medium.platform_id)
                .where(Medium.id == payload.medium_id)
            ).first()
            if medium_pair is None:
                raise NotFoundError(f"Medium #{payload.medium_id} not found.")
            medium, mp = medium_pair
            if mp.category != "social" or medium.is_archived or not medium.is_active:
                raise ValidationAppError(
                    "Assign an active, non-archived Social Medium to this publishing account."
                )
            if normalize_social_platform_key(mp.key) != normalize_social_platform_key(
                account.platform_key
            ):
                raise ConflictError(
                    f"Medium '{medium.account_name}' ({mp.name}) does not match "
                    f"account platform '{account.platform_key}'."
                )
            account.medium_id = medium.id
        self.db.flush()
        self._recompute_account_status_and_sync_profiles(account.id)
        self.db.commit()
        self.activity_repo.create(
            user_id=user_id,
            actor_type="admin",
            category="social_integrations",
            action="social_account.updated",
            level="info",
            message=f"Updated centralized publishing account '{account.account_name}'.",
            metadata={
                "publishing_account_id": account.id,
                "is_active": account.is_active,
                "medium_id": account.medium_id,
            },
            ip_address=ip_address,
        )
        return self._serialize_publishing_account(
            account,
            platforms_by_key=self._platform_map(),
            oauth_by_id={
                c.id: c for c in self.repo.list_oauth_connections(platform_key=account.platform_key)
            },
            biz_by_id={
                b.id: b for b in self.repo.list_businesses(platform_key=account.platform_key)
            },
            websites_by_id={w.id: w for w in self.db.scalars(select(Website)).all()},
            mediums_by_id={m.id: m for m in self.db.scalars(select(Medium)).all()},
        )

    # ---- Website > Social Profiles > Connect Accounts ----
    def _require_website(self, website_id: int) -> Website:
        site = self.db.get(Website, website_id)
        if site is None:
            raise NotFoundError(f"Website #{website_id} not found.")
        return site

    def list_available_accounts_for_website(
        self,
        website_id: int,
        *,
        platform_key: str | None = None,
        search: str | None = None,
    ) -> list[SocialPublishingAccountResponse]:
        self._require_website(website_id)
        accounts = self.repo.list_publishing_accounts(
            platform_key=platform_key, search=search, active_only=False
        )
        platforms_by_key = self._platform_map()
        oauth_by_id = {c.id: c for c in self.repo.list_oauth_connections()}
        biz_by_id = {b.id: b for b in self.repo.list_businesses()}
        websites_by_id = {w.id: w for w in self.db.scalars(select(Website)).all()}
        mediums_by_id = {m.id: m for m in self.db.scalars(select(Medium)).all()}
        return [
            self._serialize_publishing_account(
                acc,
                platforms_by_key=platforms_by_key,
                oauth_by_id=oauth_by_id,
                biz_by_id=biz_by_id,
                websites_by_id=websites_by_id,
                mediums_by_id=mediums_by_id,
                current_website_id=website_id,
            )
            for acc in accounts
        ]

    def _serialize_website_assignment(
        self,
        assign: WebsiteSocialAccountAssignment,
        *,
        account: SocialPublishingAccount,
        website: Website,
        platforms_by_key: dict[str, Platform],
        oauth_by_id: dict[int, SocialOAuthConnection],
        biz_by_id: dict[int, SocialBusiness],
        websites_by_id: dict[int, Website],
        mediums_by_id: dict[int, Medium],
    ) -> WebsiteSocialAccountAssignmentResponse:
        acc_resp = self._serialize_publishing_account(
            account,
            platforms_by_key=platforms_by_key,
            oauth_by_id=oauth_by_id,
            biz_by_id=biz_by_id,
            websites_by_id=websites_by_id,
            mediums_by_id=mediums_by_id,
            current_website_id=website.id,
        )
        portfolios = [
            str(b.get("name"))
            for b in acc_resp.business_associations
            if isinstance(b, dict) and b.get("name")
        ]
        return WebsiteSocialAccountAssignmentResponse(
            id=assign.id,
            website_id=website.id,
            website_name=website.name,
            publishing_account_id=account.id,
            social_profile_id=assign.social_profile_id,
            platform_key=acc_resp.platform_key,
            platform_display_name=acc_resp.platform_display_name,
            external_account_id=acc_resp.external_account_id,
            account_name=acc_resp.account_name,
            profile_url=acc_resp.profile_url,
            profile_image_url=acc_resp.profile_image_url,
            business_portfolios=portfolios,
            medium_id=acc_resp.medium_id,
            medium_name=acc_resp.medium_name,
            backlink_frequency_label=acc_resp.backlink_frequency_label,
            random_frequency_label=acc_resp.random_frequency_label,
            connection_status=acc_resp.status,
            publishing_permitted=acc_resp.publishing_permitted,
            publishing_readiness_label=acc_resp.publishing_readiness_label,
            authorizations=acc_resp.authorizations,
            assigned_websites=acc_resp.assigned_websites,
            is_active=bool(assign.is_active and account.is_active),
            website_instructions=assign.website_instructions,
            last_synced_at=acc_resp.last_synced_at,
            created_at=ensure_utc(assign.created_at) or utc_now(),
            updated_at=ensure_utc(assign.updated_at) or utc_now(),
        )

    def list_website_assignments(
        self, website_id: int
    ) -> list[WebsiteSocialAccountAssignmentResponse]:
        site = self._require_website(website_id)
        rows = self.repo.list_assignments_for_website(website_id)
        platforms_by_key = self._platform_map()
        oauth_by_id = {c.id: c for c in self.repo.list_oauth_connections()}
        biz_by_id = {b.id: b for b in self.repo.list_businesses()}
        websites_by_id = {w.id: w for w in self.db.scalars(select(Website)).all()}
        mediums_by_id = {m.id: m for m in self.db.scalars(select(Medium)).all()}

        out: list[WebsiteSocialAccountAssignmentResponse] = []
        for row in rows:
            account = self.repo.get_publishing_account(row.publishing_account_id)
            if account is None:
                continue
            out.append(
                self._serialize_website_assignment(
                    row,
                    account=account,
                    website=site,
                    platforms_by_key=platforms_by_key,
                    oauth_by_id=oauth_by_id,
                    biz_by_id=biz_by_id,
                    websites_by_id=websites_by_id,
                    mediums_by_id=mediums_by_id,
                )
            )
        return out

    def _ensure_bridged_social_profile(
        self,
        *,
        website: Website,
        account: SocialPublishingAccount,
        website_instructions: str | None = None,
    ) -> SocialProfile:
        platform = self.db.scalar(
            select(Platform).where(Platform.platform_key == account.platform_key)
        )
        if platform is None:
            raise ValidationAppError(f"Platform '{account.platform_key}' is not configured.")
        medium = (
            self.db.get(Medium, account.medium_id)
            if account.medium_id
            else self._default_social_medium_for_platform(account.platform_key)
        )
        if account.medium_id is None and medium is not None:
            account.medium_id = medium.id

        # Reuse an existing bridged SocialProfile for this (website, publishing_account) if present
        profile = self.db.scalar(
            select(SocialProfile).where(
                SocialProfile.website_id == website.id,
                SocialProfile.publishing_account_id == account.id,
            )
        )
        if profile is None:
            profile = self.db.scalar(
                select(SocialProfile).where(
                    SocialProfile.website_id == website.id,
                    SocialProfile.platform_id == platform.id,
                    SocialProfile.external_account_id == account.external_account_id,
                )
            )
        safe_profile_url = _safe_page_url(
            account.profile_url, account.platform_key, account.external_account_id
        )
        safe_image_url = _safe_url(account.profile_image_url)
        if profile is None:
            profile = SocialProfile(
                website_id=website.id,
                platform_id=platform.id,
                medium_id=medium.id if medium else None,
                publishing_account_id=account.id,
                profile_name=account.account_name[:150],
                profile_url=safe_profile_url,
                external_account_id=account.external_account_id[:255],
                profile_image_url=safe_image_url,
                is_active=bool(account.is_active),
                publishing_method="api",
                credential_status=(
                    "configured" if account.status != "disconnected" else "not_configured"
                ),
                generation_enabled=True,
                publishing_enabled=True,
                display_timezone=self.settings.app_timezone,
                platform_ai_instructions=website_instructions,
                publishing_eligibility_status=(
                    "eligible" if account.publishing_permitted else "restricted"
                ),
            )
            self.db.add(profile)
            self.db.flush()
        else:
            profile.publishing_account_id = account.id
            profile.medium_id = medium.id if medium else profile.medium_id
            profile.profile_name = account.account_name[:150]
            profile.profile_url = safe_profile_url
            profile.external_account_id = account.external_account_id[:255]
            profile.profile_image_url = safe_image_url
            profile.publishing_method = "api"
            profile.is_active = bool(account.is_active)
            profile.generation_enabled = True
            profile.publishing_enabled = True
            if website_instructions is not None:
                profile.platform_ai_instructions = website_instructions
            self.db.flush()

        # Ensure bridged SocialProfileConnection row exists
        spc = self.db.scalar(
            select(SocialProfileConnection).where(
                SocialProfileConnection.social_profile_id == profile.id
            )
        )
        if spc is None:
            spc = SocialProfileConnection(
                social_profile_id=profile.id,
                website_id=website.id,
                platform_id=platform.id,
                auth_type="oauth2_facebook_page"
                if account.platform_key == "facebook"
                else "oauth2",
                connection_status=(
                    "connected" if account.publishing_permitted else "configured"
                ),
                account_type=account.account_type[:64],
                external_account_id=account.external_account_id[:255],
                external_display_name=account.account_name[:255],
                profile_url=safe_profile_url,
                target_resource_id=account.external_account_id[:255],
                target_resource_name=account.account_name[:255],
                granted_scopes_json=list(account.permissions_json or []),
                eligibility_status=(
                    "eligible" if account.publishing_permitted else "restricted"
                ),
                eligibility_notes=_safe_text(
                    ACCOUNT_STATUS_LABELS.get(account.status, account.status), 500
                ),
                api_version="v27.0" if account.platform_key == "facebook" else None,
                last_verified_at=account.last_synced_at,
                metadata_json={"centralized_publishing_account_id": account.id},
            )
            self.db.add(spc)
            self.db.flush()
        return profile

    def _flag_unpublished_posts_for_removed_assignment(
        self, *, website_id: int, social_profile_id: int | None
    ) -> int:
        if not social_profile_id:
            return 0
        posts = list(
            self.db.scalars(
                select(SocialPost).where(
                    SocialPost.website_id == website_id,
                    SocialPost.social_profile_id == social_profile_id,
                    SocialPost.publishing_status.not_in(("published", "manually_published")),
                    SocialPost.status.not_in(("archived", "rejected")),
                )
            ).all()
        )
        flagged = 0
        reason = (
            "The website connection to this social account was removed. "
            "Review or cancel this unpublished post."
        )
        for post in posts:
            post.status = "needs_review"
            post.approved_by = None
            post.approved_at = None
            post.approved_revision_id = None
            post.publishing_status = "pending_approval"
            post.scheduled_for = None
            warnings = list(post.validation_warnings_json or [])
            if reason not in warnings:
                warnings.append(reason)
            post.validation_warnings_json = warnings
            flagged += 1

            # Cancel pending schedules/jobs for this removed assignment
            for sched in self.db.scalars(
                select(PublishingSchedule).where(
                    PublishingSchedule.social_post_id == post.id,
                    PublishingSchedule.status.in_(("scheduled", "queued", "deferred")),
                )
            ).all():
                sched.status = "cancelled"
                sched.cancel_reason = reason
            for job in self.db.scalars(
                select(PublishingJob).where(
                    PublishingJob.social_post_id == post.id,
                    PublishingJob.status.in_(("queued", "deferred")),
                )
            ).all():
                job.status = "cancelled"
                job.error_message = reason
                job.completed_at = utc_now_naive()
        return flagged

    def _detach_assignment(self, assignment: WebsiteSocialAccountAssignment) -> int:
        flagged = self._flag_unpublished_posts_for_removed_assignment(
            website_id=assignment.website_id,
            social_profile_id=assignment.social_profile_id,
        )
        if assignment.social_profile_id:
            prof = self.db.get(SocialProfile, assignment.social_profile_id)
            if prof is not None:
                # Deactivate only this website's bridged profile; never delete history or OAuth.
                prof.is_active = False
                prof.generation_enabled = False
                prof.publishing_enabled = False
        self.repo.delete_assignment(assignment)
        return flagged

    def sync_website_connections(
        self,
        website_id: int,
        payload: WebsiteConnectAccountsRequest,
        *,
        user_id: int | None,
        ip_address: str | None,
    ) -> WebsiteConnectAccountsResponse:
        site = self._require_website(website_id)
        desired_ids = list(dict.fromkeys(int(i) for i in payload.publishing_account_ids if i > 0))

        # Validate every requested account exists in the centralized registry
        desired_accounts: dict[int, SocialPublishingAccount] = {}
        for acc_id in desired_ids:
            acc = self.repo.get_publishing_account(acc_id)
            if acc is None:
                raise NotFoundError(f"Social publishing account #{acc_id} not found.")
            desired_accounts[acc_id] = acc

        existing_rows = self.repo.list_assignments_for_website(website_id)
        existing_by_acc = {row.publishing_account_id: row for row in existing_rows}

        added = 0
        removed = 0
        flagged_posts = 0

        # Add new selections
        for acc_id, account in desired_accounts.items():
            if acc_id in existing_by_acc:
                existing_row = existing_by_acc[acc_id]
                if not existing_row.is_active:
                    existing_row.is_active = True
                if existing_row.social_profile_id is None:
                    prof = self._ensure_bridged_social_profile(website=site, account=account)
                    existing_row.social_profile_id = prof.id
                continue
            prof = self._ensure_bridged_social_profile(website=site, account=account)
            self.repo.create_assignment(
                {
                    "website_id": site.id,
                    "publishing_account_id": account.id,
                    "social_profile_id": prof.id,
                    "medium_id": account.medium_id or prof.medium_id,
                    "is_active": True,
                    "assigned_by": user_id,
                }
            )
            self._recompute_account_status_and_sync_profiles(account.id)
            added += 1

        # Remove unselected assignments (ONLY for this website)
        desired_set = set(desired_ids)
        for acc_id, existing_row in existing_by_acc.items():
            if acc_id not in desired_set:
                flagged_posts += self._detach_assignment(existing_row)
                removed += 1

        self.db.commit()
        self.activity_repo.create(
            user_id=user_id,
            actor_type="admin",
            category="social_integrations",
            action="website.social_accounts_synced",
            level="info",
            message=(
                f"Updated social account connections for '{site.name}': "
                f"+{added} added, -{removed} removed"
                + (
                    f", {flagged_posts} unpublished post(s) flagged for review."
                    if flagged_posts
                    else "."
                )
            ),
            metadata={
                "website_id": site.id,
                "added_count": added,
                "removed_count": removed,
                "flagged_posts_count": flagged_posts,
            },
            ip_address=ip_address,
        )
        return WebsiteConnectAccountsResponse(
            added_count=added,
            removed_count=removed,
            flagged_posts_count=flagged_posts,
            assignments=self.list_website_assignments(website_id),
        )

    def update_website_assignment(
        self,
        website_id: int,
        assignment_id: int,
        payload: WebsiteAssignmentUpdateRequest,
        *,
        user_id: int | None,
        ip_address: str | None,
    ) -> WebsiteSocialAccountAssignmentResponse:
        site = self._require_website(website_id)
        assign = self.repo.get_assignment(assignment_id)
        if assign is None or assign.website_id != website_id:
            raise NotFoundError(f"Website social account assignment #{assignment_id} not found.")
        account = self.repo.get_publishing_account(assign.publishing_account_id)
        if account is None:
            raise NotFoundError("Associated publishing account no longer exists.")

        if payload.website_instructions is not None:
            assign.website_instructions = payload.website_instructions.strip() or None
        if payload.is_active is not None:
            assign.is_active = bool(payload.is_active)

        if assign.social_profile_id:
            prof = self.db.get(SocialProfile, assign.social_profile_id)
            if prof is not None:
                if payload.website_instructions is not None:
                    prof.platform_ai_instructions = assign.website_instructions
                if payload.is_active is not None:
                    prof.is_active = bool(assign.is_active and account.is_active)
        self.db.commit()
        self.activity_repo.create(
            user_id=user_id,
            actor_type="admin",
            category="social_integrations",
            action="website.social_assignment_updated",
            level="info",
            message=(
                f"Updated website-specific settings for '{account.account_name}' on '{site.name}'."
            ),
            metadata={"website_id": site.id, "assignment_id": assign.id},
            ip_address=ip_address,
        )
        return self._serialize_website_assignment(
            assign,
            account=account,
            website=site,
            platforms_by_key=self._platform_map(),
            oauth_by_id={c.id: c for c in self.repo.list_oauth_connections()},
            biz_by_id={b.id: b for b in self.repo.list_businesses()},
            websites_by_id={w.id: w for w in self.db.scalars(select(Website)).all()},
            mediums_by_id={m.id: m for m in self.db.scalars(select(Medium)).all()},
        )

    def remove_website_assignment(
        self,
        website_id: int,
        assignment_id: int,
        *,
        user_id: int | None,
        ip_address: str | None,
    ) -> WebsiteAssignmentRemoveResponse:
        site = self._require_website(website_id)
        assign = self.repo.get_assignment(assignment_id)
        if assign is None or assign.website_id != website_id:
            raise NotFoundError(f"Website social account assignment #{assignment_id} not found.")
        account = self.repo.get_publishing_account(assign.publishing_account_id)
        account_name = (
            account.account_name if account else f"Account #{assign.publishing_account_id}"
        )
        flagged = self._detach_assignment(assign)
        self.db.commit()
        self.activity_repo.create(
            user_id=user_id,
            actor_type="admin",
            category="social_integrations",
            action="website.social_assignment_removed",
            level="info",
            message=(
                f"Removed connection between '{site.name}' and '{account_name}'. "
                "OAuth authorization, other websites, and publication history were preserved."
            ),
            metadata={
                "website_id": site.id,
                "publishing_account_id": assign.publishing_account_id,
                "flagged_posts_count": flagged,
            },
            ip_address=ip_address,
        )
        msg = (
            f"Removed '{account_name}' from '{site.name}'. "
            "OAuth authorization and history preserved."
            + (
                f" {flagged} unpublished post(s) were flagged for review."
                if flagged
                else ""
            )
        )
        return WebsiteAssignmentRemoveResponse(
            removed=True,
            flagged_posts_count=flagged,
            message=msg,
        )

    # ---- Runtime Publishing Credential Failover Resolution ----
    def resolve_publishing_credentials(
        self, publishing_account_id: int, *, website_id: int | None = None
    ) -> tuple[dict[str, str | None], SocialPublishingAccount]:
        account = self.repo.get_publishing_account(publishing_account_id)
        if account is None:
            raise PublisherError(
                f"Centralized publishing account #{publishing_account_id} was not found.",
                error_category="unsupported_account",
                code="SOCIAL_ACCOUNT_NOT_FOUND",
            )
        if not account.is_active:
            raise PublisherError(
                f"Publishing account '{account.account_name}' is disabled in "
                "Settings > Social Media Integrations.",
                error_category="policy_restriction",
                code="SOCIAL_ACCOUNT_DISABLED",
            )
        if website_id is not None:
            assign = self.repo.get_assignment_pair(website_id, account.id)
            if assign is None or not assign.is_active:
                raise PublisherError(
                    f"Website #{website_id} is no longer connected to '{account.account_name}'.",
                    error_category="policy_restriction",
                    code="WEBSITE_ASSIGNMENT_REMOVED",
                )

        now = utc_now_naive()
        auths = self.repo.list_authorizations_for_account(account.id)
        oauth_map = {
            c.id: c
            for c in self.repo.list_oauth_connections(platform_key=account.platform_key)
        }
        for auth in auths:
            if not auth.publishing_permitted or not auth.encrypted_page_access_token:
                continue
            oauth = oauth_map.get(auth.oauth_connection_id)
            if oauth is None or oauth.status in {
                "disconnected",
                "expired",
                "reauthorization_required",
            }:
                continue
            if oauth.token_expires_at is not None and oauth.token_expires_at <= now:
                continue
            page_token = decrypt_secret(
                auth.encrypted_page_access_token, self.settings.app_encryption_key
            )
            user_token = (
                decrypt_secret(oauth.encrypted_access_token, self.settings.app_encryption_key)
                if oauth.encrypted_access_token
                else None
            )
            app_id, app_secret = self._resolve_facebook_app_creds(connection=oauth)
            return (
                {
                    "access_token": page_token,
                    "refresh_token": user_token,
                    "app_id": app_id,
                    "app_secret": app_secret,
                },
                account,
            )

        raise PublisherError(
            f"No valid publishing authorization remains for '{account.account_name}'. "
            "Reconnect an authorized account in Settings > Social Media Integrations.",
            error_category="expired_credentials",
            code="SOCIAL_REAUTH_REQUIRED",
        )
