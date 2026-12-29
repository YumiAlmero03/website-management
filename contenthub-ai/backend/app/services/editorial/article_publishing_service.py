from __future__ import annotations

import base64
import hashlib
import json
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from html import escape as html_escape
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlparse

import httpx
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.config import BACKEND_ROOT, Settings
from app.core.exceptions import (
    AppError,
    ConflictError,
    NotFoundError,
    SecretDecryptionError,
    ValidationAppError,
)
from app.core.logging import redact_text
from app.core.security import decrypt_secret, encrypt_secret
from app.models.base import utc_now_naive
from app.models.editorial import is_website_blog_topic
from app.repositories.blog_generation_repo import SQLAlchemyBlogGenerationRepository
from app.repositories.editorial_repo import EditorialRepositoryProtocol
from app.repositories.media_repo import MediaRepositoryProtocol
from app.repositories.website_repo import WebsiteRepositoryProtocol
from app.schemas.editorial import (
    ArticlePublishingProfileResponse,
    ArticlePublishQueueResponse,
)
from app.services.editorial.editorial_service import sanitize_article_html
from app.services.editorial.telegraph import TELEGRAPH_API, page_content
from app.services.match_eligibility import MATCH_REVIEW_MESSAGE
from app.services.publishers.base import classify_http_failure
from app.services.publishers.exceptions import PublisherError, VerificationRequiredError
from app.services.publishers.media import editorial_media_url, resolve_public_media_base_url
from app.services.scanner.security import _build_pinned_url, validate_outbound_url
from app.services.scanner.url_normalizer import is_same_site

if TYPE_CHECKING:
    from collections.abc import Callable

    from app.models.blog_generation import WebsiteBlogSlot
    from app.services.ai.generation_service import AiGenerationService
    from app.services.mediums import MediumService

BLOGGER_API = "https://www.googleapis.com/blogger/v3"
GOOGLE_TOKEN_API = "https://oauth2.googleapis.com/token"
SUPPORTED_ARTICLE_PUBLISHERS = frozenset(
    {"wordpress", "wordpress_com", "blogger", "telegraph"}
)
WEBSITE_BLOG_PUBLISHERS = frozenset({"wordpress", "wordpress_com", "blogger"})
_WORDPRESS_GLOBAL_SCOPE_REQUIRED = re.compile(r"""required scopes?:?\s*[`'"]?global\b""", re.I)
_CMS_FIELDS = {
    "wordpress": {"author", "categories", "tags"},
    "wordpress_com": {"categories", "tags", "default_categories", "default_tags"},
    "blogger": {"labels"},
    "telegraph": {"short_name", "author_name", "author_url"},
}


class ArticlePublisherHttpClient:
    def __init__(
        self,
        *,
        settings: Settings,
        transport: httpx.BaseTransport | None = None,
        resolver: Any = None,
    ) -> None:
        self.settings = settings
        self.transport = transport
        self.resolver = resolver

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
        form_data: dict[str, str] | None = None,
        files: dict[str, tuple[str, bytes, str]] | None = None,
        publish_mutation: bool = False,
    ) -> httpx.Response:
        parsed = urlparse(url)
        if parsed.scheme != "https":
            raise PublisherError(
                "Article publishing endpoints must use HTTPS.",
                error_category="policy_restriction",
                code="HTTPS_REQUIRED",
            )
        target = validate_outbound_url(
            url,
            trusted_internal_hosts=self.settings.trusted_internal_host_set,
            resolver=self.resolver,
            resolve_dns=self.transport is None,
        )
        request_url = url
        request_headers = dict(headers or {})
        extensions: dict[str, object] = {}
        if self.transport is None:
            request_url, host_header, extensions = _build_pinned_url(url, target)
            request_headers.update(host_header)
        try:
            with httpx.Client(
                timeout=httpx.Timeout(30.0),
                follow_redirects=False,
                transport=self.transport,
                headers={"User-Agent": self.settings.scanner_user_agent},
            ) as client:
                response = client.request(
                    method,
                    request_url,
                    headers=request_headers,
                    params=params,
                    json=json_body,
                    data=form_data,
                    files=files,
                    extensions=extensions or None,
                )
        except httpx.TimeoutException as exc:
            if publish_mutation:
                raise VerificationRequiredError(
                    "CMS publishing timed out after submission; verify the article "
                    "before retrying.",
                    code="CMS_PUBLISH_TIMEOUT",
                ) from exc
            raise PublisherError(
                "CMS API request timed out.",
                error_category="network_error",
                code="CMS_TIMEOUT",
                retryable=True,
            ) from exc
        except httpx.TransportError as exc:
            if publish_mutation:
                raise VerificationRequiredError(
                    "CMS connection failed during publication; verify the article before retrying.",
                    code="CMS_PUBLISH_TRANSPORT_ERROR",
                ) from exc
            raise PublisherError(
                "CMS API connection failed.",
                error_category="network_error",
                code="CMS_TRANSPORT_ERROR",
                retryable=True,
            ) from exc
        if response.status_code >= 400:
            raise classify_http_failure(response, is_publish_mutation=publish_mutation)
        return response


def verify_wordpress_com_site(
    http: ArticlePublisherHttpClient,
    base_url: str,
    headers: dict[str, str],
    *,
    posts_only: bool = False,
) -> httpx.Response | None:
    if not posts_only:
        try:
            return http.request("GET", f"{base_url}/", headers=headers)
        except PublisherError as exc:
            if exc.http_status != 403:
                raise

    # The site index can require broader OAuth scope than editing posts on this site.
    try:
        response = http.request(
            "GET",
            f"{base_url}/posts",
            headers=headers,
            params={"context": "edit", "per_page": "1", "_fields": "id"},
        )
    except PublisherError as exc:
        if exc.http_status == 403 and _WORDPRESS_GLOBAL_SCOPE_REQUIRED.search(str(exc)):
            raise PublisherError(
                str(exc),
                error_category="missing_permissions",
                http_status=403,
                code="WORDPRESS_POSTS_GLOBAL_SCOPE_REQUIRED",
            ) from exc
        raise
    try:
        if response.is_success and isinstance(response.json(), list):
            return None
    except ValueError:
        pass
    raise PublisherError(
        "WordPress.com did not return a valid list of editable posts.",
        error_category="provider_outage",
        code="WORDPRESS_INVALID_POSTS",
    )


class ArticlePublishingService:
    def __init__(
        self,
        *,
        settings: Settings,
        website_repo: WebsiteRepositoryProtocol,
        editorial_repo: EditorialRepositoryProtocol,
        http_client: ArticlePublisherHttpClient | None = None,
        dispatcher: Any = None,
        medium_service: MediumService | None = None,
        website_blog_ai: Callable[[], AiGenerationService] | None = None,
        inspect_published_blog: Callable[[int, int], None] | None = None,
        media_repo: MediaRepositoryProtocol | None = None,
    ) -> None:
        self.settings = settings
        self.website_repo = website_repo
        self.editorial_repo = editorial_repo
        self.http = http_client or ArticlePublisherHttpClient(settings=settings)
        self.dispatcher = dispatcher or self._dispatch_job
        self.medium_service = medium_service
        self.website_blog_ai = website_blog_ai
        self.inspect_published_blog = inspect_published_blog
        self.media_repo = media_repo

    @staticmethod
    def _dispatch_job(job_id: int) -> None:
        subprocess.Popen(
            [
                sys.executable,
                "-m",
                "app.cli",
                "run-article-publication-job",
                "--job-id",
                str(job_id),
            ],
            cwd=str(BACKEND_ROOT),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )

    def _website(self, website_id: int) -> Any:
        site = self.website_repo.get_by_id(website_id)
        if site is None:
            raise NotFoundError(f"Website #{website_id} not found.")
        return site

    @staticmethod
    def _require_https_url(value: str, label: str) -> str:
        parsed = urlparse(value)
        if (
            parsed.scheme.lower() != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValidationAppError(f"{label} must be a clean HTTPS URL.")
        return value.rstrip("/")

    def _profile_response(self, profile: Any) -> ArticlePublishingProfileResponse:
        return ArticlePublishingProfileResponse(
            id=profile.id,
            website_id=profile.website_id,
            medium_id=getattr(profile, "medium_id", None),
            platform=profile.platform,
            name=profile.name,
            destination_url=profile.destination_url,
            api_url=profile.api_url,
            account_id=profile.account_id,
            has_credentials=bool(profile.encrypted_credentials),
            settings_json=self._settings(profile.platform, profile.settings_json, strict=False),
            enabled=profile.enabled,
            auto_publish_enabled=bool(getattr(profile, "auto_publish_enabled", False)),
            connection_status=profile.connection_status,
            last_verified_at=profile.last_verified_at,
            created_at=profile.created_at,
            updated_at=profile.updated_at,
        )

    @staticmethod
    def _validate_profile_platform(platform: str) -> None:
        if platform not in SUPPORTED_ARTICLE_PUBLISHERS:
            raise ValidationAppError(
                f"Automated {platform} publishing is not enabled. "
                "Hashnode remains unavailable until its official API contract is verified."
            )

    def list_profiles(
        self, website_id: int, *, scope: str | None = None
    ) -> list[ArticlePublishingProfileResponse]:
        self._website(website_id)
        profiles = self.editorial_repo.list_profiles(website_id)
        if scope == "website":
            profiles = [p for p in profiles if getattr(p, "medium_id", None) is None]
        elif scope == "medium":
            profiles = [p for p in profiles if getattr(p, "medium_id", None) is not None]
        return [self._profile_response(profile) for profile in profiles]

    @staticmethod
    def _settings(platform: str, data: Any, *, strict: bool = True) -> dict[str, Any]:
        selected: dict[str, Any] = {}
        for key in _CMS_FIELDS.get(platform, set()):
            value = (data or {}).get(key)
            if value is None or value == "":
                continue
            if key == "author":
                valid = type(value) is int and value > 0
            elif key in {"categories", "tags"} or key in {"default_categories", "default_tags"}:
                valid = (
                    isinstance(value, list)
                    and len(value) <= 100
                    and all(type(item) is int and item > 0 for item in value)
                )
            elif key == "labels":
                valid = (
                    isinstance(value, list)
                    and len(value) <= 50
                    and all(isinstance(item, str) and 0 < len(item) <= 100 for item in value)
                )
            else:
                limit = {"short_name": 32, "author_name": 128, "author_url": 512}[key]
                valid = isinstance(value, str) and len(value) <= limit
                if valid and key == "author_url":
                    try:
                        ArticlePublishingService._require_https_url(value, "Author URL")
                    except ValidationAppError:
                        valid = False
            if valid:
                selected[key] = value
            elif strict:
                raise ValidationAppError(f"Invalid CMS setting {key.replace('_', ' ')}.")
        return selected

    def _assigned_medium(self, website_id: int, medium_id: int) -> Any:
        if self.medium_service is None:
            raise ValidationAppError("Medium integrations are unavailable in this environment.")
        self.medium_service.validate_assignment(
            medium_id,
            website_id,
            expected_category="editorial",
        )
        return self.medium_service.get_medium(medium_id)

    @staticmethod
    def _normalize_telegraph_token(raw_token: str) -> str:
        value = raw_token.strip().strip('"').strip("'").strip()
        if not value:
            return ""
        if value.startswith("{") and value.endswith("}"):
            try:
                parsed = json.loads(value)
                if isinstance(parsed, dict):
                    nested = (
                        parsed.get("result")
                        if isinstance(parsed.get("result"), dict)
                        else parsed
                    )
                    extracted = nested.get("access_token") if isinstance(nested, dict) else None
                    if isinstance(extracted, str) and extracted.strip():
                        value = extracted.strip()
            except ValueError:
                pass
        if value.lower().startswith("access_token="):
            value = value.split("=", 1)[1].strip().strip('"').strip("'").strip()
        unescaped = value.replace("\\/", "/")
        lower = unescaped.lower()
        if (
            "edit.telegra.ph/auth" in lower
            or lower.startswith(("http://", "https://"))
            or "telegra.ph/" in lower
        ):
            raise ValidationAppError(
                "That looks like a Telegraph browser login link (auth_url), not an API "
                "access_token. Paste the 60-character hex access_token from Telegraph "
                "(not auth_url), or click Create Telegraph account to generate one automatically."
            )
        return value

    def create_profile(
        self, website_id: int, data: dict[str, Any]
    ) -> ArticlePublishingProfileResponse:
        self._website(website_id)
        platform = str(data["platform"])
        self._validate_profile_platform(platform)
        medium_id = data.get("medium_id")
        if medium_id:
            medium = self._assigned_medium(website_id, medium_id)
            if medium.platform_key != platform:
                raise ValidationAppError("The integration must match the medium's platform.")
            if self.editorial_repo.get_profile_for_medium(medium_id):
                raise ConflictError("This medium already has an editorial integration.")
        destination_url = str(data.get("destination_url") or "").strip()
        if platform == "telegraph":
            destination_url = "https://telegra.ph"
        if not destination_url:
            raise ValidationAppError("A destination website URL is required.")
        destination_url = self._require_https_url(destination_url, "Destination URL")
        api_url = (
            self._require_https_url(str(data["api_url"]), "API URL")
            if data.get("api_url")
            else None
        )
        credentials = dict(data.get("credentials") or {})
        if platform == "telegraph" and "access_token" in credentials:
            normalized_token = self._normalize_telegraph_token(str(credentials["access_token"]))
            if normalized_token:
                credentials["access_token"] = normalized_token
            else:
                credentials.pop("access_token", None)
        profile = self.editorial_repo.create_profile(
            {
                "website_id": website_id,
                "medium_id": medium_id,
                "platform": platform,
                "name": str(data["name"]).strip(),
                "destination_url": destination_url,
                "api_url": api_url,
                "account_id": str(data["account_id"]).strip() if data.get("account_id") else None,
                "encrypted_credentials": (
                    encrypt_secret(
                        json.dumps(credentials, ensure_ascii=True),
                        self.settings.app_encryption_key,
                    )
                    if credentials
                    else None
                ),
                "settings_json": self._settings(platform, data.get("settings")),
                "enabled": False,
                "auto_publish_enabled": False,
                "connection_status": "not_tested",
                "last_verified_at": None,
            }
        )
        return self._profile_response(profile)

    def update_profile(
        self, website_id: int, profile_id: int, data: dict[str, Any]
    ) -> ArticlePublishingProfileResponse:
        profile = self.editorial_repo.get_profile(website_id, profile_id)
        if profile is None:
            raise NotFoundError(f"Article publishing profile #{profile_id} not found.")
        self._validate_profile_platform(profile.platform)
        updates: dict[str, Any] = {}
        for field in ("name", "destination_url", "api_url", "account_id", "settings"):
            if field in data:
                if field == "settings":
                    updates["settings_json"] = self._settings(profile.platform, data[field])
                elif field in {"destination_url", "api_url"} and data[field]:
                    updates[field] = self._require_https_url(
                        str(data[field]),
                        "Destination URL" if field == "destination_url" else "API URL",
                    )
                else:
                    updates[field] = data[field]
        if data.get("credentials"):
            if profile.encrypted_credentials:
                try:
                    credentials = self._credentials(profile)
                except ValidationAppError as exc:
                    if exc.code != "CREDENTIALS_UNREADABLE":
                        raise
                    credentials = {}
            else:
                credentials = {}
            incoming = dict(data["credentials"])
            if profile.platform == "telegraph" and "access_token" in incoming:
                normalized_token = self._normalize_telegraph_token(str(incoming["access_token"]))
                if normalized_token:
                    incoming["access_token"] = normalized_token
                else:
                    incoming.pop("access_token", None)
            if incoming:
                credentials.update(incoming)
                updates["encrypted_credentials"] = encrypt_secret(
                    json.dumps(credentials, ensure_ascii=True),
                    self.settings.app_encryption_key,
                )
        changed_credentials = (
            "destination_url" in updates
            or "api_url" in updates
            or "account_id" in updates
            or "encrypted_credentials" in updates
        )
        if changed_credentials:
            updates["connection_status"] = "not_tested"
            updates["last_verified_at"] = None
            updates["enabled"] = False
            updates["auto_publish_enabled"] = False
        else:
            if "enabled" in data:
                if data["enabled"] and profile.connection_status != "connected":
                    raise ConflictError("Test the publishing connection before enabling it.")
                updates["enabled"] = bool(data["enabled"])
                if not data["enabled"]:
                    updates["auto_publish_enabled"] = False
            if "auto_publish_enabled" in data:
                want_auto = bool(data["auto_publish_enabled"])
                if want_auto:
                    if profile.platform != "telegraph":
                        raise ValidationAppError(
                            "Automatic publishing is supported for Telegraph integrations."
                        )
                    if profile.connection_status != "connected":
                        raise ConflictError(
                            "Test the Telegraph connection before enabling auto-publish."
                        )
                    if updates.get("enabled") is False:
                        raise ConflictError(
                            "Enable the publishing profile before enabling auto-publish."
                        )
                    updates["enabled"] = True
                updates["auto_publish_enabled"] = want_auto
        return self._profile_response(self.editorial_repo.update_profile(profile, updates))

    def _credentials(self, profile: Any) -> dict[str, str]:
        if not profile.encrypted_credentials:
            raise ValidationAppError("Publishing credentials have not been configured.")
        try:
            value = json.loads(
                decrypt_secret(profile.encrypted_credentials, self.settings.app_encryption_key)
            )
        except SecretDecryptionError as exc:
            raise ValidationAppError(
                "Stored publishing credentials could not be decrypted with the active "
                "APP_ENCRYPTION_KEY. Re-enter credentials or restore the original "
                "APP_ENCRYPTION_KEY in .env.",
                code="CREDENTIALS_UNREADABLE",
            ) from exc
        except (json.JSONDecodeError, TypeError) as exc:
            raise ValidationAppError("Stored publishing credentials are invalid.") from exc
        if not isinstance(value, dict):
            raise ValidationAppError("Stored publishing credentials are invalid.")
        return {str(key): str(item) for key, item in value.items() if item is not None}

    @staticmethod
    def _response_json(response: httpx.Response) -> dict[str, Any]:
        try:
            data = response.json()
        except ValueError as exc:
            raise PublisherError(
                "CMS API returned an invalid JSON response.",
                error_category="provider_outage",
                code="CMS_INVALID_RESPONSE",
            ) from exc
        if not isinstance(data, dict):
            raise PublisherError(
                "CMS API returned an unexpected response.",
                error_category="provider_outage",
                code="CMS_INVALID_RESPONSE",
            )
        return data

    @classmethod
    def _publication_response_json(cls, response: httpx.Response) -> dict[str, Any]:
        try:
            return cls._response_json(response)
        except PublisherError as exc:
            raise VerificationRequiredError(
                "CMS returned an ambiguous publication response. Verify before retrying.",
                code=exc.code,
            ) from exc

    @staticmethod
    def _wordpress_api_base(profile: Any) -> str:
        if profile.platform == "wordpress_com":
            site_id = str(profile.account_id or "")
            if not site_id.isdigit():
                raise ValidationAppError("The WordPress.com site ID is invalid.")
            return f"https://public-api.wordpress.com/wp/v2/sites/{site_id}"
        if profile.api_url:
            base = profile.api_url.rstrip("/")
        else:
            base = urljoin(profile.destination_url.rstrip("/") + "/", "wp-json")
        if not base.endswith("/wp/v2"):
            base = f"{base}/wp/v2"
        return base

    @staticmethod
    def _wordpress_headers(credentials: dict[str, str]) -> dict[str, str]:
        username = credentials.get("username", "").strip()
        password = credentials.get("application_password", "").strip()
        if not username or not password:
            raise ValidationAppError("WordPress requires a username and an Application Password.")
        encoded = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
        return {"Authorization": f"Basic {encoded}", "Accept": "application/json"}

    @staticmethod
    def _wordpress_com_headers(credentials: dict[str, str]) -> dict[str, str]:
        token = credentials.get("access_token", "").strip()
        if not token:
            raise ValidationAppError("WordPress.com requires an OAuth access token.")
        return {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    def _blogger_access_token(self, credentials: dict[str, str]) -> str:
        required = ("client_id", "client_secret", "refresh_token")
        if any(not credentials.get(key, "").strip() for key in required):
            raise ValidationAppError(
                "Blogger requires an OAuth client ID, client secret, and "
                "user-authorized refresh token."
            )
        response = self.http.request(
            "POST",
            GOOGLE_TOKEN_API,
            form_data={
                "client_id": credentials["client_id"],
                "client_secret": credentials["client_secret"],
                "refresh_token": credentials["refresh_token"],
                "grant_type": "refresh_token",
            },
        )
        token = self._response_json(response).get("access_token")
        if not isinstance(token, str) or not token.strip():
            raise PublisherError(
                "Google OAuth response did not include an access token.",
                error_category="expired_credentials",
                code="BLOGGER_TOKEN_MISSING",
            )
        return token

    def _telegraph_request(
        self,
        method: str,
        form: dict[str, str],
        *,
        mutation: bool = False,
    ) -> dict[str, Any]:
        payload = self._response_json(
            self.http.request(
                "POST",
                f"{TELEGRAPH_API}/{method}",
                form_data=form,
                publish_mutation=mutation,
            )
        )
        if payload.get("ok") is not True:
            raw_error = str(payload.get("error") or "").strip()
            token_val = str(form.get("access_token") or "").replace("\\/", "/").lower()
            if raw_error == "ACCESS_TOKEN_INVALID":
                if "edit.telegra.ph/auth" in token_val or token_val.startswith(
                    ("http://", "https://")
                ):
                    message = (
                        "The saved Telegraph credential is a browser login link (auth_url), not "
                        "an API access_token (ACCESS_TOKEN_INVALID). Replace it with the "
                        "60-character hex access_token or click Create new Telegraph account."
                    )
                else:
                    message = (
                        "Telegraph rejected the access token (ACCESS_TOKEN_INVALID). Check the "
                        "60-character hex access_token or click Create new Telegraph account."
                    )
            elif raw_error == "SHORT_NAME_REQUIRED":
                message = "Telegraph requires an account short name (1-32 characters)."
            elif raw_error == "AUTHOR_URL_INVALID":
                message = (
                    "Telegraph rejected the Author URL (AUTHOR_URL_INVALID). "
                    "Use a valid https:// URL or leave it blank."
                )
            elif raw_error == "CONTENT_TOO_BIG":
                message = "Telegraph rejected the article because it exceeds the 64 KB limit."
            elif raw_error:
                message = (
                    f"Telegraph rejected the request ({raw_error[:80]}). "
                    "Check the account and required fields."
                )
            else:
                message = "Telegraph rejected the request. Check the account and required fields."
            raise PublisherError(
                message,
                error_category=(
                    "expired_credentials"
                    if raw_error == "ACCESS_TOKEN_INVALID"
                    else "invalid_request"
                ),
                code="TELEGRAPH_REQUEST_REJECTED",
            )
        result = payload.get("result")
        if not isinstance(result, dict):
            if mutation:
                raise VerificationRequiredError("Verify the Telegraph result before retrying.")
            raise ValidationAppError("Telegraph did not return the expected account information.")
        return result

    def create_telegraph_account(
        self, website_id: int, profile_id: int
    ) -> ArticlePublishingProfileResponse:
        profile = self.editorial_repo.get_profile(website_id, profile_id)
        if profile is None or profile.platform != "telegraph":
            raise NotFoundError("Telegraph publishing profile was not found.")
        if getattr(profile, "medium_id", None):
            self._assigned_medium(website_id, profile.medium_id)
        data = self._settings("telegraph", profile.settings_json)
        data.setdefault("short_name", profile.name[:32])
        self.editorial_repo.claim_telegraph_account_creation(profile.id)
        try:
            result = self._telegraph_request("createAccount", data, mutation=True)
        except VerificationRequiredError as exc:
            raise ConflictError("Verify account creation in Telegraph before retrying.") from exc
        except PublisherError as exc:
            self.editorial_repo.update_profile(profile, {"connection_status": "error"})
            raise ValidationAppError(str(exc), code=exc.code) from exc
        except ValidationAppError:
            self.editorial_repo.update_profile(profile, {"connection_status": "error"})
            raise
        access_token = result.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise ConflictError(
                "Telegraph omitted the access token. Verify account creation before retrying."
            )
        updated = self.editorial_repo.update_profile(
            profile,
            {
                "connection_status": "not_tested",
                "encrypted_credentials": encrypt_secret(
                    json.dumps({"access_token": access_token}),
                    self.settings.app_encryption_key,
                ),
            },
        )
        return self._profile_response(updated)

    def _telegraph_medium(self, medium_id: int) -> Any:
        if self.medium_service is None:
            raise ValidationAppError("Medium integrations are unavailable in this environment.")
        medium = self.medium_service.get_medium(medium_id)
        if (
            medium.is_archived
            or medium.category != "editorial"
            or medium.platform_key != "telegraph"
        ):
            raise ValidationAppError("Choose an active Telegraph Editorial medium.")
        return medium

    def _resolve_active_website_id(self, preferred_website_id: int | None = None) -> int:
        active_sites = self.medium_service.repo.active_website_ids() if self.medium_service else []
        if not active_sites:
            raise ValidationAppError("Add an active website before configuring Telegraph.")
        if preferred_website_id is not None and preferred_website_id in active_sites:
            return preferred_website_id
        return active_sites[0]

    def _unique_medium_profile_name(
        self,
        website_id: int,
        platform: str,
        base_name: str,
        medium_id: int,
        *,
        exclude_profile_id: int | None = None,
    ) -> str:
        cleaned = base_name.strip()[:150] or f"{platform}-{medium_id}"
        exists_fn = getattr(self.editorial_repo, "profile_name_exists", None)
        if not callable(exists_fn):
            return cleaned
        if not exists_fn(website_id, platform, cleaned, exclude_profile_id=exclude_profile_id):
            return cleaned
        suffix = f" (#{medium_id})"
        candidate = f"{cleaned[: 150 - len(suffix)].rstrip()}{suffix}"
        if not exists_fn(website_id, platform, candidate, exclude_profile_id=exclude_profile_id):
            return candidate
        for counter in range(2, 100):
            counter_suffix = f" (#{medium_id}-{counter})"
            candidate = f"{cleaned[: 150 - len(counter_suffix)].rstrip()}{counter_suffix}"
            if not exists_fn(
                website_id, platform, candidate, exclude_profile_id=exclude_profile_id
            ):
                return candidate
        return candidate

    def _ensure_telegraph_medium_profile(self, medium_id: int) -> Any:
        medium = self._telegraph_medium(medium_id)
        existing = self.editorial_repo.get_profile_for_medium(medium_id)
        if existing is not None:
            return existing
        website_id = self._resolve_active_website_id()
        profile_name = self._unique_medium_profile_name(
            website_id,
            "telegraph",
            medium.account_name,
            medium.id,
        )
        try:
            created = self.create_profile(
                website_id,
                {
                    "platform": "telegraph",
                    "medium_id": medium.id,
                    "name": profile_name,
                    "destination_url": "https://telegra.ph",
                    "settings": {"short_name": medium.account_name[:32]},
                },
            )
        except ConflictError:
            raced = self.editorial_repo.get_profile_for_medium(medium_id)
            if raced is not None:
                return raced
            raise
        profile = self.editorial_repo.get_profile_by_id(created.id)
        assert profile is not None
        return profile

    def configure_telegraph_medium(
        self, medium_id: int, config: dict[str, Any]
    ) -> ArticlePublishingProfileResponse:
        medium = self._telegraph_medium(medium_id)
        profile = self._ensure_telegraph_medium_profile(medium_id)
        target_site_id = self._resolve_active_website_id(profile.website_id)
        merged_settings = dict(profile.settings_json or {})
        for field in ("short_name", "author_name", "author_url"):
            if field in config:
                raw = config[field]
                merged_settings[field] = str(raw).strip() if raw is not None else ""
        if not str(merged_settings.get("short_name") or "").strip():
            merged_settings["short_name"] = medium.account_name[:32]

        token = str(config.get("access_token") or "").strip()
        profile_name = self._unique_medium_profile_name(
            profile.website_id,
            "telegraph",
            medium.account_name,
            medium.id,
            exclude_profile_id=profile.id,
        )
        update_payload: dict[str, Any] = {
            "name": profile_name,
            "settings": merged_settings,
        }
        if token:
            update_payload["credentials"] = {"access_token": token}
        saved = self.update_profile(target_site_id, profile.id, update_payload)

        want_auto = config.get("auto_publish_enabled")
        want_enabled = config.get("enabled")
        if (
            (token or saved.has_credentials)
            and (want_enabled or want_auto)
            and saved.connection_status != "connected"
        ):
            saved = self.test_profile(target_site_id, profile.id)

        toggle_payload: dict[str, Any] = {}
        if want_auto is not None:
            toggle_payload["auto_publish_enabled"] = bool(want_auto)
            if want_auto and want_enabled is None:
                toggle_payload["enabled"] = True
        if want_enabled is not None:
            toggle_payload["enabled"] = bool(want_enabled)
        if toggle_payload:
            saved = self.update_profile(target_site_id, profile.id, toggle_payload)
        return saved

    def create_telegraph_medium_account(self, medium_id: int) -> ArticlePublishingProfileResponse:
        profile = self._ensure_telegraph_medium_profile(medium_id)
        target_site_id = self._resolve_active_website_id(profile.website_id)
        if not profile.encrypted_credentials or profile.connection_status == "error":
            self.create_telegraph_account(target_site_id, profile.id)
        verified = self.test_profile(target_site_id, profile.id)
        if not verified.enabled:
            return self.update_profile(target_site_id, profile.id, {"enabled": True})
        return verified

    def test_telegraph_medium(self, medium_id: int) -> ArticlePublishingProfileResponse:
        self._telegraph_medium(medium_id)
        profile = self.editorial_repo.get_profile_for_medium(medium_id)
        if profile is None:
            raise ValidationAppError(
                "Create or save a Telegraph account token before testing the connection."
            )
        target_site_id = self._resolve_active_website_id(profile.website_id)
        return self.test_profile(target_site_id, profile.id)

    def list_blogger_blogs(self, website_id: int, profile_id: int) -> list[dict[str, str]]:
        profile = self.editorial_repo.get_profile(website_id, profile_id)
        if profile is None or profile.platform != "blogger":
            raise NotFoundError("Blogger publishing profile was not found.")
        try:
            return self._blogger_blogs(self._credentials(profile))
        except PublisherError as exc:
            raise ValidationAppError(str(exc), code=exc.code) from exc

    def _blogger_blogs(self, credentials: dict[str, str]) -> list[dict[str, str]]:
        token = self._blogger_access_token(credentials)
        response = self.http.request(
            "GET",
            f"{BLOGGER_API}/users/self/blogs",
            headers={"Authorization": f"Bearer {token}"},
        )
        return [
            {
                "id": str(item["id"]),
                "name": str(item.get("name", "")),
                "url": str(item.get("url", "")),
            }
            for item in self._response_json(response).get("items", [])
            if isinstance(item, dict) and str(item.get("id", "")).isdigit()
        ]

    def test_profile(self, website_id: int, profile_id: int) -> ArticlePublishingProfileResponse:
        profile = self.editorial_repo.get_profile(website_id, profile_id)
        if profile is None:
            raise NotFoundError(f"Article publishing profile #{profile_id} not found.")
        self._validate_profile_platform(profile.platform)
        try:
            credentials = self._credentials(profile)
            if profile.platform == "wordpress":
                response = self.http.request(
                    "GET",
                    f"{self._wordpress_api_base(profile)}/users/me",
                    headers=self._wordpress_headers(credentials),
                    params={"context": "edit"},
                )
                self._response_json(response)
            elif profile.platform == "wordpress_com":
                headers = self._wordpress_com_headers(credentials)
                response = verify_wordpress_com_site(
                    self.http, self._wordpress_api_base(profile), headers
                )
                if response is not None:
                    self._response_json(response)
                try:
                    self._response_json(
                        self.http.request(
                            "GET",
                            "https://public-api.wordpress.com/rest/v1.1/me",
                            headers=headers,
                        )
                    )
                except PublisherError as exc:
                    if exc.http_status not in {400, 401, 403}:
                        raise
            elif profile.platform == "telegraph":
                access_token = credentials.get("access_token", "").strip()
                if not access_token:
                    raise ValidationAppError(
                        "Provide an existing Telegraph token or create an account explicitly."
                    )
                self._telegraph_request("getAccountInfo", {"access_token": access_token})
            else:
                blog_id = (profile.account_id or "").strip()
                if not blog_id.isdigit():
                    raise ValidationAppError("Set the Blogger blog ID before testing the profile.")
                has_blog_access = any(
                    blog["id"] == blog_id for blog in self._blogger_blogs(credentials)
                )
                if not has_blog_access:
                    raise ValidationAppError(
                        "The authorized Google account does not have access to the "
                        "configured Blogger blog."
                    )
            updated = self.editorial_repo.update_profile(
                profile,
                {
                    "connection_status": "connected",
                    "last_verified_at": utc_now_naive(),
                },
            )
            return self._profile_response(updated)
        except (PublisherError, ValidationAppError) as exc:
            self.editorial_repo.update_profile(
                profile,
                {
                    "connection_status": "error",
                    "last_verified_at": None,
                    "enabled": False,
                },
            )
            if isinstance(exc, PublisherError):
                raise ValidationAppError(str(exc), code=exc.code) from exc
            raise

    def is_website_blog_profile_ready(self, website_id: int, profile_id: int) -> bool:
        site = self.website_repo.get_by_id(website_id)
        profile = self.editorial_repo.get_profile(website_id, profile_id)
        return bool(
            site and profile and site.status == "active"
            and profile.website_id == website_id and not profile.medium_id
            and profile.platform in WEBSITE_BLOG_PUBLISHERS and profile.enabled
            and profile.connection_status == "connected" and profile.last_verified_at
            and profile.destination_url and is_same_site(profile.destination_url, site.domain)
            and (
                profile.platform != "wordpress" or is_same_site(
                    profile.api_url or profile.destination_url, site.domain
                )
            )
        )

    def enqueue_publication(
        self,
        website_id: int,
        article_id: int,
        profile_id: int,
        *,
        requested_status: str,
        dispatch: bool = True,
        available_at: datetime | None = None,
        featured_image_id: int | None = None,
        website_blog_slot: WebsiteBlogSlot | None = None,
        approval_revision_id: int | None = None,
    ) -> ArticlePublishQueueResponse:
        article = self.editorial_repo.get_article(website_id, article_id)
        if article is None:
            raise NotFoundError(f"Editorial article #{article_id} not found.")
        managed = is_website_blog_topic(getattr(article, "topic", None))
        if approval_revision_id is not None and (
            managed or dispatch or requested_status != "publish" or available_at is None
        ):
            raise ConflictError("Approved revisions require a local publishing schedule.")
        if managed and website_blog_slot is None:
            raise ConflictError("Schedule this website blog through its approval workflow.")
        if website_blog_slot is not None and (
            not managed or not website_blog_slot.approved_revision_id
            or website_blog_slot.article_id != article_id
            or website_blog_slot.website_id != website_id
            or requested_status != "publish" or dispatch
        ):
            raise ConflictError("The website blog schedule requires an approved revision.")
        if article.status != "approved":
            raise ConflictError("Approve this article before publishing it.")
        if not article.body_html.strip():
            raise ValidationAppError("Article body is empty.")
        profile = self.editorial_repo.get_profile(website_id, profile_id)
        if profile is None:
            raise NotFoundError(f"Article publishing profile #{profile_id} not found.")
        self._validate_profile_platform(profile.platform)
        if not profile.enabled or profile.connection_status != "connected":
            raise ConflictError("Test and enable this publishing profile before publishing.")
        if requested_status not in {"draft", "publish", "schedule"}:
            raise ValidationAppError(
                "Requested publication status must be draft, publish, or schedule."
            )
        if requested_status == "schedule" and profile.platform != "wordpress_com":
            raise ValidationAppError("Native scheduling is currently supported for WordPress.com.")
        if requested_status == "schedule" and available_at is None:
            raise ValidationAppError("Scheduled publication time is required.")
        if profile.platform == "telegraph" and requested_status == "draft":
            raise ValidationAppError("Telegraph drafts stay in the ContentHub article editor.")
        now = utc_now_naive()
        target_available = (
            (
                available_at.astimezone(UTC).replace(tzinfo=None)
                if available_at.tzinfo
                else available_at
            ).replace(microsecond=0)
            if available_at is not None
            else now
        )
        if not managed and requested_status == "publish" and (
            available_at is None or approval_revision_id is not None
        ):
            reserved_at = self._reserved_medium_publish_at(article, profile)
            if reserved_at is not None:
                target_available = max(target_available, reserved_at)
        scheduling_later = target_available > now
        native_schedule = requested_status == "schedule"
        if native_schedule and not scheduling_later:
            raise ValidationAppError("Scheduled publication time must be in the future.")
        if website_blog_slot is not None and (
            available_at is None or target_available != website_blog_slot.scheduled_at
            or not self.is_website_blog_profile_ready(website_id, profile_id)
        ):
            raise ValidationAppError("Use the reserved website time and a verified integration.")
        try:
            self._validate_medium_publication(
                article, profile, requested_status, publish_at=target_available,
                require_due=not scheduling_later,
            )
        except ConflictError as exc:
            if exc.code == "MATCH_REVIEW_REQUIRED" and not managed:
                self._flag_match_review(article, commit=True)
            raise
        # Keep match-backed work local until it is due so the latest schedule can
        # still stop a cancellation, date change or stale confirmation.
        from app.services.editorial.website_blog_publication import has_match_reference

        topic = getattr(article, "topic", None)
        match_schedule = scheduling_later and (
            bool((getattr(topic, "brief_json", None) or {}).get("match_content_hash"))
            or has_match_reference(article)
        )
        if native_schedule and match_schedule:
            native_schedule = False
            requested_status = "publish"
        scheduled = (
            native_schedule or managed or match_schedule or scheduling_later
            or approval_revision_id is not None
        )
        records = self.editorial_repo.list_publication_records(article_id)
        if any(
            record.profile_id == profile_id and record.status == "reconciliation_required"
            for record in records
        ):
            raise ConflictError(
                "Reconcile the ambiguous publication record before queueing another request."
            )
        if (
            profile.platform == "wordpress_com"
            and requested_status in {"publish", "schedule"}
            and any(
                record.profile_id == profile_id and record.status == "scheduled"
                for record in records
            )
        ):
            raise ConflictError(
                "This article is already scheduled on WordPress.com. Reschedule or cancel the "
                "existing scheduled post instead."
            )
        if profile.platform != "telegraph" and any(
            record.profile_id == profile_id and record.status == "published" for record in records
        ):
            raise ConflictError(
                "This article already has a successful publication record for this profile."
            )
        if self.editorial_repo.has_active_publication_job(article_id, profile_id):
            raise ConflictError("A publication job for this article and profile is already active.")
        revision = self._revision(article, website_blog=managed)
        identity = hashlib.sha256(
            json.dumps(
                {
                    "article_id": article.id,
                    "profile_id": profile.id,
                    "revision": revision,
                    "requested_status": requested_status,
                    "scheduled_at": target_available.isoformat()
                    if scheduled else None,
                    "approval_revision_id": website_blog_slot.approved_revision_id
                    if website_blog_slot else approval_revision_id,
                    "featured_image_id": featured_image_id,
                },
                sort_keys=True,
            ).encode()
        ).hexdigest()
        idempotency_key = f"article:{article.id}:profile:{profile.id}:{identity[:48]}"
        existing = self.editorial_repo.get_publication_job_by_idempotency_key(idempotency_key)
        if existing is not None:
            return ArticlePublishQueueResponse(
                job=existing,
                notice="An identical publication request already exists.",
            )
        try:
            job = self.editorial_repo.create_publication_job(
                {
                    "article_id": article.id,
                    "profile_id": profile.id,
                    "idempotency_key": idempotency_key,
                    "status": "queued",
                    "requested_status": requested_status,
                    "attempts": 0,
                    "available_at": now if native_schedule else target_available,
                    "started_at": None,
                    "completed_at": None,
                    "error_message": None,
                    "result_json": {
                        "stage": "scheduled" if scheduling_later else "queued",
                        "article_id": article.id,
                        "revision": revision,
                        "scheduled_at": target_available.isoformat()
                        if scheduled else None,
                        **({
                            "website_blog": True,
                            "approved_revision_id": website_blog_slot.approved_revision_id,
                        } if website_blog_slot is not None else {}),
                        **({
                            "approved_revision_id": approval_revision_id,
                            "website_cms": profile.medium_id is None,
                        } if approval_revision_id is not None else {}),
                        "featured_image_id": featured_image_id,
                    },
                },
                commit=False,
            )
            if website_blog_slot is not None:
                website_blog_slot.publication_job_id = job.id
            if managed or approval_revision_id is not None:
                article.status = "scheduled"
            self.editorial_repo.create_publication_record(
                {
                    "article_id": article.id,
                    "medium_id": getattr(profile, "medium_id", None),
                    "profile_id": profile.id,
                    "job_id": job.id,
                    "idempotency_key": idempotency_key,
                    "platform": profile.platform,
                    "external_id": None,
                    "published_url": None,
                    "status": "queued",
                    "api_verified": False,
                    "administrator_reported": False,
                    "published_at": None,
                    "wordpress_site_id": (
                        str(profile.account_id) if profile.platform == "wordpress_com" else None
                    ),
                    "publication_type": (
                        "scheduled"
                        if scheduled
                        else "immediate"
                        if requested_status == "publish"
                        else "draft"
                    ),
                    "scheduled_at": target_available if scheduled else None,
                    "retry_count": 0,
                    "error_message": None,
                    "response_json": {},
                }
            )
        except IntegrityError as exc:
            self.editorial_repo.rollback_publication()
            existing = self.editorial_repo.get_publication_job_by_idempotency_key(
                idempotency_key
            )
            if existing is None:
                raise ConflictError(
                    "A duplicate publication request was rejected by the database."
                ) from exc
            return ArticlePublishQueueResponse(
                job=existing,
                notice="An identical publication request already exists.",
            )
        if dispatch and (not scheduling_later or native_schedule):
            try:
                self.dispatcher(job.id)
            except Exception as exc:
                self.editorial_repo.update_publication_job(
                    job,
                    {
                        "status": "failed",
                        "completed_at": utc_now_naive(),
                        "error_message": f"Failed to dispatch publication worker: {exc}"[:500],
                    },
                )
                record = self.editorial_repo.get_publication_record_by_idempotency_key(
                    idempotency_key
                )
                if record is not None:
                    self.editorial_repo.update_publication_record(
                        record,
                        {"status": "failed", "error_message": "Failed to start publisher worker."},
                    )
                raise
        return ArticlePublishQueueResponse(
            job=job,
            notice=(
                "WordPress.com will schedule this approved article at the selected time."
                if native_schedule
                else "Queued for automatic publication at its planned post date."
                if scheduling_later and not managed
                else "Publication scheduled for the approved revision."
                if scheduling_later
                else "Publication queued; the background worker will use the selected CMS API."
            ),
        )

    def _reserved_medium_publish_at(self, article: Any, profile: Any) -> datetime | None:
        get_topic = getattr(self.editorial_repo, "get_topic", None)
        topic = (
            get_topic(article.website_id, article.topic_id)
            if get_topic and getattr(article, "topic_id", None)
            else getattr(article, "topic", None)
        )
        medium_id = getattr(topic, "medium_id", None) if topic is not None else None
        if not medium_id:
            return None
        if profile.platform == "telegraph" and any(
            row.profile_id == profile.id and row.status == "published"
            for row in self.editorial_repo.list_publication_records(article.id)
        ):
            return None
        candidates: list[datetime] = []
        reservation_id = getattr(topic, "reservation_id", None)
        medium_repo = getattr(self.medium_service, "repo", None) if self.medium_service else None
        if reservation_id and medium_repo is not None and hasattr(medium_repo, "reservation"):
            reservation = medium_repo.reservation(medium_id, reservation_id)
            if (
                reservation is not None
                and getattr(reservation, "status", None) in {"planned", "reserved"}
                and getattr(reservation, "scheduled_at", None) is not None
            ):
                candidates.append(reservation.scheduled_at)
        target_publish_at = getattr(topic, "target_publish_at", None)
        if target_publish_at is not None:
            candidates.append(target_publish_at)
        normalized = [
            (
                ts.astimezone(UTC).replace(tzinfo=None)
                if getattr(ts, "tzinfo", None)
                else ts
            ).replace(microsecond=0)
            for ts in candidates
        ]
        return max(normalized) if normalized else None

    @staticmethod
    def _revision(article: Any, *, website_blog: bool = False) -> str:
        fields = [article.title, article.slug, article.body_html, article.meta_description]
        featured_media_id = getattr(article, "featured_media_id", None)
        if website_blog:
            fields.extend([
                article.seo_title, article.body_markdown, article.focus_keyphrase,
                article.secondary_keywords_json, featured_media_id,
            ])
        elif featured_media_id is not None:
            fields.append(featured_media_id)
        return hashlib.sha256(json.dumps(fields, ensure_ascii=True).encode()).hexdigest()

    def _flag_match_review(self, article: Any, *, commit: bool) -> None:
        slot = getattr(article, "website_blog_slot", None)
        if slot:
            slot.approved_revision_id = None
            slot.publication_job_id = None
            slot.error_message = MATCH_REVIEW_MESSAGE
            slot.reservation_status = "needs_review"
        self.editorial_repo.save_article(
            article, {"status": "needs_review"}, user_id=None, commit=commit,
            change_note=MATCH_REVIEW_MESSAGE,
        )

    def _validate_medium_publication(
        self,
        article: Any,
        profile: Any,
        status_value: str,
        *,
        publish_at: datetime | None = None,
        require_due: bool = True,
    ) -> Any:
        medium_id = getattr(profile, "medium_id", None)
        if not medium_id and profile.website_id != article.website_id:
            raise ValidationAppError("Publishing profile belongs to a different website.")
        if medium_id:
            self._assigned_medium(article.website_id, medium_id)
        get_topic = getattr(self.editorial_repo, "get_topic", None)
        topic = (
            get_topic(article.website_id, article.topic_id)
            if get_topic and hasattr(article, "topic_id")
            else None
        )
        if not topic or not getattr(topic, "medium_id", None):
            if medium_id is not None:
                raise ConflictError(
                    "Website blog articles cannot be published to an editorial medium profile. "
                    "Use a website CMS profile instead."
                )
            if topic and not is_website_blog_topic(topic):
                from app.services.editorial.website_blog_publication import reference_issues

                if MATCH_REVIEW_MESSAGE in reference_issues(
                    article, getattr(article, "blog_generation_json", None) or {},
                    as_of=publish_at or utc_now_naive(), repository=self.editorial_repo,
                ):
                    raise ConflictError(MATCH_REVIEW_MESSAGE, code="MATCH_REVIEW_REQUIRED")
            return None
        if medium_id is None:
            raise ConflictError(
                "Medium blog articles cannot be published to a website CMS profile. "
                "Use the approved topic's assigned editorial medium."
            )
        if topic.medium_id != medium_id or topic.status in {"archived", "rejected"}:
            raise ConflictError("Use the approved topic's assigned editorial medium.")
        match_backed = bool((getattr(topic, "brief_json", None) or {}).get("match_content_hash"))
        if not self.editorial_repo.topic_reference_is_current(
            topic, **({"publication_at": publish_at or utc_now_naive()} if match_backed else {})
        ):
            if match_backed:
                raise ConflictError(MATCH_REVIEW_MESSAGE, code="MATCH_REVIEW_REQUIRED")
            raise ConflictError(
                "Review the source or approved backlink before sending this article."
            )
        if status_value not in {"publish", "schedule"}:
            return None
        if not topic.reservation_id or self.medium_service is None:
            raise ConflictError("Reserve the publication slot on the topic first.")
        if profile.platform == "telegraph" and any(
            row.profile_id == profile.id and row.status == "published"
            for row in self.editorial_repo.list_publication_records(article.id)
        ):
            return None
        return self.medium_service.validate_reservation_for_publication(
            medium_id,
            topic.reservation_id,
            article.website_id,
            publish_at=publish_at,
            require_due=require_due,
        )

    def _resolve_wordpress_featured_media(
        self,
        profile: Any,
        headers: dict[str, str],
        article: Any,
        job: Any,
    ) -> int | None:
        featured_image_id = (job.result_json or {}).get("featured_image_id")
        if featured_image_id is not None:
            if isinstance(featured_image_id, bool) or not str(featured_image_id).isdigit():
                raise ValidationAppError("WordPress featured image ID is invalid.")
            return int(featured_image_id)
        asset_id = getattr(article, "featured_media_id", None)
        if asset_id is None or self.media_repo is None:
            return None
        asset = self.media_repo.get_by_id(int(asset_id))
        if asset is None or not asset.file_path:
            raise ValidationAppError("Article featured image file is unavailable for upload.")
        root = self.settings.resolved_storage_root.resolve()
        candidate = (root / asset.file_path).resolve()
        if not str(candidate).startswith(str(root)) or not candidate.is_file():
            raise ValidationAppError("Article featured image file could not be found on disk.")
        image_bytes = candidate.read_bytes()
        media_response = self.http.request(
            "POST",
            f"{self._wordpress_api_base(profile)}/media",
            headers=headers,
            files={"file": (asset.file_name, image_bytes, asset.mime_type or "image/png")},
            publish_mutation=True,
        )
        media_data = self._publication_response_json(media_response)
        remote_id = media_data.get("id")
        if isinstance(remote_id, bool) or not str(remote_id).isdigit():
            raise VerificationRequiredError(
                "WordPress did not return a valid uploaded featured media ID."
            )
        return int(remote_id)

    def _embed_featured_image_html(
        self,
        article: Any,
        html: str,
        *,
        metadata_warnings: list[str],
    ) -> str:
        featured_id = getattr(article, "featured_media_id", None)
        if not featured_id:
            return html
        if f"/api/v1/media/public/{featured_id}/" in html:
            return html
        if resolve_public_media_base_url(self.settings) is None:
            metadata_warnings.append(
                "Featured image was not embedded remotely because PUBLIC_MEDIA_BASE_URL / "
                "APP_URL is not configured as a public HTTPS URL."
            )
            return html
        public_url = editorial_media_url(self.settings, int(featured_id))
        alt = html_escape(
            str(getattr(article, "title", None) or "Featured image")[:255],
            quote=True,
        )
        return (
            f'<figure><img src="{html_escape(public_url, quote=True)}" alt="{alt}"></figure>\n'
            f"{html}"
        )

    def _publish_article(self, article: Any, profile: Any, job: Any) -> dict[str, Any]:
        credentials = self._credentials(profile)
        status_value = job.requested_status
        previous = next(
            (
                row
                for row in self.editorial_repo.list_publication_records(article.id)
                if row.profile_id == profile.id
                and row.external_id
                and row.status in {"draft_created", "draft", "scheduled", "published"}
            ),
            None,
        )
        settings = self._settings(profile.platform, profile.settings_json, strict=False)
        html = sanitize_article_html(article.body_html)
        metadata_warnings: list[str] = []
        if profile.platform == "wordpress_com":
            headers = self._wordpress_com_headers(credentials)
            path = f"{self._wordpress_api_base(profile)}/posts"
            if previous:
                if not str(previous.external_id).isdigit():
                    raise ValidationAppError("The saved WordPress.com post ID is invalid.")
                path += f"/{previous.external_id}"
            remote_status = "future" if status_value == "schedule" else status_value
            payload: dict[str, Any] = {
                "title": article.title,
                "slug": article.slug or None,
                "content": html,
                "status": remote_status,
                "excerpt": article.meta_description or None,
            }
            unsupported_seo: list[str] = []
            if (getattr(article, "seo_title", None) or "").strip():
                unsupported_seo.append("SEO title")
            if (getattr(article, "focus_keyphrase", None) or "").strip():
                unsupported_seo.append("focus keyphrase")
            if unsupported_seo:
                metadata_warnings.append(
                    f"Unsupported SEO metadata ({', '.join(unsupported_seo)}) is not accepted "
                    "by the core WordPress.com REST API and was not updated remotely."
                )
            categories = settings.get("categories") or settings.get("default_categories")
            tags = settings.get("tags") or settings.get("default_tags")
            if categories:
                payload["categories"] = categories
            if tags:
                payload["tags"] = tags
            resolved_featured_media = self._resolve_wordpress_featured_media(
                profile, headers, article, job
            )
            if resolved_featured_media is not None:
                payload["featured_media"] = resolved_featured_media
            if status_value == "schedule":
                raw_scheduled_at = (job.result_json or {}).get("scheduled_at")
                if not isinstance(raw_scheduled_at, str):
                    raise ValidationAppError("WordPress.com scheduled publication time is missing.")
                scheduled_at = datetime.fromisoformat(raw_scheduled_at)
                if scheduled_at.tzinfo is None:
                    scheduled_at = scheduled_at.replace(tzinfo=UTC)
                payload["date_gmt"] = (
                    scheduled_at.astimezone(UTC).replace(tzinfo=None).isoformat(timespec="seconds")
                )
            response = self.http.request(
                "POST",
                path,
                headers=headers,
                json_body=payload,
                publish_mutation=True,
            )
            data = self._publication_response_json(response)
            if status_value in {"publish", "schedule"}:
                expected_remote_status = "future" if status_value == "schedule" else "publish"
                if str(data.get("status") or "").lower() != expected_remote_status:
                    raise VerificationRequiredError(
                        "WordPress.com accepted the request without confirming the "
                        "requested remote publication status."
                    )
        elif profile.platform == "wordpress":
            headers = self._wordpress_headers(credentials)
            path = f"{self._wordpress_api_base(profile)}/posts"
            if previous:
                if not str(previous.external_id).isdigit():
                    raise ValidationAppError("The saved WordPress post ID is invalid.")
                path += f"/{previous.external_id}"
            wp_payload: dict[str, Any] = {
                **settings,
                "title": article.title,
                "slug": article.slug or None,
                "content": html,
                "status": status_value,
                "excerpt": article.meta_description or None,
            }
            resolved_featured_media = self._resolve_wordpress_featured_media(
                profile, headers, article, job
            )
            if resolved_featured_media is not None:
                wp_payload["featured_media"] = resolved_featured_media
            response = self.http.request(
                "POST",
                path,
                headers=headers,
                json_body=wp_payload,
                publish_mutation=True,
            )
            data = self._publication_response_json(response)
        elif profile.platform == "telegraph":
            if status_value != "publish":
                raise ValidationAppError("Telegraph publishes pages immediately.")
            token = credentials.get("access_token", "").strip()
            if not token:
                raise ValidationAppError("A verified Telegraph token is required.")
            method = "createPage"
            if previous:
                if not re.fullmatch(r"[A-Za-z0-9_-]{1,255}", str(previous.external_id)):
                    raise ValidationAppError("The saved Telegraph page path is invalid.")
                method = f"editPage/{previous.external_id}"
            telegraph_html = self._embed_featured_image_html(
                article, html, metadata_warnings=metadata_warnings
            )
            data = self._telegraph_request(
                method,
                {
                    **{
                        key: settings[key]
                        for key in ("author_name", "author_url")
                        if key in settings
                    },
                    "access_token": token,
                    "title": article.title[:256],
                    "content": page_content(telegraph_html),
                },
                mutation=True,
            )
        else:
            blog_id = (profile.account_id or "").strip()
            if not blog_id.isdigit():
                raise ValidationAppError("Set a valid Blogger blog ID before publishing.")
            token = self._blogger_access_token(credentials)
            path = f"{BLOGGER_API}/blogs/{blog_id}/posts"
            if previous:
                if not str(previous.external_id).isdigit():
                    raise ValidationAppError("The saved Blogger post ID is invalid.")
                path += f"/{previous.external_id}"
            blogger_html = self._embed_featured_image_html(
                article, html, metadata_warnings=metadata_warnings
            )
            response = self.http.request(
                "PUT" if previous else "POST",
                path,
                headers={"Authorization": f"Bearer {token}"},
                params=None
                if previous
                else {"isDraft": "true" if status_value == "draft" else "false"},
                json_body={
                    **settings,
                    "title": article.title,
                    "content": blogger_html,
                },
                publish_mutation=True,
            )
            data = self._publication_response_json(response)
            if previous and status_value == "publish":
                data = self._publication_response_json(
                    self.http.request(
                        "POST",
                        f"{path}/publish",
                        headers={"Authorization": f"Bearer {token}"},
                        publish_mutation=True,
                    )
                )
        external_id = data.get("path" if profile.platform == "telegraph" else "id")
        published_url = (
            data.get("link")
            if profile.platform in {"wordpress", "wordpress_com"}
            else data.get("url")
        )
        if external_id is None:
            raise VerificationRequiredError("CMS accepted the request without an article ID.")
        if status_value == "publish" and (
            not isinstance(published_url, str)
            or urlparse(published_url).scheme not in {"https", "http"}
            or not urlparse(published_url).hostname
        ):
            raise VerificationRequiredError("Verify the publication URL returned by the CMS.")
        response_summary: dict[str, Any] = {
            "id": str(external_id),
            "link": str(published_url) if published_url else None,
            "status": data.get("status"),
        }
        if metadata_warnings:
            response_summary["metadata_warnings"] = metadata_warnings
        return {
            "external_id": str(external_id),
            "published_url": str(published_url) if published_url else None,
            "status": status_value,
            "scheduled_at": (job.result_json or {}).get("scheduled_at"),
            "wordpress_site_id": (
                str(profile.account_id) if profile.platform == "wordpress_com" else None
            ),
            "metadata_warnings": metadata_warnings,
            "response": response_summary,
        }

    def _update_publication_history(self, job: Any, data: dict[str, Any]) -> None:
        get_record = getattr(self.editorial_repo, "get_publication_record_by_idempotency_key", None)
        update_record = getattr(self.editorial_repo, "update_publication_record", None)
        if get_record is None or update_record is None:
            return
        record = get_record(job.idempotency_key)
        if record is not None:
            update_record(record, data)

    def execute_job(self, job_id: int, *, website_blog_id: int | None = None) -> Any:
        job = self.editorial_repo.get_publication_job(job_id)
        if job is None:
            raise NotFoundError(f"Article publication job #{job_id} not found.")
        managed = bool((job.result_json or {}).get("website_blog", False))
        website_cms = bool((job.result_json or {}).get("website_cms"))
        if (managed or website_cms) and website_blog_id is None:
            raise ConflictError("Run this scheduled publication through the Automation Engine.")
        if website_blog_id is not None:
            article = self.editorial_repo.get_article_by_id(job.article_id)
            if not (managed or website_cms) or not article or article.website_id != website_blog_id:
                raise ConflictError("This job does not belong to this website blog schedule.")
        claimed = self.editorial_repo.claim_publication_job(
            job_id,
            stale_before=utc_now_naive()
            - timedelta(minutes=self.settings.publishing_stale_timeout_minutes),
        )
        if claimed is None:
            return self.editorial_repo.get_publication_job(job_id)
        self._update_publication_history(
            claimed,
            {
                "status": "submitting",
                "retry_count": max(0, claimed.attempts - 1),
                "error_message": None,
            },
        )
        if (claimed.result_json or {}).get("recovered_stale_worker"):
            self._update_publication_history(
                claimed,
                {
                    "status": "reconciliation_required",
                    "error_message": "Prior worker stopped during external publication.",
                },
            )
            return self.editorial_repo.update_publication_job(
                claimed,
                {
                    "status": "verification_required",
                    "completed_at": utc_now_naive(),
                    "error_message": (
                        "A prior worker stopped during publication. Verify the CMS before "
                        "retrying to avoid duplicate content."
                    ),
                    "result_json": {
                        **(claimed.result_json or {}),
                        "verification_required": True, "recovered_stale_worker": True,
                    },
                },
            )
        article = self.editorial_repo.get_article_by_id(claimed.article_id)
        profile = self.editorial_repo.get_profile_by_id(claimed.profile_id)
        if article is None or profile is None:
            self._update_publication_history(
                claimed,
                {
                    "status": "failed",
                    "error_message": "Article or publishing profile no longer exists.",
                },
            )
            return self.editorial_repo.update_publication_job(
                claimed,
                {
                    "status": "failed",
                    "completed_at": utc_now_naive(),
                    "error_message": "Article or publishing profile no longer exists.",
                },
            )
        expected_revision = (claimed.result_json or {}).get("revision")
        approved_id = (claimed.result_json or {}).get("approved_revision_id")
        if (
            article.status != ("scheduled" if managed or approved_id else "approved")
            or ((managed or approved_id) and not expected_revision)
            or (approved_id and not managed
                and self.editorial_repo.latest_article_revision_id(article.id) != approved_id)
        ) or (
            expected_revision and expected_revision != self._revision(article, website_blog=managed)
        ):
            self._update_publication_history(
                claimed,
                {
                    "status": "failed",
                    "error_message": "Approve and queue the current revision before publishing.",
                },
            )
            return self.editorial_repo.update_publication_job(
                claimed,
                {
                    "status": "failed",
                    "completed_at": utc_now_naive(),
                    "error_message": "Approve and queue the current revision before publishing.",
                },
            )
        try:
            if not profile.enabled or profile.connection_status != "connected":
                raise ValidationAppError(
                    "Test and enable the editorial integration before publishing."
                )
            if managed:
                self._verify_website_blog_job(article, profile, claimed)
            elif website_cms and (
                not approved_id
                or self.editorial_repo.website_blog_profile_id(article.website_id) != profile.id
                or not self.is_website_blog_profile_ready(article.website_id, profile.id)
            ):
                raise ConflictError("Check the approved website CMS destination.")
            reservation = self._validate_medium_publication(
                article,
                profile,
                claimed.requested_status,
                publish_at=(
                    datetime.fromisoformat((claimed.result_json or {})["scheduled_at"])
                    if claimed.requested_status == "schedule"
                    and (claimed.result_json or {}).get("scheduled_at")
                    else None
                ),
                require_due=claimed.requested_status != "schedule",
            )
            result = self._publish_article(article, profile, claimed)
            if managed:
                self._verify_website_blog_receipt(article, profile, result)
        except VerificationRequiredError as exc:
            safe_error = redact_text(str(exc))[:500]
            self._update_publication_history(
                claimed,
                {
                    "status": "reconciliation_required",
                    "retry_count": max(0, claimed.attempts - 1),
                    "error_message": safe_error,
                },
            )
            return self.editorial_repo.update_publication_job(
                claimed,
                {
                    "status": "verification_required",
                    "completed_at": utc_now_naive(),
                    "error_message": safe_error,
                    "result_json": {
                        **(claimed.result_json or {}),
                        "verification_required": True, "code": exc.code,
                        "revision": expected_revision,
                    },
                },
            )
        except PublisherError as exc:
            safe_error = redact_text(str(exc))[:500]
            if profile.platform == "wordpress_com" and exc.http_status == 401:
                self.editorial_repo.update_profile(
                    profile,
                    {
                        "connection_status": "error",
                        "enabled": False,
                        "last_verified_at": None,
                    },
                )
            if exc.retryable and claimed.attempts < self.settings.publishing_max_attempts:
                delay_seconds = min(
                    3600,
                    exc.retry_after_seconds or 30 * (2 ** max(0, claimed.attempts - 1)),
                )
                retry_at = utc_now_naive() + timedelta(seconds=delay_seconds)
                retry_result = dict(claimed.result_json or {})
                retry_result.update(
                    {
                        "code": exc.code,
                        "category": exc.error_category,
                        "retry_at": retry_at.isoformat(),
                        "revision": expected_revision,
                    }
                )
                self._update_publication_history(
                    claimed,
                    {
                        "status": "queued",
                        "retry_count": claimed.attempts,
                        "error_message": safe_error,
                    },
                )
                return self.editorial_repo.update_publication_job(
                    claimed,
                    {
                        "status": "queued",
                        "available_at": retry_at,
                        "started_at": None,
                        "completed_at": None,
                        "error_message": safe_error,
                        "result_json": retry_result,
                    },
                )
            self._update_publication_history(
                claimed,
                {
                    "status": "failed",
                    "retry_count": max(0, claimed.attempts - 1),
                    "error_message": safe_error,
                },
            )
            return self.editorial_repo.update_publication_job(
                claimed,
                {
                    "status": "failed",
                    "completed_at": utc_now_naive(),
                    "error_message": safe_error,
                    "result_json": {
                        **(claimed.result_json or {}),
                        "code": exc.code, "category": exc.error_category,
                        "revision": expected_revision,
                    },
                },
            )
        except (ConflictError, ValidationAppError) as exc:
            safe_error = redact_text(str(exc))[:500]
            if exc.code == "MATCH_REVIEW_REQUIRED":
                self._flag_match_review(article, commit=False)
            self._update_publication_history(
                claimed,
                {
                    "status": "failed",
                    "retry_count": max(0, claimed.attempts - 1),
                    "error_message": safe_error,
                },
            )
            return self.editorial_repo.update_publication_job(
                claimed,
                {
                    "status": "failed",
                    "completed_at": utc_now_naive(),
                    "error_message": safe_error,
                    "result_json": {
                        **(claimed.result_json or {}), "code": exc.code,
                        "revision": expected_revision,
                    },
                },
            )
        now = utc_now_naive()
        if (
            reservation is not None
            and self.medium_service is not None
            and result["status"] == "publish"
        ):
            self.medium_service.transition_reservation(
                reservation.medium_id,
                reservation.id,
                "published",
                published_url=result["published_url"],
                published_at=now,
            )
        history_data = {
            "article_id": article.id,
            "medium_id": getattr(profile, "medium_id", None),
            "profile_id": profile.id,
            "job_id": claimed.id,
            "idempotency_key": claimed.idempotency_key,
            "platform": profile.platform,
            "external_id": result["external_id"],
            "published_url": result["published_url"],
            "status": (
                "published"
                if result["status"] == "publish"
                else "scheduled"
                if result["status"] == "schedule"
                else "draft"
                if profile.platform == "wordpress_com"
                else "draft_created"
            ),
            "api_verified": True,
            "administrator_reported": False,
            "published_at": now if result["status"] == "publish" else None,
            "wordpress_site_id": result["wordpress_site_id"],
            "publication_type": (
                "scheduled"
                if result["status"] == "schedule"
                else "immediate"
                if result["status"] == "publish"
                else "draft"
            ),
            "scheduled_at": (
                datetime.fromisoformat(result["scheduled_at"])
                if result["scheduled_at"]
                else None
            ),
            "retry_count": max(0, claimed.attempts - 1),
            "error_message": None,
            "response_json": result["response"],
        }
        if managed:
            return self._complete_website_blog(article, claimed, history_data, result, now)
        if result["status"] == "publish" and (claimed.result_json or {}).get("scheduled_at"):
            history_data["publication_type"] = "scheduled"
            history_data["scheduled_at"] = datetime.fromisoformat(
                claimed.result_json["scheduled_at"]
            )
        self._update_publication_history(claimed, history_data)
        if result["status"] in {"publish", "schedule"}:
            self.editorial_repo.save_article(
                article,
                {"status": "published" if result["status"] == "publish" else "scheduled"},
                user_id=None,
                change_note=(
                    f"Published to {profile.platform}"
                    if result["status"] == "publish"
                    else f"Scheduled on {profile.platform}"
                ),
            )
            get_topic = getattr(self.editorial_repo, "get_topic", None)
            if result["status"] == "publish" and get_topic and getattr(article, "topic_id", None):
                topic = get_topic(article.website_id, article.topic_id)
                if topic is not None and topic.status != "published":
                    self.editorial_repo.update_topic(topic, {"status": "published"})
        return self.editorial_repo.update_publication_job(
            claimed,
            {
                "status": "completed",
                "completed_at": now,
                "error_message": None,
                "result_json": {
                    "published_url": result["published_url"],
                    "external_id": result["external_id"],
                    "status": result["status"],
                    "scheduled_at": result["scheduled_at"],
                    **(
                        {"metadata_warnings": result["metadata_warnings"]}
                        if result.get("metadata_warnings")
                        else {}
                    ),
                },
            },
        )

    @staticmethod
    def _parse_remote_gmt(raw_date: Any, fallback: datetime) -> datetime:
        if isinstance(raw_date, str) and raw_date.strip():
            try:
                parsed = datetime.fromisoformat(raw_date.strip().replace("Z", "+00:00"))
                return (
                    parsed.astimezone(UTC).replace(tzinfo=None)
                    if parsed.tzinfo
                    else parsed
                )
            except ValueError:
                pass
        return fallback

    def _apply_wordpress_com_remote_state(
        self,
        record: Any,
        remote: dict[str, Any],
        *,
        from_reconciliation: bool = False,
    ) -> bool:
        now = utc_now_naive()
        remote_status = str(remote.get("status") or "").lower()
        remote_id = str(remote.get("id") or record.external_id or "").strip() or None
        remote_url = remote.get("link")
        valid_url = (
            isinstance(remote_url, str)
            and urlparse(remote_url).scheme in {"https", "http"}
            and bool(urlparse(remote_url).hostname)
        )
        if remote_status == "future":
            scheduled_dt = self._parse_remote_gmt(
                remote.get("date_gmt"),
                getattr(record, "scheduled_at", None) or now,
            )
            if from_reconciliation or record.status != "scheduled":
                self.editorial_repo.update_publication_record(
                    record,
                    {
                        "external_id": remote_id,
                        "published_url": remote_url if valid_url else record.published_url,
                        "status": "scheduled",
                        "scheduled_at": scheduled_dt,
                        "api_verified": True,
                        "error_message": None,
                        "response_json": {
                            "id": remote_id,
                            "status": "future",
                            "link": remote_url if valid_url else None,
                        },
                    },
                )
                article = self.editorial_repo.get_article_by_id(record.article_id)
                if article is not None and article.status == "approved":
                    self.editorial_repo.save_article(
                        article,
                        {"status": "scheduled"},
                        user_id=None,
                        change_note="WordPress.com scheduled post reconciled",
                    )
                return True
            return False
        if remote_status == "publish":
            if not valid_url:
                self.editorial_repo.update_publication_record(
                    record,
                    {
                        "external_id": remote_id,
                        "status": "reconciliation_required",
                        "error_message": "WordPress.com publication URL could not be verified.",
                    },
                )
                return False
            published_at = self._parse_remote_gmt(remote.get("date_gmt"), now)
            self.editorial_repo.update_publication_record(
                record,
                {
                    "external_id": remote_id,
                    "status": "published",
                    "published_url": remote_url,
                    "published_at": published_at,
                    "api_verified": True,
                    "error_message": None,
                    "response_json": {
                        "id": remote_id,
                        "status": "publish",
                        "link": remote_url,
                    },
                },
            )
            article = self.editorial_repo.get_article_by_id(record.article_id)
            if article is not None:
                get_topic = getattr(self.editorial_repo, "get_topic", None)
                topic = (
                    get_topic(article.website_id, article.topic_id)
                    if get_topic and getattr(article, "topic_id", None)
                    else None
                )
                if (
                    self.medium_service is not None
                    and record.medium_id is not None
                    and topic is not None
                    and topic.reservation_id
                ):
                    self.medium_service.transition_reservation(
                        record.medium_id,
                        topic.reservation_id,
                        "published",
                        published_url=remote_url,
                        published_at=published_at,
                    )
                if article.status != "published":
                    self.editorial_repo.save_article(
                        article,
                        {"status": "published"},
                        user_id=None,
                        change_note="WordPress.com confirmed publication",
                    )
                if topic is not None and topic.status != "published":
                    self.editorial_repo.update_topic(topic, {"status": "published"})
            return True
        if remote_status in {"draft", "trash", "deleted"}:
            was_scheduled = (
                record.status == "scheduled"
                or getattr(record, "publication_type", None) == "scheduled"
            )
            next_status = "cancelled" if was_scheduled else "draft"
            self.editorial_repo.update_publication_record(
                record,
                {
                    "external_id": remote_id,
                    "published_url": remote_url if valid_url else record.published_url,
                    "status": next_status,
                    "api_verified": True,
                    "error_message": (
                        "The scheduled post is no longer scheduled remotely."
                        if next_status == "cancelled"
                        else None
                    ),
                    "response_json": {
                        "id": remote_id,
                        "status": remote_status,
                        "link": remote_url if valid_url else None,
                    },
                },
            )
            article = self.editorial_repo.get_article_by_id(record.article_id)
            if article is not None and article.status == "scheduled":
                self.editorial_repo.save_article(
                    article,
                    {"status": "approved"},
                    user_id=None,
                    change_note="WordPress.com scheduled post is no longer published",
                )
                get_topic = getattr(self.editorial_repo, "get_topic", None)
                topic = (
                    get_topic(article.website_id, article.topic_id)
                    if get_topic and getattr(article, "topic_id", None)
                    else None
                )
                if (
                    self.medium_service is not None
                    and record.medium_id is not None
                    and topic is not None
                    and topic.reservation_id
                ):
                    self.medium_service.transition_reservation(
                        record.medium_id, topic.reservation_id, "cancelled"
                    )
            return True
        self.editorial_repo.update_publication_record(
            record,
            {
                "external_id": remote_id,
                "status": "reconciliation_required",
                "error_message": (
                    "WordPress.com returned an unsupported remote post status."
                ),
            },
        )
        return False

    def reconcile_wordpress_com_record(self, record_id: int) -> Any:
        get_record = getattr(self.editorial_repo, "get_publication_record", None)
        record = get_record(record_id) if callable(get_record) else None
        if record is None or record.platform != "wordpress_com":
            raise NotFoundError(f"WordPress.com publication record #{record_id} not found.")
        profile = (
            self.editorial_repo.get_profile_by_id(record.profile_id)
            if record.profile_id is not None
            else None
        )
        if profile is None or not profile.encrypted_credentials:
            raise ConflictError("WordPress.com connection is unavailable for reconciliation.")
        try:
            headers = self._wordpress_com_headers(self._credentials(profile))
        except ValidationAppError as exc:
            raise ConflictError(
                "WordPress.com access token is unavailable for reconciliation."
            ) from exc
        base = self._wordpress_api_base(profile)
        job = (
            self.editorial_repo.get_publication_job(record.job_id)
            if getattr(record, "job_id", None) is not None
            else None
        )
        if job and (job.result_json or {}).get("website_blog"):
            if job.status == "verification_required" and (job.result_json or {}).get(
                "cms_confirmed"
            ):
                self.retry_job(job.id)
                return record
            raise ConflictError(
                "Verify this website blog at its publishing destination. "
                "Native WordPress.com reconciliation is limited to its own scheduled posts."
            )
        remote: dict[str, Any] | None = None
        try:
            if record.external_id and str(record.external_id).isdigit():
                remote = self._response_json(
                    self.http.request(
                        "GET",
                        f"{base}/posts/{record.external_id}",
                        headers=headers,
                        params={"context": "edit"},
                    )
                )
            else:
                article = self.editorial_repo.get_article_by_id(record.article_id)
                slug = (getattr(article, "slug", None) or "").strip() if article else ""
                if not slug:
                    raise ValidationAppError(
                        "Cannot reconcile without a saved post ID or article slug."
                    )
                response = self.http.request(
                    "GET",
                    f"{base}/posts",
                    headers=headers,
                    params={"slug": slug, "status": "any", "context": "edit", "per_page": "10"},
                )
                items = response.json()
                if not isinstance(items, list):
                    raise PublisherError(
                        "WordPress.com returned an invalid reconciliation response.",
                        error_category="provider_outage",
                        code="WORDPRESS_INVALID_RECONCILE",
                    )
                remote = next(
                    (
                        item
                        for item in items
                        if isinstance(item, dict) and str(item.get("slug") or "") == slug
                    ),
                    None,
                )
        except PublisherError as exc:
            if exc.http_status == 401:
                self.editorial_repo.update_profile(
                    profile,
                    {
                        "connection_status": "error",
                        "enabled": False,
                        "last_verified_at": None,
                    },
                )
            raise

        if remote is None:
            updated = self.editorial_repo.update_publication_record(
                record,
                {
                    "status": "failed",
                    "error_message": (
                        "Reconciliation confirmed no matching remote WordPress.com post; "
                        "it is safe to retry publication."
                    ),
                },
            )
            if job is not None and job.status == "verification_required":
                self.editorial_repo.update_publication_job(
                    job,
                    {
                        "status": "failed",
                        "completed_at": utc_now_naive(),
                        "error_message": (
                            "Reconciliation confirmed no remote post was created; safe to retry."
                        ),
                    },
                )
            return updated

        changed = self._apply_wordpress_com_remote_state(
            record, remote, from_reconciliation=True
        )
        if changed and job is not None and job.status == "verification_required":
            self.editorial_repo.update_publication_job(
                job,
                {
                    "status": "completed",
                    "completed_at": utc_now_naive(),
                    "error_message": None,
                    "result_json": {
                        "external_id": record.external_id,
                        "published_url": record.published_url,
                        "status": record.status,
                        "reconciled": True,
                    },
                },
            )
        return record

    def sync_wordpress_com_publications(
        self, *, limit: int = 50, website_id: int | None = None,
    ) -> int:
        list_scheduled = getattr(
            self.editorial_repo, "list_scheduled_publication_records", None
        )
        if list_scheduled is None:
            return 0
        now = utc_now_naive()
        records = list_scheduled(
            platform="wordpress_com",
            due_before=now + timedelta(minutes=5),
            limit=limit,
            **({"website_id": website_id} if website_id is not None else {}),
        )
        synchronized = 0
        for record in records:
            profile = (
                self.editorial_repo.get_profile_by_id(record.profile_id)
                if record.profile_id is not None
                else None
            )
            if profile is None or not profile.encrypted_credentials:
                self.editorial_repo.update_publication_record(
                    record,
                    {
                        "status": "reconciliation_required",
                        "error_message": "WordPress.com connection is unavailable.",
                    },
                )
                continue
            try:
                credentials = self._credentials(profile)
                remote = self._response_json(
                    self.http.request(
                        "GET",
                        f"{self._wordpress_api_base(profile)}/posts/{record.external_id}",
                        headers=self._wordpress_com_headers(credentials),
                        params={"context": "edit"},
                    )
                )
            except ValidationAppError:
                self.editorial_repo.update_publication_record(
                    record,
                    {
                        "status": "reconciliation_required",
                        "error_message": "WordPress.com connection is unavailable.",
                    },
                )
                continue
            except PublisherError as exc:
                safe_error = redact_text(str(exc))[:500]
                if exc.http_status == 401:
                    self.editorial_repo.update_profile(
                        profile,
                        {
                            "connection_status": "error",
                            "enabled": False,
                            "last_verified_at": None,
                        },
                    )
                if exc.retryable:
                    self.editorial_repo.update_publication_record(
                        record,
                        {
                            "retry_count": int(getattr(record, "retry_count", 0) or 0) + 1,
                            "error_message": safe_error,
                        },
                    )
                else:
                    self.editorial_repo.update_publication_record(
                        record,
                        {
                            "status": "reconciliation_required",
                            "error_message": safe_error,
                        },
                    )
                continue
            if self._apply_wordpress_com_remote_state(record, remote):
                synchronized += 1
        return synchronized

    def _verify_website_blog_job(self, article: Any, profile: Any, job: Any) -> None:
        from app.services.editorial.website_blog_publication import validate_website_blog
        from app.services.editorial.weekly_blog_service import (
            as_local_date,
            frequency_period,
            local_utc,
        )

        repository = SQLAlchemyBlogGenerationRepository(self.editorial_repo.db)
        site = repository.website(article.website_id, lock=True)
        current_article = self.editorial_repo.get_article(
            article.website_id, article.id, for_update=True,
        )
        slot = repository.slot_for_article(article.website_id, article.id, lock=True)
        config = repository.settings(article.website_id)
        repository.db.refresh(profile, with_for_update=True)
        now = utc_now_naive()
        if (
            site is None or site.status != "active" or current_article is None
            or current_article.status != "scheduled" or slot is None or config is None
            or config.publishing_profile_id != profile.id
            or slot.publication_job_id != job.id or not slot.active_keyword_hash
            or slot.actual_published_at or not slot.scheduled_at or slot.scheduled_at > now
            or not slot.approved_revision_id
            or slot.approved_revision_id != (job.result_json or {}).get("approved_revision_id")
            or repository.latest_revision_id(article.id) != slot.approved_revision_id
            or self._revision(current_article, website_blog=True) != job.result_json["revision"]
            or job.requested_status != "publish"
            or not self.is_website_blog_profile_ready(site.id, profile.id)
        ):
            raise ConflictError("Check the website schedule, approved revision and integration.")
        start, end = frequency_period(as_local_date(now), config.frequency)
        if repository.published_count(
            site.id, local_utc(start), local_utc(end), exclude_slot=slot.id,
        ) >= config.posts:
            raise ValidationAppError("The website reached its publication limit for this period.")
        if repository.publication(article.id):
            raise ConflictError("A confirmed publication already exists for this article.")
        validate_website_blog(
            site, article, slot, self.website_blog_ai() if self.website_blog_ai else None,
        )

    def _verify_website_blog_receipt(
        self, article: Any, profile: Any, result: dict[str, Any],
    ) -> None:
        from app.services.editorial.blog_links import valid_article_url

        site = self.website_repo.get_by_id(article.website_id)
        url = result["published_url"] or ""
        status = str(result["response"].get("status") or "").casefold()
        if (
            site is None or not valid_article_url(url) or not is_same_site(url, site.domain)
            or (profile.platform in {"wordpress", "wordpress_com"} and status != "publish")
            or (profile.platform == "blogger" and status and status != "live")
        ):
            raise VerificationRequiredError(
                "Verify the CMS publication status and URL on the registered website."
            )

    def _complete_website_blog(
        self, article: Any, job: Any, history: dict[str, Any],
        result: dict[str, Any], now: datetime,
    ) -> Any:
        from app.services.editorial.website_blog_publication import sync_website_blog

        repository = SQLAlchemyBlogGenerationRepository(self.editorial_repo.db)
        slot = repository.slot_for_article(article.website_id, article.id, lock=True)
        record = self.editorial_repo.get_publication_record_by_idempotency_key(job.idempotency_key)
        details = {
            **(job.result_json or {}), "published_url": result["published_url"],
            "external_id": result["external_id"], "status": result["status"],
            "metadata_warnings": result["metadata_warnings"],
        }
        try:
            if slot is None or record is None:
                raise ConflictError("The local scheduled publication record is missing.")
            history["publication_type"] = "scheduled"
            content_id = sync_website_blog(
                repository, article, slot, result["published_url"], now,
            )
            self.editorial_repo.update_publication_record(record, history, commit=False)
            completed = self.editorial_repo.update_publication_job(
                job, {
                    "status": "completed", "completed_at": now, "error_message": None,
                    "result_json": details,
                },
            )
        except (AppError, SQLAlchemyError):
            repository.db.rollback()
            message = "CMS confirmed publication. Retry to synchronize the local records only."
            self._update_publication_history(
                job, {
                    **history, "status": "reconciliation_required", "error_message": message,
                },
            )
            return self.editorial_repo.update_publication_job(
                job, {
                    "status": "verification_required", "completed_at": now,
                    "error_message": message, "result_json": {**details, "cms_confirmed": True},
                },
            )
        if self.inspect_published_blog is not None:
            try:
                self.inspect_published_blog(article.website_id, content_id)
            except (AppError, OSError, SQLAlchemyError):
                repository.db.rollback()
                completed = self.editorial_repo.update_publication_job(
                    completed, {
                        "result_json": {
                            **details, "indexing": "The indexing check could not be queued.",
                        },
                    },
                )
        return completed

    def run_due_website_blog_jobs(self, website_id: int, *, limit: int = 10) -> list[Any]:
        jobs = self.editorial_repo.list_due_publication_jobs(
            limit=limit, website_blog_id=website_id,
            stale_before=utc_now_naive()
            - timedelta(minutes=self.settings.publishing_stale_timeout_minutes),
        )
        return [self.execute_job(job.id, website_blog_id=website_id) for job in jobs]

    def run_due_jobs(self, *, limit: int = 10, platform: str | None = None) -> list[Any]:
        list_due = getattr(self.editorial_repo, "list_due_publication_jobs", None)
        if list_due is None:
            return []
        jobs = list_due(limit=limit, platform=platform)
        if platform in {None, "wordpress_com"}:
            self.sync_wordpress_com_publications()
        return [self.execute_job(job.id) for job in jobs]

    def retry_job(self, job_id: int) -> Any:
        job = self.editorial_repo.get_publication_job(job_id)
        if job is None:
            raise NotFoundError(f"Article publication job #{job_id} not found.")
        managed = bool((job.result_json or {}).get("website_blog"))
        if managed:
            article = self.editorial_repo.get_article_by_id(job.article_id)
            repository = SQLAlchemyBlogGenerationRepository(self.editorial_repo.db)
            if article is None:
                raise ConflictError("The scheduled website article no longer exists.")
            website = repository.website(article.website_id, lock=True)
            article = self.editorial_repo.get_article(
                article.website_id, job.article_id, for_update=True,
            )
            if website is None or website.status != "active" or article is None:
                raise ConflictError("Activate the target website before retrying publication.")
            slot = repository.slot_for_article(website.id, article.id, lock=True)
            job = self.editorial_repo.get_publication_job(job_id, for_update=True)
            if (
                job is None or slot is None or slot.publication_job_id != job.id
                or not slot.approved_revision_id or not slot.active_keyword_hash
                or article.status != "scheduled"
                or repository.latest_revision_id(article.id) != slot.approved_revision_id
            ):
                raise ConflictError("Approve and schedule the current revision before retrying.")
            if job.status == "verification_required" and (job.result_json or {}).get(
                "cms_confirmed"
            ):
                return self._recover_website_blog_sync(article, job)
            if job.status != "failed":
                raise ConflictError("Only failed website publishing jobs can be retried.")
        else:
            slot = None
            if job.status in {
                "queued", "processing", "completed", "verification_required", "cancelled",
            }:
                raise ConflictError(f"Article publication job #{job_id} cannot be retried.")
        if job.attempts >= self.settings.publishing_max_attempts:
            raise ConflictError("Article publication retry limit has been reached.")
        if managed:
            history = self.editorial_repo.get_publication_record_by_idempotency_key(
                job.idempotency_key,
            )
            if history is not None:
                self.editorial_repo.update_publication_record(
                    history, {"status": "queued", "error_message": None}, commit=False,
                )
        updated = self.editorial_repo.update_publication_job(
            job,
            {
                "status": "queued",
                "available_at": max(utc_now_naive(), slot.scheduled_at)
                if slot and slot.scheduled_at else utc_now_naive(),
                "started_at": None,
                "completed_at": None,
                "error_message": None,
            },
        )
        if managed or (job.result_json or {}).get("approved_revision_id"):
            return updated
        try:
            self.dispatcher(updated.id)
        except Exception as exc:
            self.editorial_repo.update_publication_job(
                updated,
                {
                    "status": "failed",
                    "completed_at": utc_now_naive(),
                    "error_message": f"Failed to dispatch publication worker: {exc}"[:500],
                },
            )
            raise
        return updated

    def _recover_website_blog_sync(self, article: Any, job: Any) -> Any:
        record = self.editorial_repo.get_publication_record_by_idempotency_key(
            job.idempotency_key,
        )
        if (
            record is None or record.status != "reconciliation_required" or not record.api_verified
            or not record.external_id or not record.published_url or record.published_at is None
        ):
            raise ConflictError("The confirmed publication receipt is unavailable for recovery.")
        result = {
            "status": "publish",
            "external_id": record.external_id,
            "published_url": record.published_url,
            "metadata_warnings": (record.response_json or {}).get("metadata_warnings", []),
        }
        return self._complete_website_blog(
            article, job, {"status": "published", "error_message": None},
            result, record.published_at,
        )

    def get_job(self, job_id: int) -> Any:
        job = self.editorial_repo.get_publication_job(job_id)
        if job is None:
            raise NotFoundError(f"Article publication job #{job_id} not found.")
        return job

    def list_article_jobs(self, website_id: int, article_id: int) -> list[Any]:
        if self.editorial_repo.get_article(website_id, article_id) is None:
            raise NotFoundError(f"Editorial article #{article_id} not found.")
        return self.editorial_repo.list_publication_jobs_for_article(article_id)
