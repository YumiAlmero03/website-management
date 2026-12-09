from __future__ import annotations

import contextlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urlparse

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.core.exceptions import ValidationAppError
from app.core.security import decrypt_secret, encrypt_secret
from app.models.backlink_indexing import IndexingProviderConfiguration
from app.models.base import utc_now_naive
from app.models.website import Website
from app.services.backlink_indexing.technical_inspector import normalize_public_url
from app.services.indexing_service import (
    IndexingQuotaExceeded,
    IndexingService,
)
from app.services.monitoring.health_service import HealthService
from app.services.publishers.backlinks import property_authorizes_url

GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"
SEARCH_CONSOLE_SITES_URL = "https://www.googleapis.com/webmasters/v3/sites"
URL_INSPECT_ENDPOINT = "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect"
MAX_CREDENTIALS_BYTES = 64 * 1024


@dataclass(frozen=True)
class ResolvedGoogleProperty:
    config_id: int | None
    website_id: int | None
    property_url: str
    property_type: str  # domain | url_prefix
    auth_mode: str  # service_account | oauth | website_reuse
    service_account_json: str | None = None
    oauth_payload: dict[str, Any] | None = None


@dataclass(frozen=True)
class GoogleInspectionOutcome:
    google_index_status: str  # indexed | not_indexed | canonical_mismatch | inspection_failed
    google_request_status: str | None
    verdict: str | None = None
    coverage_state: str | None = None
    indexing_state: str | None = None
    robots_txt_state: str | None = None
    page_fetch_state: str | None = None
    google_canonical: str | None = None
    user_canonical: str | None = None
    last_crawl_time: datetime | None = None
    inspection_result_url: str | None = None
    search_console_url: str | None = None
    raw_json: dict[str, Any] | None = None
    error_message: str | None = None
    retry_after_seconds: int | None = None
    transient: bool = False


def classify_property_type(property_url: str) -> str:
    stripped = property_url.strip()
    if stripped.startswith("sc-domain:"):
        return "domain"
    return "url_prefix"


def normalize_gsc_property_url(raw_url: str) -> str:
    value = raw_url.strip()
    if not value:
        raise ValidationAppError(
            "Provide a Search Console property URL (e.g. sc-domain:example.com)."
        )
    if value.startswith("sc-domain:"):
        domain = value.removeprefix("sc-domain:").strip().lower().rstrip(".")
        if not domain or "/" in domain:
            raise ValidationAppError("Invalid domain property; expected sc-domain:example.com.")
        return f"sc-domain:{domain}"
    parsed = urlparse(value)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ValidationAppError(
            "URL-prefix Search Console property must start with http:// or https://."
        )
    path = parsed.path or "/"
    if not path.endswith("/"):
        path = f"{path}/"
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{path}"


def validate_service_account_json(raw_bytes_or_text: bytes | str) -> tuple[str, str]:
    raw_text = (
        raw_bytes_or_text.decode("utf-8")
        if isinstance(raw_bytes_or_text, bytes)
        else raw_bytes_or_text
    )
    if len(raw_text.encode("utf-8")) > MAX_CREDENTIALS_BYTES:
        raise ValidationAppError("Service-account JSON must not exceed 64 KB.")
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValidationAppError("Service-account credentials must be valid JSON.") from exc
    if not isinstance(parsed, dict) or parsed.get("type") != "service_account":
        raise ValidationAppError("Upload a Google Cloud service_account JSON key.")
    private_key = parsed.get("private_key")
    client_email = parsed.get("client_email")
    token_uri = parsed.get("token_uri") or GOOGLE_TOKEN_URI
    if (
        not isinstance(private_key, str)
        or not private_key.strip()
        or not isinstance(client_email, str)
        or not client_email.strip()
        or token_uri != GOOGLE_TOKEN_URI
    ):
        raise ValidationAppError("Service-account JSON is missing required Google fields.")
    try:
        key_obj = serialization.load_pem_private_key(private_key.encode("utf-8"), password=None)
    except (TypeError, ValueError) as exc:
        raise ValidationAppError("Service-account private key is invalid.") from exc
    if not isinstance(key_obj, RSAPrivateKey):
        raise ValidationAppError("Service-account private key must be an RSA key.")
    return raw_text, client_email.strip()


def build_gsc_inspect_deeplink(property_url: str, target_url: str) -> str:
    return (
        "https://search.google.com/search-console/inspect"
        f"?resource_id={quote(property_url, safe='')}&id={quote(target_url, safe='')}"
    )


def _parse_iso_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    val = str(raw).strip()
    if not val:
        return None
    if val.endswith("Z"):
        val = val[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(val)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        return parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed


class GoogleSearchConsoleCoordinator:
    """Reuses existing IndexingService Google auth/inspection across centralized & site configs."""

    def __init__(
        self,
        *,
        db: Session,
        settings: Settings,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.transport = transport
        self._indexing_service = IndexingService(
            db=db,
            settings=settings,
            health_service=HealthService(settings=settings),
        )

    def _oauth_access_token(self, oauth_payload: dict[str, Any]) -> str:
        client_id = (
            str(oauth_payload.get("client_id") or "").strip()
            or self.settings.google_oauth_client_id.strip()
        )
        client_secret = (
            str(oauth_payload.get("client_secret") or "").strip()
            or self.settings.google_oauth_client_secret.strip()
        )
        refresh_token = str(oauth_payload.get("refresh_token") or "").strip()
        if not client_id or not client_secret or not refresh_token:
            raise ValidationAppError(
                "Google OAuth credentials require client_id, client_secret, and refresh_token."
            )
        with httpx.Client(transport=self.transport, timeout=20.0) as client:
            resp = client.post(
                GOOGLE_TOKEN_URI,
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
            )
            resp.raise_for_status()
            token = str(resp.json().get("access_token") or "").strip()
            if not token:
                raise RuntimeError("Google OAuth refresh response did not include access_token.")
            return token

    def _access_token_from_resolved(
        self, resolved: ResolvedGoogleProperty, *, scope: str | None = None
    ) -> str:
        if resolved.auth_mode == "oauth" and resolved.oauth_payload:
            return self._oauth_access_token(resolved.oauth_payload)
        if resolved.service_account_json:
            return self._indexing_service.get_access_token(
                resolved.service_account_json, scope=scope, transport=self.transport
            )
        raise ValidationAppError("Google Search Console credentials are not configured.")

    def _decrypt_config_secret(self, cfg: IndexingProviderConfiguration) -> dict[str, Any]:
        if not cfg.encrypted_credentials_json:
            return {}
        raw = decrypt_secret(cfg.encrypted_credentials_json, self.settings.app_encryption_key)
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return data if isinstance(data, dict) else {}

    def encrypt_oauth_credentials(
        self,
        *,
        refresh_token: str,
        client_id: str | None = None,
        client_secret: str | None = None,
        account_email: str | None = None,
    ) -> str:
        resolved_client_id = (
            (client_id or "").strip() or self.settings.google_oauth_client_id.strip()
        )
        resolved_secret = (
            (client_secret or "").strip() or self.settings.google_oauth_client_secret.strip()
        )
        if not refresh_token.strip():
            raise ValidationAppError("Provide an authorized Google OAuth refresh token.")
        if not resolved_client_id or not resolved_secret:
            raise ValidationAppError(
                "Configure Google OAuth client ID and client secret in environment or credentials."
            )
        payload = {
            "auth_mode": "oauth",
            "client_id": resolved_client_id,
            "client_secret": resolved_secret,
            "refresh_token": refresh_token.strip(),
            "account_email": (account_email or "").strip() or None,
        }
        return encrypt_secret(json.dumps(payload), self.settings.app_encryption_key)

    def _credentials_for_config(
        self, cfg: IndexingProviderConfiguration
    ) -> tuple[str, str | None, dict[str, Any] | None]:
        mode = cfg.auth_mode or (
            "website_reuse" if cfg.source_website_id else "service_account"
        )
        if mode == "website_reuse":
            site = self.db.get(Website, cfg.source_website_id) if cfg.source_website_id else None
            if site is not None and site.encrypted_gsc_service_account_json:
                raw_json = decrypt_secret(
                    site.encrypted_gsc_service_account_json, self.settings.app_encryption_key
                )
                return "service_account", raw_json, None
            fallback_json = self.settings.google_service_account_json.strip() or None
            if fallback_json:
                return "service_account", fallback_json, None
            raise ValidationAppError(
                "Selected website does not have an encrypted Google service-account key."
            )
        if mode == "oauth":
            payload = self._decrypt_config_secret(cfg)
            if payload:
                return "oauth", None, payload
            raise ValidationAppError("OAuth credentials are missing for this configuration.")
        if cfg.encrypted_credentials_json:
            raw = decrypt_secret(cfg.encrypted_credentials_json, self.settings.app_encryption_key)
            return "service_account", raw, None
        env_json = self.settings.google_service_account_json.strip() or None
        if env_json:
            return "service_account", env_json, None
        raise ValidationAppError("Upload a Google service-account JSON key or reuse a website.")

    def list_accessible_properties_for_config(
        self, cfg: IndexingProviderConfiguration
    ) -> tuple[list[dict[str, str]], str | None]:
        mode, sa_json, oauth_payload = self._credentials_for_config(cfg)
        resolved = ResolvedGoogleProperty(
            config_id=cfg.id,
            website_id=cfg.source_website_id,
            property_url=cfg.property_url or "",
            property_type=classify_property_type(cfg.property_url or ""),
            auth_mode=mode,
            service_account_json=sa_json,
            oauth_payload=oauth_payload,
        )
        token = self._access_token_from_resolved(resolved)
        with httpx.Client(transport=self.transport, timeout=20.0) as client:
            resp = client.get(
                SEARCH_CONSOLE_SITES_URL,
                headers={"Authorization": f"Bearer {token}"},
            )
            resp.raise_for_status()
            payload = resp.json()

        account_label: str | None = cfg.account_label
        if sa_json:
            with contextlib.suppress(ValueError):
                account_label = str(json.loads(sa_json).get("client_email") or "").strip() or None

        entries = payload.get("siteEntry", []) if isinstance(payload, dict) else []
        properties: list[dict[str, str]] = []
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict):
                continue
            site_url = str(entry.get("siteUrl") or "").strip()
            perm = str(entry.get("permissionLevel") or "").strip()
            if not site_url:
                continue
            properties.append(
                {
                    "siteUrl": site_url,
                    "propertyType": classify_property_type(site_url),
                    "permissionLevel": perm or "unknown",
                }
            )
        return properties, account_label

    def test_and_verify_config(
        self, cfg: IndexingProviderConfiguration
    ) -> IndexingProviderConfiguration:
        now = utc_now_naive()
        try:
            props, label = self.list_accessible_properties_for_config(cfg)
        except Exception as exc:
            cfg.connection_status = "failed"
            cfg.last_verification_message = str(exc)[:480]
            cfg.last_verified_at = now
            self.db.commit()
            raise ValidationAppError(
                f"Search Console connection test failed: {cfg.last_verification_message}"
            ) from exc

        cfg.available_properties_json = props
        if label:
            cfg.account_label = label

        prop_url = (cfg.property_url or "").strip()
        if not prop_url:
            if len(props) == 1 and props[0]["permissionLevel"] != "siteUnverifiedUser":
                prop_url = props[0]["siteUrl"]
                cfg.property_url = prop_url
                cfg.property_type = props[0]["propertyType"]
            else:
                cfg.connection_status = "connected" if props else "unauthorized"
                cfg.last_verified_at = now
                cfg.last_verification_message = (
                    f"Authenticated ({len(props)} property/properties visible). Select a property."
                )
                self.db.commit()
                return cfg

        matched = next(
            (
                entry
                for entry in props
                if entry["siteUrl"].rstrip("/") == prop_url.rstrip("/")
                or (
                    prop_url.startswith("sc-domain:")
                    and entry["siteUrl"] == prop_url
                )
            ),
            None,
        )
        if matched is None:
            cfg.connection_status = "unauthorized"
            cfg.last_verified_at = now
            cfg.last_verification_message = (
                f"Credentials authenticated, but property '{prop_url}' is not accessible."
            )
            self.db.commit()
            raise ValidationAppError(cfg.last_verification_message)
        if matched["permissionLevel"] == "siteUnverifiedUser":
            cfg.connection_status = "unauthorized"
            cfg.last_verified_at = now
            cfg.last_verification_message = (
                f"Property '{prop_url}' is unverified in Search Console."
            )
            self.db.commit()
            raise ValidationAppError(cfg.last_verification_message)

        cfg.property_url = matched["siteUrl"]
        cfg.property_type = matched["propertyType"]
        cfg.connection_status = "connected"
        cfg.last_verified_at = now
        cfg.last_verification_message = (
            f"Verified access to {matched['siteUrl']} ({matched['permissionLevel']})."
        )
        self.db.commit()
        return cfg

    def match_property_for_url(self, target_url: str) -> ResolvedGoogleProperty | None:
        normalized = normalize_public_url(target_url)
        if not normalized:
            return None
        candidates: list[tuple[int, int, ResolvedGoogleProperty]] = []

        configs = list(
            self.db.scalars(
                select(IndexingProviderConfiguration)
                .where(
                    IndexingProviderConfiguration.provider_type == "google_search_console",
                    IndexingProviderConfiguration.is_enabled.is_(True),
                    IndexingProviderConfiguration.connection_status == "connected",
                )
                .order_by(IndexingProviderConfiguration.id.asc())
            )
        )
        for cfg in configs:
            prop_url = (cfg.property_url or "").strip()
            if not prop_url or not property_authorizes_url(prop_url, normalized):
                continue
            try:
                mode, sa_json, oauth_payload = self._credentials_for_config(cfg)
            except ValidationAppError:
                continue
            specificity = (0 if prop_url.startswith("sc-domain:") else 1), len(prop_url)
            candidates.append(
                (
                    specificity[0],
                    specificity[1],
                    ResolvedGoogleProperty(
                        config_id=cfg.id,
                        website_id=cfg.source_website_id,
                        property_url=prop_url,
                        property_type=classify_property_type(prop_url),
                        auth_mode=mode,
                        service_account_json=sa_json,
                        oauth_payload=oauth_payload,
                    ),
                )
            )

        # Also check verified Websites directly so existing site GSC configs work seamlessly
        sites = list(
            self.db.scalars(
                select(Website)
                .where(
                    Website.gsc_property_verified_at.is_not(None),
                    Website.gsc_property_url.is_not(None),
                )
                .order_by(Website.id.asc())
            )
        )
        for site in sites:
            prop_url = (site.gsc_property_url or "").strip()
            if not prop_url or not property_authorizes_url(prop_url, normalized):
                continue
            sa_json: str | None = None
            if site.encrypted_gsc_service_account_json:
                sa_json = decrypt_secret(
                    site.encrypted_gsc_service_account_json, self.settings.app_encryption_key
                )
            elif self.settings.google_service_account_json.strip():
                sa_json = self.settings.google_service_account_json.strip()
            if not sa_json:
                continue
            specificity = (0 if prop_url.startswith("sc-domain:") else 1), len(prop_url)
            candidates.append(
                (
                    specificity[0],
                    specificity[1],
                    ResolvedGoogleProperty(
                        config_id=None,
                        website_id=site.id,
                        property_url=prop_url,
                        property_type=classify_property_type(prop_url),
                        auth_mode="website_reuse",
                        service_account_json=sa_json,
                        oauth_payload=None,
                    ),
                )
            )

        if not candidates:
            return None
        candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return candidates[0][2]

    def inspect_url(
        self, resolved: ResolvedGoogleProperty, target_url: str
    ) -> GoogleInspectionOutcome:
        try:
            token = self._access_token_from_resolved(resolved)
            with httpx.Client(transport=self.transport, timeout=45.0) as client:
                resp = client.post(
                    URL_INSPECT_ENDPOINT,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "application/json",
                    },
                    json={"inspectionUrl": target_url, "siteUrl": resolved.property_url},
                )
                self._indexing_service._raise_for_google_status(resp)
                payload = resp.json()
        except IndexingQuotaExceeded as exc:
            return GoogleInspectionOutcome(
                google_index_status="inspection_failed",
                google_request_status=None,
                error_message=str(exc),
                retry_after_seconds=exc.retry_after_seconds,
                transient=True,
            )
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            return GoogleInspectionOutcome(
                google_index_status="inspection_failed",
                google_request_status=None,
                error_message=f"Google URL Inspection HTTP {code}",
                transient=code == 408 or 500 <= code < 600,
            )
        except (httpx.RequestError, RuntimeError, TypeError, ValueError, ValidationAppError) as exc:
            return GoogleInspectionOutcome(
                google_index_status="inspection_failed",
                google_request_status=None,
                error_message=str(exc)[:480],
                transient=isinstance(exc, httpx.TransportError),
            )

        insp = payload.get("inspectionResult") if isinstance(payload, dict) else {}
        if not isinstance(insp, dict):
            insp = {}
        raw_idx = insp.get("indexStatusResult")
        idx = raw_idx if isinstance(raw_idx, dict) else {}
        verdict = str(idx.get("verdict") or "").strip() or None
        coverage = str(idx.get("coverageState") or "").strip() or None
        indexing_state = str(idx.get("indexingState") or "").strip() or None
        robots_state = str(idx.get("robotsTxtState") or "").strip() or None
        fetch_state = str(idx.get("pageFetchState") or "").strip() or None
        google_canonical = str(idx.get("googleCanonical") or "").strip() or None
        user_canonical = str(idx.get("userCanonical") or "").strip() or None
        last_crawl = _parse_iso_dt(idx.get("lastCrawlTime"))
        result_link = str(insp.get("inspectionResultLink") or "").strip() or None
        sc_url = result_link or build_gsc_inspect_deeplink(resolved.property_url, target_url)

        norm_target = (normalize_public_url(target_url) or target_url).rstrip("/")
        norm_google_canon = (
            normalize_public_url(google_canonical).rstrip("/") if google_canonical else None
        )

        verdict_pass = (verdict or "").upper() == "PASS"
        coverage_lower = (coverage or "").lower()
        explicit_not_indexed = "not indexed" in coverage_lower
        canonical_mismatch_text = "different canonical" in coverage_lower or (
            norm_google_canon is not None and norm_google_canon != norm_target
        )

        if canonical_mismatch_text:
            status = "canonical_mismatch"
        elif verdict_pass and "indexed" in coverage_lower and not explicit_not_indexed:
            status = "indexed"
        elif (verdict or "").upper() in {"NEUTRAL", "FAIL", "PARTIAL"} or coverage is not None:
            status = "not_indexed"
        else:
            status = "not_indexed"

        req_status: str | None = None
        if status in {"not_indexed", "canonical_mismatch"}:
            req_status = "ready_to_request"

        return GoogleInspectionOutcome(
            google_index_status=status,
            google_request_status=req_status,
            verdict=verdict,
            coverage_state=coverage,
            indexing_state=indexing_state,
            robots_txt_state=robots_state,
            page_fetch_state=fetch_state,
            google_canonical=google_canonical,
            user_canonical=user_canonical,
            last_crawl_time=last_crawl,
            inspection_result_url=result_link,
            search_console_url=sc_url,
            raw_json=payload if isinstance(payload, dict) else None,
        )

    def submit_sitemap(
        self, resolved: ResolvedGoogleProperty, sitemap_url: str
    ) -> tuple[bool, int | None, str]:
        try:
            token = self._access_token_from_resolved(
                resolved, scope=self._indexing_service.GSC_WEBMASTERS_SCOPE
            )
            encoded_site = quote(resolved.property_url, safe="")
            encoded_feed = quote(sitemap_url.strip(), safe="")
            endpoint = f"{SEARCH_CONSOLE_SITES_URL}/{encoded_site}/sitemaps/{encoded_feed}"
            with httpx.Client(transport=self.transport, timeout=30.0) as client:
                resp = client.put(endpoint, headers={"Authorization": f"Bearer {token}"})
                self._indexing_service._raise_for_google_status(resp, treat_403_as_permission=True)
                return True, resp.status_code, f"Sitemap submitted to {resolved.property_url}."
        except Exception as exc:
            return False, None, str(exc)[:480]
