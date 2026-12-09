from __future__ import annotations

import base64
import hashlib
import json
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlparse

import httpx

from app.config import BACKEND_ROOT, Settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.core.security import decrypt_secret, encrypt_secret
from app.models.base import utc_now_naive
from app.repositories.editorial_repo import EditorialRepositoryProtocol
from app.repositories.website_repo import WebsiteRepositoryProtocol
from app.schemas.editorial import (
    ArticlePublishingProfileResponse,
    ArticlePublishQueueResponse,
)
from app.services.editorial.editorial_service import sanitize_article_html
from app.services.editorial.telegraph import TELEGRAPH_API, page_content
from app.services.publishers.base import classify_http_failure
from app.services.publishers.exceptions import PublisherError, VerificationRequiredError
from app.services.scanner.security import _build_pinned_url, validate_outbound_url

if TYPE_CHECKING:
    from app.services.mediums import MediumService

BLOGGER_API = "https://www.googleapis.com/blogger/v3"
GOOGLE_TOKEN_API = "https://oauth2.googleapis.com/token"
SUPPORTED_ARTICLE_PUBLISHERS = frozenset({"wordpress", "blogger", "telegraph"})
_CMS_FIELDS = {
    "wordpress": {"author", "categories", "tags"},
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
    ) -> None:
        self.settings = settings
        self.website_repo = website_repo
        self.editorial_repo = editorial_repo
        self.http = http_client or ArticlePublisherHttpClient(settings=settings)
        self.dispatcher = dispatcher or self._dispatch_job
        self.medium_service = medium_service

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

    def list_profiles(self, website_id: int) -> list[ArticlePublishingProfileResponse]:
        self._website(website_id)
        return [
            self._profile_response(profile)
            for profile in self.editorial_repo.list_profiles(website_id)
        ]

    @staticmethod
    def _settings(platform: str, data: Any, *, strict: bool = True) -> dict[str, Any]:
        selected: dict[str, Any] = {}
        for key in _CMS_FIELDS.get(platform, set()):
            value = (data or {}).get(key)
            if value is None or value == "":
                continue
            if key == "author":
                valid = type(value) is int and value > 0
            elif key in {"categories", "tags"}:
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
            credentials = self._credentials(profile) if profile.encrypted_credentials else {}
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

    @staticmethod
    def _wordpress_api_base(profile: Any) -> str:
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

    def _ensure_telegraph_medium_profile(self, medium_id: int) -> Any:
        medium = self._telegraph_medium(medium_id)
        existing = self.editorial_repo.get_profile_for_medium(medium_id)
        if existing is not None:
            return existing
        active_sites = self.medium_service.repo.active_website_ids() if self.medium_service else []
        if not active_sites:
            raise ValidationAppError("Add an active website before configuring Telegraph.")
        created = self.create_profile(
            active_sites[0],
            {
                "platform": "telegraph",
                "medium_id": medium.id,
                "name": medium.account_name,
                "destination_url": "https://telegra.ph",
                "settings": {"short_name": medium.account_name[:32]},
            },
        )
        profile = self.editorial_repo.get_profile_by_id(created.id)
        assert profile is not None
        return profile

    def configure_telegraph_medium(
        self, medium_id: int, config: dict[str, Any]
    ) -> ArticlePublishingProfileResponse:
        medium = self._telegraph_medium(medium_id)
        profile = self._ensure_telegraph_medium_profile(medium_id)
        merged_settings = dict(profile.settings_json or {})
        for field in ("short_name", "author_name", "author_url"):
            if field in config:
                raw = config[field]
                merged_settings[field] = str(raw).strip() if raw is not None else ""
        if not str(merged_settings.get("short_name") or "").strip():
            merged_settings["short_name"] = medium.account_name[:32]

        token = str(config.get("access_token") or "").strip()
        update_payload: dict[str, Any] = {
            "name": medium.account_name,
            "settings": merged_settings,
        }
        if token:
            update_payload["credentials"] = {"access_token": token}
        saved = self.update_profile(profile.website_id, profile.id, update_payload)

        want_auto = config.get("auto_publish_enabled")
        want_enabled = config.get("enabled")
        if (
            (token or saved.has_credentials)
            and (want_enabled or want_auto)
            and saved.connection_status != "connected"
        ):
            saved = self.test_profile(profile.website_id, profile.id)

        toggle_payload: dict[str, Any] = {}
        if want_auto is not None:
            toggle_payload["auto_publish_enabled"] = bool(want_auto)
            if want_auto and want_enabled is None:
                toggle_payload["enabled"] = True
        if want_enabled is not None:
            toggle_payload["enabled"] = bool(want_enabled)
        if toggle_payload:
            saved = self.update_profile(profile.website_id, profile.id, toggle_payload)
        return saved

    def create_telegraph_medium_account(self, medium_id: int) -> ArticlePublishingProfileResponse:
        profile = self._ensure_telegraph_medium_profile(medium_id)
        if not profile.encrypted_credentials or profile.connection_status == "error":
            self.create_telegraph_account(profile.website_id, profile.id)
        verified = self.test_profile(profile.website_id, profile.id)
        if not verified.enabled:
            return self.update_profile(profile.website_id, profile.id, {"enabled": True})
        return verified

    def test_telegraph_medium(self, medium_id: int) -> ArticlePublishingProfileResponse:
        self._telegraph_medium(medium_id)
        profile = self.editorial_repo.get_profile_for_medium(medium_id)
        if profile is None:
            raise ValidationAppError(
                "Create or save a Telegraph account token before testing the connection."
            )
        return self.test_profile(profile.website_id, profile.id)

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

    def enqueue_publication(
        self,
        website_id: int,
        article_id: int,
        profile_id: int,
        *,
        requested_status: str,
        dispatch: bool = True,
        available_at: datetime | None = None,
    ) -> ArticlePublishQueueResponse:
        article = self.editorial_repo.get_article(website_id, article_id)
        if article is None:
            raise NotFoundError(f"Editorial article #{article_id} not found.")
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
        if requested_status not in {"draft", "publish"}:
            raise ValidationAppError("Requested publication status must be draft or publish.")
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
        scheduling_later = target_available > now
        self._validate_medium_publication(
            article,
            profile,
            requested_status,
            publish_at=target_available,
            require_due=not scheduling_later,
        )
        records = self.editorial_repo.list_publication_records(article_id)
        if profile.platform != "telegraph" and any(
            record.profile_id == profile_id and record.status == "published" for record in records
        ):
            raise ConflictError(
                "This article already has a successful publication record for this profile."
            )
        if self.editorial_repo.has_active_publication_job(article_id, profile_id):
            raise ConflictError("A publication job for this article and profile is already active.")
        revision = self._revision(article)
        identity = hashlib.sha256(
            json.dumps(
                {
                    "article_id": article.id,
                    "profile_id": profile.id,
                    "revision": revision,
                    "requested_status": requested_status,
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
        job = self.editorial_repo.create_publication_job(
            {
                "article_id": article.id,
                "profile_id": profile.id,
                "idempotency_key": idempotency_key,
                "status": "queued",
                "requested_status": requested_status,
                "attempts": 0,
                "available_at": target_available,
                "started_at": None,
                "completed_at": None,
                "error_message": None,
                "result_json": {
                    "stage": "scheduled" if scheduling_later else "queued",
                    "article_id": article.id,
                    "revision": revision,
                },
            }
        )
        if dispatch and not scheduling_later:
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
                raise
        return ArticlePublishQueueResponse(
            job=job,
            notice=(
                "Publication scheduled for the reserved Telegraph slot."
                if scheduling_later
                else "Publication queued; the background worker will use the selected CMS API."
            ),
        )

    @staticmethod
    def _revision(article: Any) -> str:
        fields = [article.title, article.slug, article.body_html, article.meta_description]
        return hashlib.sha256(json.dumps(fields, ensure_ascii=True).encode()).hexdigest()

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
            return None
        if topic.medium_id != medium_id or topic.status in {"archived", "rejected"}:
            raise ConflictError("Use the approved topic's assigned editorial medium.")
        if not self.editorial_repo.topic_reference_is_current(topic):
            raise ConflictError(
                "Review the source or approved backlink before sending this article."
            )
        if status_value != "publish":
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

    def _publish_article(self, article: Any, profile: Any, job: Any) -> dict[str, Any]:
        credentials = self._credentials(profile)
        status_value = job.requested_status
        previous = next(
            (
                row
                for row in self.editorial_repo.list_publication_records(article.id)
                if row.profile_id == profile.id
                and row.external_id
                and row.status in {"draft_created", "published"}
            ),
            None,
        )
        settings = self._settings(profile.platform, profile.settings_json, strict=False)
        html = sanitize_article_html(article.body_html)
        if profile.platform == "wordpress":
            headers = self._wordpress_headers(credentials)
            path = f"{self._wordpress_api_base(profile)}/posts"
            if previous:
                if not str(previous.external_id).isdigit():
                    raise ValidationAppError("The saved WordPress post ID is invalid.")
                path += f"/{previous.external_id}"
            response = self.http.request(
                "POST",
                path,
                headers=headers,
                json_body={
                    **settings,
                    "title": article.title,
                    "slug": article.slug or None,
                    "content": html,
                    "status": status_value,
                    "excerpt": article.meta_description or None,
                },
                publish_mutation=True,
            )
            data = self._response_json(response)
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
                    "content": page_content(html),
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
                    "content": html,
                },
                publish_mutation=True,
            )
            data = self._response_json(response)
            if previous and status_value == "publish":
                data = self._response_json(
                    self.http.request(
                        "POST",
                        f"{path}/publish",
                        headers={"Authorization": f"Bearer {token}"},
                        publish_mutation=True,
                    )
                )
        external_id = data.get("path" if profile.platform == "telegraph" else "id")
        published_url = data.get("link") if profile.platform == "wordpress" else data.get("url")
        if external_id is None:
            raise VerificationRequiredError("CMS accepted the request without an article ID.")
        if status_value == "publish" and (
            not isinstance(published_url, str)
            or urlparse(published_url).scheme not in {"https", "http"}
            or not urlparse(published_url).hostname
        ):
            raise VerificationRequiredError("Verify the publication URL returned by the CMS.")
        return {
            "external_id": str(external_id),
            "published_url": str(published_url) if published_url else None,
            "status": status_value,
            "response": {
                "id": str(external_id),
                "link": str(published_url) if published_url else None,
                "status": data.get("status"),
            },
        }

    def execute_job(self, job_id: int) -> Any:
        job = self.editorial_repo.get_publication_job(job_id)
        if job is None:
            raise NotFoundError(f"Article publication job #{job_id} not found.")
        claimed = self.editorial_repo.claim_publication_job(
            job_id,
            stale_before=utc_now_naive()
            - timedelta(minutes=self.settings.publishing_stale_timeout_minutes),
        )
        if claimed is None:
            return self.editorial_repo.get_publication_job(job_id)
        if (claimed.result_json or {}).get("recovered_stale_worker"):
            return self.editorial_repo.update_publication_job(
                claimed,
                {
                    "status": "verification_required",
                    "completed_at": utc_now_naive(),
                    "error_message": (
                        "A prior worker stopped during publication. Verify the CMS before "
                        "retrying to avoid duplicate content."
                    ),
                    "result_json": {"verification_required": True, "recovered_stale_worker": True},
                },
            )
        article = self.editorial_repo.get_article_by_id(claimed.article_id)
        profile = self.editorial_repo.get_profile_by_id(claimed.profile_id)
        if article is None or profile is None:
            return self.editorial_repo.update_publication_job(
                claimed,
                {
                    "status": "failed",
                    "completed_at": utc_now_naive(),
                    "error_message": "Article or publishing profile no longer exists.",
                },
            )
        expected_revision = (claimed.result_json or {}).get("revision")
        if article.status != "approved" or (
            expected_revision and expected_revision != self._revision(article)
        ):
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
            reservation = self._validate_medium_publication(
                article, profile, claimed.requested_status
            )
            result = self._publish_article(article, profile, claimed)
        except VerificationRequiredError as exc:
            return self.editorial_repo.update_publication_job(
                claimed,
                {
                    "status": "verification_required",
                    "completed_at": utc_now_naive(),
                    "error_message": str(exc)[:500],
                    "result_json": {
                        "verification_required": True, "code": exc.code,
                        "revision": expected_revision,
                    },
                },
            )
        except PublisherError as exc:
            return self.editorial_repo.update_publication_job(
                claimed,
                {
                    "status": "failed",
                    "completed_at": utc_now_naive(),
                    "error_message": str(exc)[:500],
                    "result_json": {
                        "code": exc.code, "category": exc.error_category,
                        "revision": expected_revision,
                    },
                },
            )
        except (ConflictError, ValidationAppError) as exc:
            return self.editorial_repo.update_publication_job(
                claimed,
                {
                    "status": "failed",
                    "completed_at": utc_now_naive(),
                    "error_message": str(exc)[:500],
                    "result_json": {"code": exc.code, "revision": expected_revision},
                },
            )
        now = utc_now_naive()
        if reservation is not None and self.medium_service is not None:
            self.medium_service.transition_reservation(
                reservation.medium_id,
                reservation.id,
                "published",
                published_url=result["published_url"],
                published_at=now,
            )
        self.editorial_repo.create_publication_record(
            {
                "article_id": article.id,
                "medium_id": getattr(profile, "medium_id", None),
                "profile_id": profile.id,
                "job_id": claimed.id,
                "idempotency_key": claimed.idempotency_key,
                "platform": profile.platform,
                "external_id": result["external_id"],
                "published_url": result["published_url"],
                "status": "published" if result["status"] == "publish" else "draft_created",
                "api_verified": True,
                "administrator_reported": False,
                "published_at": now if result["status"] == "publish" else None,
                "response_json": result["response"],
            }
        )
        if result["status"] == "publish":
            self.editorial_repo.save_article(
                article,
                {"status": "published"},
                user_id=None,
                change_note=f"Published to {profile.platform}",
            )
            get_topic = getattr(self.editorial_repo, "get_topic", None)
            if get_topic and getattr(article, "topic_id", None):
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
                },
            },
        )

    def run_due_jobs(self, *, limit: int = 10, platform: str | None = None) -> list[Any]:
        list_due = getattr(self.editorial_repo, "list_due_publication_jobs", None)
        if list_due is None:
            return []
        jobs = list_due(limit=limit, platform=platform)
        return [self.execute_job(job.id) for job in jobs]

    def retry_job(self, job_id: int) -> Any:
        job = self.editorial_repo.get_publication_job(job_id)
        if job is None:
            raise NotFoundError(f"Article publication job #{job_id} not found.")
        if job.status in {"queued", "processing", "completed", "verification_required"}:
            raise ConflictError(f"Article publication job #{job_id} cannot be retried.")
        if job.attempts >= self.settings.publishing_max_attempts:
            raise ConflictError("Article publication retry limit has been reached.")
        updated = self.editorial_repo.update_publication_job(
            job,
            {
                "status": "queued",
                "available_at": utc_now_naive(),
                "completed_at": None,
                "error_message": None,
            },
        )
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

    def get_job(self, job_id: int) -> Any:
        job = self.editorial_repo.get_publication_job(job_id)
        if job is None:
            raise NotFoundError(f"Article publication job #{job_id} not found.")
        return job

    def list_article_jobs(self, website_id: int, article_id: int) -> list[Any]:
        if self.editorial_repo.get_article(website_id, article_id) is None:
            raise NotFoundError(f"Editorial article #{article_id} not found.")
        return self.editorial_repo.list_publication_jobs_for_article(article_id)
