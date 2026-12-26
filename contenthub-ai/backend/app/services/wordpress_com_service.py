from __future__ import annotations

import json
import logging
import secrets
from datetime import UTC, timedelta
from typing import Any
from urllib.parse import quote, urlencode, urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    SecretDecryptionError,
    ValidationAppError,
)
from app.core.logging import redact_text
from app.core.security import decrypt_secret, encrypt_secret, hash_token
from app.models.base import ensure_utc, utc_now_naive
from app.models.editorial import ArticlePublicationRecord
from app.models.wordpress_oauth_state import WordPressOAuthState
from app.repositories.editorial_repo import EditorialRepositoryProtocol
from app.repositories.settings_repo import SettingsRepositoryProtocol
from app.services.editorial.article_publishing_service import (
    ArticlePublisherHttpClient,
    verify_wordpress_com_site,
)
from app.services.editorial.editorial_service import sanitize_article_html
from app.services.publishers.exceptions import PublisherError, VerificationRequiredError

WP_AUTHORIZATION_URL = "https://public-api.wordpress.com/oauth2/authorize"
WP_TOKEN_URL = "https://public-api.wordpress.com/oauth2/token"
WP_REST_V1_URL = "https://public-api.wordpress.com/rest/v1.1"
WP_REST_V2_URL = "https://public-api.wordpress.com/wp/v2/sites"
WP_SCOPES = ("posts", "sites", "media", "taxonomy")
WP_STATE_TTL = timedelta(minutes=10)
WP_SECRET_DECRYPT_WARNING = (
    "Stored WordPress.com credentials could not be decrypted with the active "
    "APP_ENCRYPTION_KEY. Re-enter the Client Secret and reconnect this medium, "
    "or restore the original APP_ENCRYPTION_KEY in .env."
)

logger = logging.getLogger(__name__)


class WordPressGlobalScopeRequired(ValidationAppError):
    def __init__(self, medium_id: int) -> None:
        super().__init__(
            "WordPress.com requires account-wide access to edit posts on this site.",
            code="WORDPRESS_GLOBAL_SCOPE_REQUIRED",
        )
        self.medium_id = medium_id


class WordPressComService:
    def __init__(
        self,
        *,
        db: Session,
        settings: Settings,
        settings_repo: SettingsRepositoryProtocol,
        editorial_repo: EditorialRepositoryProtocol,
        medium_service: Any,
        http_client: ArticlePublisherHttpClient | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.settings_repo = settings_repo
        self.editorial_repo = editorial_repo
        self.medium_service = medium_service
        self.http = http_client or ArticlePublisherHttpClient(settings=settings)

    @property
    def redirect_uri(self) -> str:
        return f"{self.settings.app_url.rstrip('/')}/api/v1/editorial/wordpress-com/callback"

    def _read_stored_credentials(self, profile: Any | None) -> tuple[dict[str, str], bool]:
        if profile is None or not getattr(profile, "encrypted_credentials", None):
            return {}, False
        try:
            raw = json.loads(
                decrypt_secret(profile.encrypted_credentials, self.settings.app_encryption_key)
            )
        except SecretDecryptionError:
            logger.warning(
                "WordPress.com stored credentials could not be decrypted for profile_id=%s "
                "medium_id=%s with the active APP_ENCRYPTION_KEY.",
                getattr(profile, "id", None),
                getattr(profile, "medium_id", None),
            )
            return {}, True
        except (json.JSONDecodeError, TypeError):
            return {}, False
        if not isinstance(raw, dict):
            return {}, False
        return {str(k): str(v) for k, v in raw.items() if isinstance(v, str) and v.strip()}, False

    def _stored_credentials(self, profile: Any | None) -> dict[str, str]:
        creds, _ = self._read_stored_credentials(profile)
        return creds

    def _client_id(self, profile: Any | None = None) -> str:
        if profile is not None:
            per_medium = (profile.settings_json or {}).get("client_id")
            if isinstance(per_medium, str) and per_medium.strip():
                return per_medium.strip()
        get_setting = getattr(self.settings_repo, "get_by_key", None)
        row = get_setting("wordpress_com.client_id") if callable(get_setting) else None
        value = row.value_json if row is not None else None
        if isinstance(value, str) and value.strip():
            return value.strip()
        raise ValidationAppError(
            "Configure the WordPress.com Client ID in this medium's settings first."
        )

    def _client_secret(self, profile: Any | None = None) -> str:
        unreadable = False
        if profile is not None:
            creds, profile_unreadable = self._read_stored_credentials(profile)
            unreadable = profile_unreadable
            per_medium = creds.get("client_secret")
            if per_medium:
                return per_medium
        get_setting = getattr(self.settings_repo, "get_by_key", None)
        row = get_setting("wordpress_com.client_secret") if callable(get_setting) else None
        if row is not None and row.encrypted_value:
            try:
                return decrypt_secret(row.encrypted_value, self.settings.app_encryption_key)
            except SecretDecryptionError:
                logger.warning(
                    "Legacy global wordpress_com.client_secret could not be decrypted with the "
                    "active APP_ENCRYPTION_KEY."
                )
                unreadable = True
        if unreadable:
            raise ValidationAppError(
                WP_SECRET_DECRYPT_WARNING,
                code="WORDPRESS_SECRET_UNREADABLE",
            )
        raise ValidationAppError(
            "Configure the WordPress.com Client Secret in this medium's settings first."
        )

    def _unique_profile_name(
        self,
        website_id: int,
        base_name: str,
        medium_id: int,
        *,
        exclude_profile_id: int | None = None,
    ) -> str:
        cleaned = base_name.strip()[:150] or f"wordpress_com-{medium_id}"
        exists_fn = getattr(self.editorial_repo, "profile_name_exists", None)
        if not callable(exists_fn):
            return cleaned
        if not exists_fn(
            website_id, "wordpress_com", cleaned, exclude_profile_id=exclude_profile_id
        ):
            return cleaned
        suffix = f" (#{medium_id})"
        candidate = f"{cleaned[: 150 - len(suffix)].rstrip()}{suffix}"
        if not exists_fn(
            website_id, "wordpress_com", candidate, exclude_profile_id=exclude_profile_id
        ):
            return candidate
        for counter in range(2, 100):
            counter_suffix = f" (#{medium_id}-{counter})"
            candidate = f"{cleaned[: 150 - len(counter_suffix)].rstrip()}{counter_suffix}"
            if not exists_fn(
                website_id, "wordpress_com", candidate, exclude_profile_id=exclude_profile_id
            ):
                return candidate
        return candidate

    def _ensure_medium_profile(self, medium: Any, website_id: int | None = None) -> Any:
        existing = self.editorial_repo.get_profile_for_medium(medium.id)
        if existing is not None:
            return existing
        resolved_website_id = website_id
        if resolved_website_id is None:
            repo = getattr(self.medium_service, "repo", None)
            active_sites = repo.active_website_ids() if repo is not None else []
            if not active_sites:
                raise ValidationAppError("Add an active website before configuring WordPress.com.")
            resolved_website_id = active_sites[0]
        profile_name = self._unique_profile_name(
            resolved_website_id, medium.account_name, medium.id
        )
        return self.editorial_repo.create_profile(
            {
                "website_id": resolved_website_id,
                "medium_id": medium.id,
                "platform": "wordpress_com",
                "name": profile_name,
                "destination_url": (medium.profile_url or "").strip().rstrip("/") or None,
                "api_url": None,
                "account_id": None,
                "encrypted_credentials": None,
                "settings_json": {
                    "client_id": "",
                    "has_client_secret": False,
                    "has_access_token": False,
                    "timezone": "Asia/Manila",
                    "default_categories": [],
                    "default_tags": [],
                    "granted_scopes": [],
                },
                "enabled": False,
                "auto_publish_enabled": False,
                "connection_status": "not_connected",
                "last_verified_at": None,
            }
        )

    def update_app_settings(
        self,
        medium_id: int,
        *,
        client_id: str | None = None,
        client_secret: str | None = None,
        timezone: str | None = None,
    ) -> dict[str, Any]:
        medium = self._get_medium(medium_id)
        profile = self._ensure_medium_profile(medium)
        settings_json = dict(profile.settings_json or {})
        creds, unreadable = self._read_stored_credentials(profile)

        if client_id is not None:
            cleaned_id = client_id.strip()
            if len(cleaned_id) > 200:
                raise ValidationAppError("WordPress.com Client ID must be at most 200 characters.")
            settings_json["client_id"] = cleaned_id

        cleaned_secret = client_secret.strip() if client_secret is not None else ""
        if cleaned_secret:
            creds["client_secret"] = cleaned_secret
            settings_json["has_client_secret"] = True
        elif unreadable:
            settings_json["has_client_secret"] = False
        elif "has_client_secret" not in settings_json:
            settings_json["has_client_secret"] = bool(creds.get("client_secret"))

        if timezone is not None:
            settings_json["timezone"] = timezone.strip() or "Asia/Manila"
        elif not settings_json.get("timezone"):
            settings_json["timezone"] = "Asia/Manila"

        settings_json["has_access_token"] = bool(creds.get("access_token"))
        profile_name = self._unique_profile_name(
            profile.website_id,
            medium.account_name,
            medium.id,
            exclude_profile_id=profile.id,
        )
        updates: dict[str, Any] = {
            "name": profile_name,
            "settings_json": settings_json,
        }
        if not unreadable or cleaned_secret:
            updates["encrypted_credentials"] = (
                encrypt_secret(
                    json.dumps(creds, ensure_ascii=True, separators=(",", ":")),
                    self.settings.app_encryption_key,
                )
                if creds
                else None
            )
            if unreadable and cleaned_secret:
                updates["connection_status"] = "disconnected"
                updates["enabled"] = False
                updates["auto_publish_enabled"] = False
                updates["last_verified_at"] = None
        if medium.profile_url and not profile.destination_url:
            updates["destination_url"] = medium.profile_url.strip().rstrip("/")
        self.editorial_repo.update_profile(profile, updates)
        return self.connection_status(medium_id)

    def _get_medium(self, medium_id: int, website_id: int | None = None) -> Any:
        medium = self.medium_service.get_medium(medium_id)
        if (
            medium.category != "editorial"
            or medium.platform_key != "wordpress_com"
            or medium.is_archived
            or not medium.is_active
        ):
            raise ValidationAppError("Choose an active WordPress.com Editorial medium.")
        if website_id is not None:
            self.medium_service.validate_assignment(
                medium_id, website_id, expected_category="editorial"
            )
        return medium

    @staticmethod
    def _site_url(value: str | None) -> str:
        raw = (value or "").strip()
        parsed = urlparse(raw)
        if (
            parsed.scheme.lower() != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValidationAppError("WordPress.com website URL must be a clean HTTPS URL.")
        return raw.rstrip("/")

    @staticmethod
    def _normalize_origin(value: str | None) -> str | None:
        raw = (value or "").strip()
        if not raw:
            return None
        parsed = urlparse(raw)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            return None
        return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"

    def _allowed_return_origins(self) -> set[str]:
        origins: set[str] = set()
        for candidate in (self.settings.app_url, *self.settings.cors_origin_list):
            normalized = self._normalize_origin(candidate)
            if normalized:
                origins.add(normalized)
        return origins

    def resolve_return_origin(self, candidate: str | None) -> str:
        fallback = self._normalize_origin(self.settings.app_url) or self.settings.app_url.rstrip(
            "/"
        )
        normalized = self._normalize_origin(candidate)
        if normalized and normalized in self._allowed_return_origins():
            return normalized
        return fallback

    def _peek_pending_state(self, raw_state: str) -> WordPressOAuthState | None:
        if not raw_state or len(raw_state) > 256:
            return None
        row = self.db.scalar(
            select(WordPressOAuthState).where(
                WordPressOAuthState.state_hash == hash_token(raw_state)
            )
        )
        if row is None or row.status != "pending" or row.expires_at <= utc_now_naive():
            return None
        return row

    def peek_pending_return_origin(self, raw_state: str) -> str | None:
        row = self._peek_pending_state(raw_state)
        if row is None:
            return None
        return self.resolve_return_origin(getattr(row, "return_origin", None))

    def complete_oauth_status(
        self,
        *,
        state: str,
        code: str | None,
        error: str | None,
        user_id: int,
    ) -> dict[str, Any]:
        pending = self._peek_pending_state(state)
        self.complete_oauth(state=state, code=code, error=error, user_id=user_id)
        if pending is None:
            return {"connected": True}
        return self.connection_status(pending.medium_id)

    def begin_oauth(
        self,
        medium_id: int,
        website_id: int,
        user_id: int,
        *,
        return_origin: str | None = None,
        request_global_scope: bool = False,
    ) -> dict[str, str]:
        medium = self._get_medium(medium_id, website_id)
        site_url = self._site_url(medium.profile_url)
        profile = self.editorial_repo.get_profile_for_medium(medium_id)
        client_id = self._client_id(profile)
        self._client_secret(profile)
        state = secrets.token_urlsafe(32)
        requested_scopes = "global" if request_global_scope else " ".join(WP_SCOPES)
        self.db.add(
            WordPressOAuthState(
                state_hash=hash_token(state),
                user_id=user_id,
                medium_id=medium_id,
                website_id=website_id,
                site_url=site_url,
                return_origin=self.resolve_return_origin(return_origin),
                requested_scopes=requested_scopes,
                status="pending",
                expires_at=utc_now_naive() + WP_STATE_TTL,
                consumed_at=None,
            )
        )
        self.db.commit()
        query = {
            "client_id": client_id,
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "scope": requested_scopes,
            "state": state,
        }
        if not request_global_scope:
            query["blog"] = site_url
        return {"authorization_url": f"{WP_AUTHORIZATION_URL}?{urlencode(query)}"}

    def _consume_state(self, raw_state: str, user_id: int) -> WordPressOAuthState:
        if not raw_state or len(raw_state) > 256:
            raise ValidationAppError(
                "Invalid WordPress.com OAuth state.", code="OAUTH_STATE_INVALID"
            )
        row = self.db.scalar(
            select(WordPressOAuthState)
            .where(WordPressOAuthState.state_hash == hash_token(raw_state))
            .with_for_update()
        )
        if row is None or row.status != "pending":
            raise ValidationAppError(
                "Invalid or already-used OAuth state.", code="OAUTH_STATE_INVALID"
            )
        if row.expires_at <= utc_now_naive():
            row.status = "expired"
            row.consumed_at = utc_now_naive()
            self.db.commit()
            raise ValidationAppError(
                "WordPress.com authorization expired. Reconnect and try again.",
                code="OAUTH_STATE_EXPIRED",
            )
        if row.user_id != user_id:
            self.db.rollback()
            raise ConflictError("OAuth state belongs to a different administrator.")
        row.status = "processing"
        row.consumed_at = utc_now_naive()
        self.db.commit()
        return row

    @staticmethod
    def _json(response: httpx.Response) -> dict[str, Any]:
        try:
            result = response.json()
        except ValueError as exc:
            raise PublisherError(
                "WordPress.com returned an invalid response.",
                error_category="provider_outage",
                code="WORDPRESS_INVALID_RESPONSE",
            ) from exc
        if not isinstance(result, dict):
            raise PublisherError(
                "WordPress.com returned an unexpected response.",
                error_category="provider_outage",
                code="WORDPRESS_INVALID_RESPONSE",
            )
        return result

    def _optional_account_info(self, headers: dict[str, str]) -> dict[str, Any]:
        """Fetch /rest/v1.1/me when allowed; single-blog tokens may lack user scope."""
        try:
            return self._json(self.http.request("GET", f"{WP_REST_V1_URL}/me", headers=headers))
        except PublisherError as exc:
            if exc.http_status in {400, 401, 403} or exc.error_category in {
                "missing_permissions",
                "expired_credentials",
                "rejected_content",
            }:
                logger.info(
                    "WordPress.com /rest/v1.1/me unavailable for site-scoped token "
                    "(status=%s code=%s); continuing with site-level verification.",
                    exc.http_status,
                    exc.code,
                )
                return {}
            raise

    def _site_details(
        self,
        token: str,
        requested_url: str,
        *,
        token_blog_id: Any = None,
        token_blog_url: Any = None,
        account_wide: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        wanted = self._host_key(requested_url)
        site_id = self._site_id(token_blog_id)
        if site_id and not account_wide:
            if token_blog_url:
                self._require_site_host(token_blog_url, wanted)
            response = verify_wordpress_com_site(self.http, f"{WP_REST_V2_URL}/{site_id}", headers)
            site = self._json(response) if response is not None else {}
            resolved_url = token_blog_url or site.get("URL") or site.get("url")
            if not resolved_url:
                site = self._json(
                    self.http.request("GET", f"{WP_REST_V1_URL}/sites/{site_id}/")
                )
                resolved_url = site.get("URL") or site.get("url")
            self._require_site_host(resolved_url, wanted)
            site = {**site, "ID": site_id, "URL": resolved_url}
            return self._optional_account_info(headers), site

        try:
            sites_response = self._json(
                self.http.request("GET", f"{WP_REST_V1_URL}/me/sites", headers=headers)
            )
        except PublisherError as exc:
            if exc.http_status != 403 or account_wide:
                raise
            domain = quote(urlparse(requested_url).hostname or wanted, safe="")
            selected = self._json(
                self.http.request("GET", f"{WP_REST_V1_URL}/sites/{domain}/")
            )
            self._require_site_host(selected.get("URL") or selected.get("url"), wanted)
            return self._verify_selected_site(headers, selected, verify_posts=True)

        sites = sites_response.get("sites")
        if not isinstance(sites, list):
            raise PublisherError(
                "WordPress.com did not return the authorized sites.",
                error_category="provider_outage",
                code="WORDPRESS_SITES_MISSING",
            )
        selected = next(
            (
                site
                for site in sites
                if isinstance(site, dict)
                and self._host_key(str(site.get("URL") or site.get("url") or "")) == wanted
            ),
            None,
        )
        if selected is None:
            raise ValidationAppError(
                "The authorized WordPress.com account does not include the selected website.",
                code="WORDPRESS_SITE_NOT_FOUND",
            )
        return self._verify_selected_site(headers, selected, verify_posts=account_wide)

    def _verify_selected_site(
        self, headers: dict[str, str], site: dict[str, Any], *, verify_posts: bool
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        site_id = self._site_id(site.get("ID") or site.get("id"))
        if not site_id:
            raise PublisherError(
                "WordPress.com did not return a valid site ID.",
                error_category="provider_outage",
                code="WORDPRESS_SITE_ID_MISSING",
            )
        if verify_posts:
            verify_wordpress_com_site(
                self.http, f"{WP_REST_V2_URL}/{site_id}", headers, posts_only=True
            )
        return self._optional_account_info(headers), {**site, "ID": site_id}

    @classmethod
    def _require_site_host(cls, value: Any, expected: str) -> None:
        if not isinstance(value, str) or cls._host_key(value.strip()) != expected:
            raise ValidationAppError(
                "The authorized WordPress.com site does not match the selected medium URL.",
                code="WORDPRESS_SITE_MISMATCH",
            )

    @staticmethod
    def _site_id(value: Any) -> str | None:
        site_id = str(value or "").strip().lstrip("0")
        return site_id if site_id.isascii() and site_id.isdecimal() else None

    @staticmethod
    def _host_key(value: str) -> str:
        host = (urlparse(value).hostname or "").lower().removeprefix("www.")
        return host

    def complete_oauth(
        self,
        *,
        state: str,
        code: str | None,
        error: str | None,
        user_id: int,
    ) -> int:
        oauth = self._consume_state(state, user_id)
        if error:
            self.db.query(WordPressOAuthState).filter(
                WordPressOAuthState.id == oauth.id
            ).update({"status": "denied"})
            self.db.commit()
            raise ValidationAppError(
                "WordPress.com authorization was denied.",
                code="OAUTH_ACCESS_DENIED",
            )
        if not code or len(code) > 4096:
            self.db.query(WordPressOAuthState).filter(
                WordPressOAuthState.id == oauth.id
            ).update({"status": "failed"})
            self.db.commit()
            raise ValidationAppError("WordPress.com did not return an authorization code.")
        stage = "token_exchange"
        requested_scopes = oauth.requested_scopes.split()
        account_wide = "global" in requested_scopes
        try:
            profile = self.editorial_repo.get_profile_for_medium(oauth.medium_id)
            client_id = self._client_id(profile)
            client_secret = self._client_secret(profile)
            token_data = self._json(
                self.http.request(
                    "POST",
                    WP_TOKEN_URL,
                    form_data={
                        "client_id": client_id,
                        "client_secret": client_secret,
                        "code": code,
                        "redirect_uri": self.redirect_uri,
                        "grant_type": "authorization_code",
                    },
                )
            )
            token = token_data.get("access_token")
            if not isinstance(token, str) or not token.strip():
                raise PublisherError(
                    "WordPress.com did not return an access token.",
                    error_category="expired_credentials",
                    code="WORDPRESS_ACCESS_TOKEN_MISSING",
                )
            stage = "site_verification"
            account, site = self._site_details(
                token,
                oauth.site_url,
                token_blog_id=token_data.get("blog_id"),
                token_blog_url=token_data.get("blog_url"),
                account_wide=account_wide,
            )
            scopes_raw = token_data.get("scope")
            if isinstance(scopes_raw, str):
                parsed_scopes = [item for item in scopes_raw.replace(",", " ").split() if item]
                scopes = parsed_scopes or requested_scopes
            elif isinstance(scopes_raw, list):
                parsed_scopes = [str(item) for item in scopes_raw if item]
                scopes = parsed_scopes or requested_scopes
            else:
                scopes = requested_scopes
            existing_settings = dict(profile.settings_json or {}) if profile is not None else {}
            same_site = profile is not None and str(profile.account_id or "") == str(site["ID"])
            stored_creds = self._stored_credentials(profile)
            merged_creds: dict[str, str] = {"access_token": token.strip()}
            if stored_creds.get("client_secret"):
                merged_creds["client_secret"] = stored_creds["client_secret"]
            destination = str(site.get("URL") or site.get("url") or oauth.site_url).rstrip("/")
            credentials = json.dumps(
                merged_creds,
                ensure_ascii=True,
                separators=(",", ":"),
            )
            connected_medium = self._get_medium(oauth.medium_id)
            profile_name = self._unique_profile_name(
                oauth.website_id,
                connected_medium.account_name,
                oauth.medium_id,
                exclude_profile_id=profile.id if profile is not None else None,
            )
            profile_data = {
                "website_id": oauth.website_id,
                "medium_id": oauth.medium_id,
                "platform": "wordpress_com",
                "name": profile_name,
                "destination_url": destination,
                "api_url": None,
                "account_id": str(site["ID"]),
                "encrypted_credentials": encrypt_secret(
                    credentials, self.settings.app_encryption_key
                ),
                "settings_json": {
                    "client_id": str(existing_settings.get("client_id") or ""),
                    "has_client_secret": bool(merged_creds.get("client_secret")),
                    "has_access_token": True,
                    "timezone": str(existing_settings.get("timezone") or "Asia/Manila"),
                    "default_categories": (
                        list(existing_settings.get("default_categories") or [])
                        if same_site
                        else []
                    ),
                    "default_tags": (
                        list(existing_settings.get("default_tags") or []) if same_site else []
                    ),
                    "granted_scopes": scopes,
                    "account_id": str(account.get("ID") or account.get("id") or ""),
                    "username": str(account.get("username") or ""),
                },
                "enabled": True,
                "auto_publish_enabled": False,
                "connection_status": "connected",
                "last_verified_at": utc_now_naive(),
            }
            if profile:
                updated = self.editorial_repo.update_profile(profile, profile_data)
                updated_id = updated.id
            else:
                updated_id = self.editorial_repo.create_profile(profile_data).id
            oauth.status = "completed"
            self.db.commit()
            return updated_id
        except (PublisherError, ValidationAppError) as exc:
            logger.warning(
                "WordPress.com OAuth failed at stage=%s medium_id=%s code=%s "
                "http_status=%s detail=%s",
                stage,
                oauth.medium_id,
                getattr(exc, "code", None),
                getattr(exc, "http_status", None),
                redact_text(str(exc))[:300],
            )
            oauth.status = "failed"
            self.db.commit()
            if (
                stage == "site_verification"
                and not account_wide
                and isinstance(exc, PublisherError)
                and exc.code == "WORDPRESS_POSTS_GLOBAL_SCOPE_REQUIRED"
            ):
                raise WordPressGlobalScopeRequired(oauth.medium_id) from exc
            raise

    def _profile(self, medium_id: int) -> Any:
        self._get_medium(medium_id)
        profile = self.editorial_repo.get_profile_for_medium(medium_id)
        if profile is None or profile.platform != "wordpress_com":
            raise NotFoundError("WordPress.com is not connected to this medium.")
        return profile

    def _credentials(self, profile: Any) -> dict[str, str]:
        if not profile.encrypted_credentials:
            raise ValidationAppError("WordPress.com access token has been disconnected.")
        try:
            value = json.loads(
                decrypt_secret(profile.encrypted_credentials, self.settings.app_encryption_key)
            )
        except SecretDecryptionError as exc:
            raise ValidationAppError(
                WP_SECRET_DECRYPT_WARNING,
                code="WORDPRESS_SECRET_UNREADABLE",
            ) from exc
        except (json.JSONDecodeError, TypeError) as exc:
            raise ValidationAppError("Stored WordPress.com access token is invalid.") from exc
        token = value.get("access_token") if isinstance(value, dict) else None
        if not isinstance(token, str) or not token:
            raise ValidationAppError("Stored WordPress.com access token is invalid.")
        return {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    @staticmethod
    def _site_api(profile: Any, resource: str) -> str:
        site_id = str(profile.account_id or "")
        if not site_id.isdigit():
            raise ValidationAppError("The WordPress.com site ID is invalid.")
        return f"{WP_REST_V2_URL}/{site_id}/{resource.lstrip('/')}"

    def connection_status(self, medium_id: int) -> dict[str, Any]:
        profile = self.editorial_repo.get_profile_for_medium(medium_id)
        if profile is None or profile.platform != "wordpress_com":
            return {
                "connected": False,
                "profile_id": None,
                "client_id": "",
                "has_client_secret": False,
                "credentials_unreadable": False,
                "credential_warning": None,
                "redirect_url": self.redirect_uri,
                "timezone": "Asia/Manila",
                "site_id": None,
                "site_url": None,
                "connection_status": "not_connected",
                "granted_scopes": [],
                "default_categories": [],
                "default_tags": [],
                "last_verified_at": None,
                "last_successful_publication": None,
            }
        latest = self.db.scalar(
            select(ArticlePublicationRecord.published_at)
            .where(
                ArticlePublicationRecord.profile_id == profile.id,
                ArticlePublicationRecord.status == "published",
            )
            .order_by(ArticlePublicationRecord.published_at.desc())
            .limit(1)
        )
        config = profile.settings_json or {}
        creds, credentials_unreadable = self._read_stored_credentials(profile)
        has_token = bool(creds.get("access_token"))
        return {
            "connected": has_token and profile.connection_status == "connected",
            "profile_id": profile.id,
            "client_id": str(config.get("client_id") or ""),
            "has_client_secret": (
                False
                if credentials_unreadable
                else bool(creds.get("client_secret") or config.get("has_client_secret"))
            ),
            "credentials_unreadable": credentials_unreadable,
            "credential_warning": WP_SECRET_DECRYPT_WARNING if credentials_unreadable else None,
            "redirect_url": self.redirect_uri,
            "timezone": str(config.get("timezone") or "Asia/Manila"),
            "site_id": profile.account_id,
            "site_url": profile.destination_url,
            "connection_status": "error" if credentials_unreadable else profile.connection_status,
            "granted_scopes": config.get("granted_scopes", []),
            "default_categories": config.get("default_categories", []),
            "default_tags": config.get("default_tags", []),
            "last_verified_at": ensure_utc(profile.last_verified_at),
            "last_successful_publication": ensure_utc(latest),
        }

    def test_connection(self, medium_id: int) -> dict[str, Any]:
        profile = self._profile(medium_id)
        try:
            headers = self._credentials(profile)
            response = verify_wordpress_com_site(
                self.http, self._site_api(profile, "").rstrip("/"), headers
            )
            if response is not None:
                self._json(response)
            self._optional_account_info(headers)
        except (PublisherError, ValidationAppError):
            self.editorial_repo.update_profile(
                profile,
                {"connection_status": "error", "enabled": False, "last_verified_at": None},
            )
            raise
        self.editorial_repo.update_profile(
            profile,
            {
                "connection_status": "connected",
                "enabled": True,
                "last_verified_at": utc_now_naive(),
            },
        )
        return self.connection_status(medium_id)

    def disconnect(self, medium_id: int) -> dict[str, Any]:
        profile = self._profile(medium_id)
        creds = self._stored_credentials(profile)
        creds.pop("access_token", None)
        remaining_encrypted = (
            encrypt_secret(
                json.dumps(creds, ensure_ascii=True, separators=(",", ":")),
                self.settings.app_encryption_key,
            )
            if creds
            else None
        )
        settings_json = dict(profile.settings_json or {})
        settings_json["has_access_token"] = False
        settings_json["has_client_secret"] = bool(creds.get("client_secret"))
        self.editorial_repo.update_profile(
            profile,
            {
                "encrypted_credentials": remaining_encrypted,
                "settings_json": settings_json,
                "enabled": False,
                "auto_publish_enabled": False,
                "connection_status": "disconnected",
                "last_verified_at": None,
            },
        )
        return self.connection_status(medium_id)

    def update_defaults(
        self, medium_id: int, *, categories: list[int], tags: list[int]
    ) -> dict[str, Any]:
        profile = self._profile(medium_id)
        if len(categories) > 100 or len(tags) > 100 or any(
            type(item) is not int or item <= 0 for item in categories + tags
        ):
            raise ValidationAppError("WordPress.com taxonomy IDs must be positive integers.")
        data = dict(profile.settings_json or {})
        data["default_categories"] = list(dict.fromkeys(categories))
        data["default_tags"] = list(dict.fromkeys(tags))
        self.editorial_repo.update_profile(profile, {"settings_json": data})
        return self.connection_status(medium_id)

    def list_taxonomy(self, medium_id: int, taxonomy: str) -> list[dict[str, Any]]:
        if taxonomy not in {"categories", "tags"}:
            raise ValidationAppError("Only WordPress.com categories and tags are supported.")
        profile = self._profile(medium_id)
        response = self.http.request(
            "GET",
            self._site_api(profile, taxonomy),
            headers=self._credentials(profile),
            params={"per_page": "100", "context": "edit"},
        )
        data = response.json()
        if not isinstance(data, list):
            raise PublisherError(
                "WordPress.com returned an invalid taxonomy response.",
                error_category="provider_outage",
                code="WORDPRESS_INVALID_TAXONOMY",
            )
        return [item for item in data if isinstance(item, dict)]

    def list_posts(self, medium_id: int, *, status: str | None = None) -> list[dict[str, Any]]:
        profile = self._profile(medium_id)
        params = {"per_page": "100", "context": "edit"}
        if status:
            params["status"] = status
        response = self.http.request(
            "GET",
            self._site_api(profile, "posts"),
            headers=self._credentials(profile),
            params=params,
        )
        data = response.json()
        if not isinstance(data, list):
            raise PublisherError(
                "WordPress.com returned an invalid post list.",
                error_category="provider_outage",
                code="WORDPRESS_INVALID_POSTS",
            )
        return [item for item in data if isinstance(item, dict)]

    def upload_media(
        self, medium_id: int, *, filename: str, content_type: str, content: bytes
    ) -> dict[str, Any]:
        profile = self._profile(medium_id)
        if not content or len(content) > self.settings.media_max_file_bytes:
            raise ValidationAppError(
                "Featured image is empty or exceeds the configured file limit."
            )
        response = self.http.request(
            "POST",
            self._site_api(profile, "media"),
            headers=self._credentials(profile),
            files={"file": (filename, content, content_type)},
            publish_mutation=True,
        )
        data = self._json(response)
        if not data.get("id"):
            raise PublisherError(
                "WordPress.com did not return the uploaded media ID.",
                error_category="provider_outage",
                code="WORDPRESS_MEDIA_ID_MISSING",
            )
        return {"id": data["id"], "url": data.get("source_url")}

    def get_post(self, medium_id: int, post_id: int) -> dict[str, Any]:
        profile = self._profile(medium_id)
        return self._json(
            self.http.request(
                "GET",
                self._site_api(profile, f"posts/{post_id}"),
                headers=self._credentials(profile),
                params={"context": "edit"},
            )
        )

    def update_post(
        self,
        medium_id: int,
        post_id: int,
        *,
        title: str | None = None,
        content: str | None = None,
        excerpt: str | None = None,
        slug: str | None = None,
        categories: list[int] | None = None,
        tags: list[int] | None = None,
        featured_media: int | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        profile = self._profile(medium_id)
        for field_name, items in (("categories", categories), ("tags", tags)):
            if items is not None and (
                len(items) > 100 or any(type(item) is not int or item <= 0 for item in items)
            ):
                raise ValidationAppError(
                    f"WordPress.com {field_name} IDs must be positive integers."
                )
        if featured_media is not None and (type(featured_media) is not int or featured_media < 0):
            raise ValidationAppError("WordPress.com featured media ID must be a non-negative int.")
        sanitized_content = sanitize_article_html(content) if content is not None else None
        payload = {
            key: value
            for key, value in {
                "title": title,
                "content": sanitized_content,
                "excerpt": excerpt,
                "slug": slug,
                "categories": list(dict.fromkeys(categories)) if categories is not None else None,
                "tags": list(dict.fromkeys(tags)) if tags is not None else None,
                "featured_media": featured_media,
                "status": status,
            }.items()
            if value is not None
        }
        return self._json(
            self.http.request(
                "POST",
                self._site_api(profile, f"posts/{post_id}"),
                headers=self._credentials(profile),
                json_body=payload,
                publish_mutation=True,
            )
        )

    def cancel_scheduled_post(self, medium_id: int, post_id: int) -> dict[str, Any]:
        profile = self._profile(medium_id)
        record = self.db.scalar(
            select(ArticlePublicationRecord).where(
                ArticlePublicationRecord.profile_id == profile.id,
                ArticlePublicationRecord.external_id == str(post_id),
                ArticlePublicationRecord.status == "scheduled",
            )
        )
        remote = self.get_post(medium_id, post_id)
        if remote.get("status") != "future" and not (
            record is not None and remote.get("status") == "draft"
        ):
            raise ConflictError(
                "Only a WordPress.com post scheduled for future publication can be cancelled."
            )
        result = remote
        if remote.get("status") == "future":
            result = self._json(
                self.http.request(
                    "POST",
                    self._site_api(profile, f"posts/{post_id}"),
                    headers=self._credentials(profile),
                    json_body={"status": "draft"},
                    publish_mutation=True,
                )
            )
            if str(result.get("status") or "").lower() != "draft":
                result = self.get_post(medium_id, post_id)
            if str(result.get("status") or "").lower() != "draft":
                raise VerificationRequiredError(
                    "WordPress.com cancellation could not be confirmed remotely.",
                    code="WORDPRESS_CANCEL_UNCONFIRMED",
                )
        if record is not None:
            article = self.editorial_repo.get_article_by_id(record.article_id)
            if article is not None and article.status == "scheduled":
                self.editorial_repo.save_article(
                    article,
                    {"status": "approved"},
                    user_id=None,
                    change_note="WordPress.com scheduled post cancelled",
                )
                get_topic = getattr(self.editorial_repo, "get_topic", None)
                topic = (
                    get_topic(article.website_id, article.topic_id)
                    if get_topic and getattr(article, "topic_id", None)
                    else None
                )
                if (
                    topic is not None
                    and topic.reservation_id
                    and record.medium_id is not None
                    and self.medium_service is not None
                ):
                    repository = getattr(self.medium_service, "repo", None)
                    reservation = (
                        repository.reservation(record.medium_id, topic.reservation_id)
                        if repository is not None
                        else None
                    )
                    if reservation is not None and reservation.status in {"planned", "reserved"}:
                        self.medium_service.transition_reservation(
                            record.medium_id, topic.reservation_id, "cancelled"
                        )
            record.status = "cancelled"
            record.error_message = None
            self.db.commit()
        return result

    def reschedule_post(
        self, medium_id: int, post_id: int, scheduled_at: Any
    ) -> dict[str, Any]:
        profile = self._profile(medium_id)
        remote = self.get_post(medium_id, post_id)
        if remote.get("status") not in {"future", "draft"}:
            raise ConflictError("Only draft or scheduled WordPress.com posts can be rescheduled.")
        if scheduled_at.tzinfo is None:
            raise ValidationAppError("Publication time must include a timezone.")
        scheduled_utc = scheduled_at.astimezone(UTC).replace(microsecond=0)
        if scheduled_utc <= utc_now_naive().replace(tzinfo=UTC):
            raise ValidationAppError("WordPress.com scheduled publication must be in the future.")
        record = self.db.scalar(
            select(ArticlePublicationRecord).where(
                ArticlePublicationRecord.profile_id == profile.id,
                ArticlePublicationRecord.external_id == str(post_id),
                ArticlePublicationRecord.status == "scheduled",
            )
        )
        article = (
            self.editorial_repo.get_article_by_id(record.article_id)
            if record is not None
            else None
        )
        topic = None
        if article is not None and getattr(article, "topic_id", None):
            get_topic = getattr(self.editorial_repo, "get_topic", None)
            topic = get_topic(article.website_id, article.topic_id) if get_topic else None
        if (
            topic and (getattr(topic, "brief_json", None) or {}).get("match_content_hash")
            and not self.editorial_repo.topic_reference_is_current(
                topic, publication_at=scheduled_utc
            )
        ):
            from app.services.match_eligibility import MATCH_REVIEW_MESSAGE

            raise ConflictError(MATCH_REVIEW_MESSAGE, code="MATCH_REVIEW_REQUIRED")
        if (
            topic is not None
            and topic.reservation_id
            and record is not None
            and record.medium_id is not None
            and self.medium_service is not None
        ):
            self.medium_service.reschedule_reservation(
                record.medium_id,
                topic.reservation_id,
                scheduled_utc.replace(tzinfo=None),
                commit=False,
            )
        try:
            result = self._json(
                self.http.request(
                    "POST",
                    self._site_api(profile, f"posts/{post_id}"),
                    headers=self._credentials(profile),
                    json_body={
                        "status": "future",
                        "date_gmt": scheduled_utc.replace(tzinfo=None).isoformat(
                            timespec="seconds"
                        ),
                    },
                    publish_mutation=True,
                )
            )
        except VerificationRequiredError as exc:
            if record is not None:
                record.scheduled_at = scheduled_utc.replace(tzinfo=None)
                record.status = "reconciliation_required"
                record.error_message = redact_text(str(exc))[:500]
                if topic is not None:
                    self.editorial_repo.update_topic(
                        topic,
                        {"target_publish_at": scheduled_utc.replace(tzinfo=None)},
                        commit=False,
                    )
                self.db.commit()
            raise
        except PublisherError:
            self.db.rollback()
            raise
        if str(result.get("status") or "").lower() != "future":
            if record is not None:
                record.scheduled_at = scheduled_utc.replace(tzinfo=None)
                record.status = "reconciliation_required"
                record.error_message = "WordPress.com reschedule could not be confirmed remotely."
                if topic is not None:
                    self.editorial_repo.update_topic(
                        topic,
                        {"target_publish_at": scheduled_utc.replace(tzinfo=None)},
                        commit=False,
                    )
                self.db.commit()
            raise VerificationRequiredError(
                "WordPress.com reschedule could not be confirmed remotely.",
                code="WORDPRESS_RESCHEDULE_UNCONFIRMED",
            )
        if record is not None:
            record.scheduled_at = scheduled_utc.replace(tzinfo=None)
            record.error_message = None
            record.response_json = {
                "id": str(post_id),
                "status": str(result.get("status") or "future"),
                "link": result.get("link"),
            }
        if topic is not None:
            self.editorial_repo.update_topic(
                topic,
                {"target_publish_at": scheduled_utc.replace(tzinfo=None)},
                commit=False,
            )
        self.db.commit()
        return result
