from __future__ import annotations

import contextlib
import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.config import BACKEND_ROOT, Settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.core.logging import redact_text
from app.core.security import encrypt_secret
from app.models.activity_log import ActivityLog
from app.models.backlink_indexing import (
    BacklinkIndexingJob,
    BacklinkIndexingResult,
    BacklinkRecord,
    IndexingHostVerification,
    IndexingProviderConfiguration,
    IndexingSubmissionHistory,
)
from app.models.base import ensure_utc, utc_now_naive
from app.models.medium import Medium, MediumPlatform
from app.models.website import Website
from app.repositories.activity_log_repo import SQLAlchemyActivityLogRepository
from app.repositories.settings_repo import SQLAlchemySettingsRepository
from app.repositories.twoindex_repo import TWOINDEX_PROJECT_ID_KEY
from app.schemas.backlink_indexing import (
    BacklinkBankCreateRequest,
    BacklinkBankListResponse,
    BacklinkIndexingDetailResponse,
    BacklinkIndexingFilterOption,
    BacklinkIndexingFiltersMeta,
    BacklinkIndexingItem,
    BacklinkIndexingJobResponse,
    BacklinkIndexingListResponse,
    BacklinkIndexingSummary,
    BacklinkUrlUpdateRequest,
    ExistingManualPlatformBacklink,
    GeneralIndexingSettingsPayload,
    GoogleConfigCreate,
    GoogleConfigResponse,
    GoogleConfigUpdate,
    HostVerificationResponse,
    IndexingIntegrationsOverview,
    IndexingSubmissionHistoryItem,
    IndexNowConfigCreate,
    IndexNowConfigResponse,
    IndexNowConfigUpdate,
    MediumBacklinkAvailabilityResponse,
    MediumBacklinkCreateRequest,
    RunBacklinkIndexingRequest,
    TwoIndexSettingsPayload,
    TwoIndexSettingsResponse,
    TwoIndexTestResponse,
)
from app.schemas.common import PaginationMeta
from app.schemas.settings import SettingUpdateItem
from app.services.backlink_indexing.backlink_bank_sync import (
    create_or_update_manual_backlink,
    ensure_result_row,
    sync_backlink_bank_from_publications,
    update_manual_backlink_url,
)
from app.services.backlink_indexing.gsc_provider import (
    GoogleSearchConsoleCoordinator,
    classify_property_type,
    normalize_gsc_property_url,
    validate_service_account_json,
)
from app.services.backlink_indexing.indexnow import (
    INDEXNOW_DEFAULT_ENDPOINT,
    default_key_location,
    generate_indexnow_key,
    hosting_instructions,
    normalize_hostname,
    submit_indexnow_batch,
    validate_indexnow_key,
    validate_key_location,
    verify_host_key_file,
)
from app.services.backlink_indexing.technical_inspector import (
    TechnicalInspectionResult,
    _comparable_destination,
    inspect_backlink_url,
)
from app.services.backlink_indexing.twoindex import TwoIndexClient
from app.services.backlink_indexing.twoindex_workflow import TwoIndexBacklinkWorkflow
from app.services.monitoring.health_service import HealthService
from app.services.scanner.security import SafeHttpFetcher, validate_outbound_url
from app.services.settings_service import SettingsService

_THIRD_PARTY_UNSUPPORTED_HOSTS = {
    "telegra.ph",
    "facebook.com",
    "www.facebook.com",
    "m.facebook.com",
    "x.com",
    "twitter.com",
    "mobile.twitter.com",
    "medium.com",
    "linkedin.com",
    "www.linkedin.com",
    "pinterest.com",
    "www.pinterest.com",
    "quora.com",
    "www.quora.com",
    "reddit.com",
    "www.reddit.com",
    "threads.net",
    "www.threads.net",
}
_ACTIVE_JOB_STATUSES = ("queued", "processing", "deferred")
_MONITORING_HOURS_SCHEDULE = (24, 72, 168)


class BacklinkIndexingManagerService:
    STALE_TIMEOUT_MINUTES = 30

    def __init__(
        self,
        *,
        db: Session,
        settings: Settings,
        health_service: HealthService | None = None,
        fetcher: SafeHttpFetcher | None = None,
        dispatcher: Any = None,
        gsc_transport: httpx.BaseTransport | None = None,
        indexnow_transport: httpx.BaseTransport | None = None,
        twoindex_transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.health_service = health_service or HealthService(settings=settings)
        self.fetcher = fetcher or SafeHttpFetcher(settings=settings)
        self.dispatcher = dispatcher
        self.gsc_transport = gsc_transport
        self.indexnow_transport = indexnow_transport
        self.gsc = GoogleSearchConsoleCoordinator(
            db=db, settings=settings, transport=gsc_transport
        )
        self.twoindex = TwoIndexBacklinkWorkflow(
            db, settings, TwoIndexClient(
                api_token=settings.two_index_api_token.get_secret_value(),
                transport=twoindex_transport,
            ),
            resolver=getattr(self.fetcher, "resolver", None),
        )

    def _settings_service(self) -> SettingsService:
        return SettingsService(
            settings=self.settings,
            settings_repo=SQLAlchemySettingsRepository(self.db),
            activity_repo=SQLAlchemyActivityLogRepository(self.db),
        )

    def get_general_settings(self) -> GeneralIndexingSettingsPayload:
        eff = self._settings_service().get_effective_map()
        return GeneralIndexingSettingsPayload(
            max_urls_per_run=int(eff.get("indexing.max_urls_per_run", 10)),
            requests_per_day=int(eff.get("indexing.requests_per_day", 200)),
            background_concurrency=int(eff.get("indexing.background_concurrency", 1)),
            recheck_frequency_hours=int(eff.get("indexing.recheck_frequency_hours", 24)),
            max_monitoring_days=int(eff.get("indexing.max_monitoring_days", 30)),
            auto_processing_enabled=bool(eff.get("indexing.auto_processing_enabled", False)),
            skip_already_indexed=bool(eff.get("indexing.skip_already_indexed", True)),
            retry_limit=int(eff.get("indexing.retry_limit", 3)),
        )

    def update_general_settings(
        self, payload: GeneralIndexingSettingsPayload, *, user_id: int, ip_address: str | None
    ) -> GeneralIndexingSettingsPayload:
        updates = [
            SettingUpdateItem(key="indexing.max_urls_per_run", value=payload.max_urls_per_run),
            SettingUpdateItem(key="indexing.requests_per_day", value=payload.requests_per_day),
            SettingUpdateItem(
                key="indexing.background_concurrency", value=payload.background_concurrency
            ),
            SettingUpdateItem(
                key="indexing.recheck_frequency_hours", value=payload.recheck_frequency_hours
            ),
            SettingUpdateItem(
                key="indexing.max_monitoring_days", value=payload.max_monitoring_days
            ),
            SettingUpdateItem(
                key="indexing.auto_processing_enabled", value=payload.auto_processing_enabled
            ),
            SettingUpdateItem(
                key="indexing.skip_already_indexed", value=payload.skip_already_indexed
            ),
            SettingUpdateItem(key="indexing.retry_limit", value=payload.retry_limit),
        ]
        self._settings_service().bulk_update(
            updates=updates, user_id=user_id, ip_address=ip_address
        )
        self.db.commit()
        return self.get_general_settings()

    @staticmethod
    def _indexnow_response(cfg: IndexingProviderConfiguration) -> IndexNowConfigResponse:
        host = cfg.hostname or ""
        key = cfg.indexnow_key or ""
        loc = cfg.key_location or (f"https://{host}/{key}.txt" if host and key else "")
        return IndexNowConfigResponse(
            id=cfg.id,
            name=cfg.name,
            hostname=host,
            indexnow_key=key,
            key_location=loc,
            api_endpoint=cfg.api_endpoint or INDEXNOW_DEFAULT_ENDPOINT,
            is_enabled=cfg.is_enabled,
            host_verification_status=cfg.host_verification_status,
            last_verified_at=ensure_utc(cfg.last_verified_at),
            last_verification_message=cfg.last_verification_message,
            instructions=hosting_instructions(host, key, loc) if host and key else [],
        )

    def _google_response(self, cfg: IndexingProviderConfiguration) -> GoogleConfigResponse:
        site = self.db.get(Website, cfg.source_website_id) if cfg.source_website_id else None
        mode = cfg.auth_mode or ("website_reuse" if cfg.source_website_id else "service_account")
        has_creds = bool(
            (mode == "website_reuse" and site and site.encrypted_gsc_service_account_json)
            or cfg.encrypted_credentials_json
            or self.settings.google_service_account_json.strip()
        )
        return GoogleConfigResponse(
            id=cfg.id,
            name=cfg.name,
            auth_mode=mode,
            source_website_id=cfg.source_website_id,
            source_website_name=site.name if site else None,
            has_credentials=has_creds,
            account_label=cfg.account_label,
            property_url=cfg.property_url,
            property_type=cfg.property_type,
            available_properties=list(cfg.available_properties_json or []),
            connection_status=cfg.connection_status,
            is_enabled=cfg.is_enabled,
            last_verified_at=ensure_utc(cfg.last_verified_at),
            last_verification_message=cfg.last_verification_message,
        )

    def get_integrations_overview(self) -> IndexingIntegrationsOverview:
        inow = list(
            self.db.scalars(
                select(IndexingProviderConfiguration)
                .where(IndexingProviderConfiguration.provider_type == "indexnow")
                .order_by(IndexingProviderConfiguration.id.asc())
            )
        )
        gsc_rows = list(
            self.db.scalars(
                select(IndexingProviderConfiguration)
                .where(IndexingProviderConfiguration.provider_type == "google_search_console")
                .order_by(IndexingProviderConfiguration.id.asc())
            )
        )
        websites = list(self.db.scalars(select(Website).order_by(Website.name.asc())))
        reusable = [
            {
                "id": site.id,
                "name": site.name,
                "domain": site.domain,
                "gsc_property_url": site.gsc_property_url,
                "gsc_property_verified_at": ensure_utc(site.gsc_property_verified_at),
                "gsc_service_account_configured": bool(
                    site.encrypted_gsc_service_account_json
                    or self.settings.google_service_account_json.strip()
                ),
            }
            for site in websites
        ]
        return IndexingIntegrationsOverview(
            indexnow_configs=[self._indexnow_response(row) for row in inow],
            google_configs=[self._google_response(row) for row in gsc_rows],
            general=self.get_general_settings(),
            reusable_websites=reusable,
            twoindex=self.twoindex.configuration(),
        )

    def update_twoindex_settings(
        self, payload: TwoIndexSettingsPayload, *, user_id: int, ip_address: str | None,
    ) -> TwoIndexSettingsResponse:
        self._settings_service().bulk_update(
            updates=[SettingUpdateItem(key=TWOINDEX_PROJECT_ID_KEY, value=payload.project_id)],
            user_id=user_id, ip_address=ip_address,
        )
        return self.twoindex.configuration()

    def test_twoindex_settings(self) -> TwoIndexTestResponse:
        return self.twoindex.test_project()

    def check_twoindex_status(self, backlink_id: int) -> BacklinkIndexingDetailResponse:
        self.twoindex.lookup(backlink_id)
        return self.get_backlink_detail(backlink_id)

    def _get_provider(
        self, config_id: int, *, expected_type: str | None = None
    ) -> IndexingProviderConfiguration:
        cfg = self.db.get(IndexingProviderConfiguration, config_id)
        if cfg is None or (expected_type and cfg.provider_type != expected_type):
            raise NotFoundError(f"Indexing configuration #{config_id} not found.")
        return cfg

    def create_indexnow_config(
        self, payload: IndexNowConfigCreate, *, user_id: int | None = None
    ) -> IndexNowConfigResponse:
        host = normalize_hostname(payload.hostname)
        key = (
            validate_indexnow_key(payload.indexnow_key)
            if (payload.indexnow_key or "").strip()
            else generate_indexnow_key()
        )
        key_loc = (
            validate_key_location(host, payload.key_location)
            if (payload.key_location or "").strip()
            else default_key_location(host, key)
        )
        endpoint = payload.api_endpoint.strip() or INDEXNOW_DEFAULT_ENDPOINT
        try:
            validate_outbound_url(endpoint, resolve_dns=False)
        except Exception as exc:
            raise ValidationAppError(f"Invalid IndexNow API endpoint: {exc}") from exc

        cfg = IndexingProviderConfiguration(
            provider_type="indexnow",
            name=payload.name.strip(),
            hostname=host,
            indexnow_key=key,
            key_location=key_loc,
            api_endpoint=endpoint,
            host_verification_status="unverified",
            is_enabled=payload.is_enabled,
        )
        self.db.add(cfg)
        self.db.flush()
        self._log_activity(
            user_id=user_id,
            action="indexing.indexnow_created",
            message=f"Created IndexNow configuration '{cfg.name}' for {host}.",
            metadata={"config_id": cfg.id, "hostname": host},
        )
        self.db.commit()
        self.db.refresh(cfg)
        return self._indexnow_response(cfg)

    def update_indexnow_config(
        self,
        config_id: int,
        payload: IndexNowConfigUpdate,
        *,
        user_id: int | None = None,
    ) -> IndexNowConfigResponse:
        cfg = self._get_provider(config_id, expected_type="indexnow")
        host = normalize_hostname(payload.hostname) if payload.hostname is not None else (
            cfg.hostname or ""
        )
        key = (
            validate_indexnow_key(payload.indexnow_key)
            if payload.indexnow_key is not None and payload.indexnow_key.strip()
            else (cfg.indexnow_key or generate_indexnow_key())
        )
        custom_loc = (
            payload.key_location.strip()
            if payload.key_location is not None and payload.key_location.strip()
            else None
        )
        if custom_loc is not None:
            key_loc = validate_key_location(host, custom_loc)
        elif payload.hostname is not None or payload.indexnow_key is not None:
            key_loc = default_key_location(host, key)
        else:
            key_loc = cfg.key_location or default_key_location(host, key)

        if payload.api_endpoint is not None:
            endpoint = payload.api_endpoint.strip() or INDEXNOW_DEFAULT_ENDPOINT
            try:
                validate_outbound_url(endpoint, resolve_dns=False)
            except Exception as exc:
                raise ValidationAppError(f"Invalid IndexNow API endpoint: {exc}") from exc
            cfg.api_endpoint = endpoint

        if (
            host != cfg.hostname
            or key != cfg.indexnow_key
            or key_loc != cfg.key_location
        ):
            cfg.host_verification_status = "unverified"
            cfg.last_verified_at = None
            cfg.last_verification_message = None

        if payload.name is not None:
            cfg.name = payload.name.strip()
        cfg.hostname = host
        cfg.indexnow_key = key
        cfg.key_location = key_loc
        if payload.is_enabled is not None:
            cfg.is_enabled = payload.is_enabled

        self._log_activity(
            user_id=user_id,
            action="indexing.indexnow_updated",
            message=f"Updated IndexNow configuration '{cfg.name}'.",
            metadata={"config_id": cfg.id, "hostname": host},
        )
        self.db.commit()
        self.db.refresh(cfg)
        return self._indexnow_response(cfg)

    def regenerate_indexnow_key(
        self, config_id: int, *, user_id: int | None = None
    ) -> IndexNowConfigResponse:
        cfg = self._get_provider(config_id, expected_type="indexnow")
        host = normalize_hostname(cfg.hostname or "")
        key = generate_indexnow_key()
        cfg.indexnow_key = key
        cfg.key_location = default_key_location(host, key)
        cfg.host_verification_status = "unverified"
        cfg.last_verified_at = None
        cfg.last_verification_message = "Key regenerated; upload the new file and verify host."
        self._log_activity(
            user_id=user_id,
            action="indexing.indexnow_key_regenerated",
            message=f"Regenerated IndexNow verification key for '{cfg.hostname}'.",
            metadata={"config_id": cfg.id, "hostname": cfg.hostname},
        )
        self.db.commit()
        self.db.refresh(cfg)
        return self._indexnow_response(cfg)

    def download_indexnow_key_file(self, config_id: int) -> tuple[str, str]:
        cfg = self._get_provider(config_id, expected_type="indexnow")
        if not cfg.indexnow_key:
            raise ValidationAppError("Generate an IndexNow key first.")
        return f"{cfg.indexnow_key}.txt", cfg.indexnow_key

    def verify_indexnow_config(
        self, config_id: int, *, user_id: int | None = None
    ) -> HostVerificationResponse:
        cfg = self._get_provider(config_id, expected_type="indexnow")
        res = verify_host_key_file(
            self.fetcher,
            hostname=cfg.hostname or "",
            key=cfg.indexnow_key or "",
            key_location=cfg.key_location or "",
        )
        now = utc_now_naive()
        cfg.host_verification_status = res.status if res.status in {
            "verified", "failed", "mismatch"
        } else "failed"
        cfg.last_verified_at = now
        cfg.last_verification_message = (
            res.error_message
            or f"Verified IndexNow key file at {res.key_location}."
        )
        verif = IndexingHostVerification(
            provider_config_id=cfg.id,
            hostname=res.hostname,
            verification_method="indexnow_key_file",
            key_location=res.key_location,
            expected_key=cfg.indexnow_key,
            status=res.status,
            http_status=res.http_status,
            response_excerpt=res.response_excerpt,
            error_message=res.error_message,
            checked_at=now,
        )
        self.db.add(verif)
        self._log_activity(
            user_id=user_id,
            action="indexing.indexnow_verified",
            level="info" if res.status == "verified" else "warning",
            message=f"IndexNow host verification for '{res.hostname}': {res.status}.",
            metadata={"config_id": cfg.id, "status": res.status, "http_status": res.http_status},
        )
        self.db.commit()
        self.db.refresh(verif)
        return HostVerificationResponse(
            id=verif.id,
            provider_config_id=verif.provider_config_id,
            hostname=verif.hostname,
            verification_method=verif.verification_method,
            key_location=verif.key_location,
            expected_key=verif.expected_key,
            status=verif.status,
            http_status=verif.http_status,
            response_excerpt=verif.response_excerpt,
            error_message=verif.error_message,
            checked_at=ensure_utc(verif.checked_at) or now,
        )

    def delete_indexnow_config(self, config_id: int, *, user_id: int | None = None) -> None:
        cfg = self._get_provider(config_id, expected_type="indexnow")
        name = cfg.name
        self.db.delete(cfg)
        self._log_activity(
            user_id=user_id,
            action="indexing.indexnow_deleted",
            message=f"Removed IndexNow configuration '{name}'.",
            metadata={"config_id": config_id},
        )
        self.db.commit()

    def create_google_config(
        self, payload: GoogleConfigCreate, *, user_id: int | None = None
    ) -> GoogleConfigResponse:
        prop_url: str | None = None
        prop_type: str | None = None
        if payload.property_url and payload.property_url.strip():
            prop_url = normalize_gsc_property_url(payload.property_url)
            prop_type = classify_property_type(prop_url)

        enc_creds: str | None = None
        account_label: str | None = None
        source_site_id: int | None = None

        if payload.auth_mode == "website_reuse":
            if payload.source_website_id is None:
                raise ValidationAppError(
                    "Select a website with existing Search Console credentials to reuse."
                )
            site = self.db.get(Website, payload.source_website_id)
            if site is None:
                raise NotFoundError(f"Website #{payload.source_website_id} not found.")
            source_site_id = site.id
            if not prop_url and site.gsc_property_url:
                prop_url = normalize_gsc_property_url(site.gsc_property_url)
                prop_type = classify_property_type(prop_url)
        elif payload.auth_mode == "service_account":
            if payload.service_account_json and payload.service_account_json.strip():
                raw_json, email = validate_service_account_json(payload.service_account_json)
                enc_creds = encrypt_secret(raw_json, self.settings.app_encryption_key)
                account_label = email
        elif payload.auth_mode == "oauth":
            if payload.oauth_refresh_token and payload.oauth_refresh_token.strip():
                enc_creds = self.gsc.encrypt_oauth_credentials(
                    refresh_token=payload.oauth_refresh_token,
                    client_id=payload.oauth_client_id,
                    client_secret=payload.oauth_client_secret,
                    account_email=payload.oauth_account_email,
                )
                account_label = (payload.oauth_account_email or "").strip() or "Google OAuth"

        cfg = IndexingProviderConfiguration(
            provider_type="google_search_console",
            name=payload.name.strip(),
            auth_mode=payload.auth_mode,
            source_website_id=source_site_id,
            encrypted_credentials_json=enc_creds,
            account_label=account_label,
            property_url=prop_url,
            property_type=prop_type,
            available_properties_json=[],
            connection_status="not_tested",
            is_enabled=payload.is_enabled,
        )
        self.db.add(cfg)
        self.db.flush()
        self._log_activity(
            user_id=user_id,
            action="indexing.google_config_created",
            message=f"Created Google Search Console integration '{cfg.name}'.",
            metadata={"config_id": cfg.id, "auth_mode": cfg.auth_mode},
        )
        self.db.commit()
        self.db.refresh(cfg)
        return self._google_response(cfg)

    def update_google_config(
        self,
        config_id: int,
        payload: GoogleConfigUpdate,
        *,
        user_id: int | None = None,
    ) -> GoogleConfigResponse:
        cfg = self._get_provider(config_id, expected_type="google_search_console")
        reset_verified = False

        if payload.name is not None:
            cfg.name = payload.name.strip()
        if payload.auth_mode is not None and payload.auth_mode != cfg.auth_mode:
            cfg.auth_mode = payload.auth_mode
            reset_verified = True
        if payload.source_website_id is not None:
            site = self.db.get(Website, payload.source_website_id)
            if site is None:
                raise NotFoundError(f"Website #{payload.source_website_id} not found.")
            if cfg.source_website_id != site.id:
                cfg.source_website_id = site.id
                reset_verified = True
        if payload.service_account_json is not None and payload.service_account_json.strip():
            raw_json, email = validate_service_account_json(payload.service_account_json)
            cfg.encrypted_credentials_json = encrypt_secret(
                raw_json, self.settings.app_encryption_key
            )
            cfg.account_label = email
            cfg.auth_mode = "service_account"
            reset_verified = True
        if payload.oauth_refresh_token is not None and payload.oauth_refresh_token.strip():
            cfg.encrypted_credentials_json = self.gsc.encrypt_oauth_credentials(
                refresh_token=payload.oauth_refresh_token,
                client_id=payload.oauth_client_id,
                client_secret=payload.oauth_client_secret,
                account_email=payload.oauth_account_email,
            )
            cfg.account_label = (payload.oauth_account_email or "").strip() or "Google OAuth"
            cfg.auth_mode = "oauth"
            reset_verified = True
        if payload.property_url is not None:
            if payload.property_url.strip():
                norm_prop = normalize_gsc_property_url(payload.property_url)
                if norm_prop != cfg.property_url:
                    cfg.property_url = norm_prop
                    cfg.property_type = classify_property_type(norm_prop)
                    reset_verified = True
            else:
                cfg.property_url = None
                cfg.property_type = None
                reset_verified = True
        if payload.is_enabled is not None:
            cfg.is_enabled = payload.is_enabled

        if reset_verified:
            cfg.connection_status = "not_tested"
            cfg.last_verified_at = None

        self._log_activity(
            user_id=user_id,
            action="indexing.google_config_updated",
            message=f"Updated Google Search Console integration '{cfg.name}'.",
            metadata={"config_id": cfg.id, "property_url": cfg.property_url},
        )
        self.db.commit()
        self.db.refresh(cfg)
        return self._google_response(cfg)

    def upload_google_service_account(
        self, config_id: int, *, filename: str, file_bytes: bytes, user_id: int | None = None
    ) -> GoogleConfigResponse:
        cfg = self._get_provider(config_id, expected_type="google_search_console")
        if not filename.lower().endswith(".json"):
            raise ValidationAppError("Upload a Google service-account .json file.")
        raw_json, email = validate_service_account_json(file_bytes)
        cfg.encrypted_credentials_json = encrypt_secret(raw_json, self.settings.app_encryption_key)
        cfg.auth_mode = "service_account"
        cfg.account_label = email
        cfg.connection_status = "not_tested"
        cfg.last_verified_at = None
        self._log_activity(
            user_id=user_id,
            action="indexing.google_credentials_uploaded",
            message=f"Uploaded Search Console credentials for '{cfg.name}'.",
            metadata={"config_id": cfg.id},
        )
        self.db.commit()
        self.db.refresh(cfg)
        return self._google_response(cfg)

    def test_google_config(
        self, config_id: int, *, user_id: int | None = None
    ) -> GoogleConfigResponse:
        cfg = self._get_provider(config_id, expected_type="google_search_console")
        verified = self.gsc.test_and_verify_config(cfg)
        verif = IndexingHostVerification(
            provider_config_id=verified.id,
            hostname=(
                urlparse(verified.property_url or "").hostname
                or (verified.property_url or "").removeprefix("sc-domain:")
                or "search-console"
            )[:255],
            verification_method="gsc_property",
            key_location=verified.property_url,
            status="verified" if verified.connection_status == "connected" else "failed",
            response_excerpt=verified.last_verification_message,
            checked_at=utc_now_naive(),
        )
        self.db.add(verif)
        self._log_activity(
            user_id=user_id,
            action="indexing.google_config_verified",
            message=f"Verified Google Search Console integration '{verified.name}'.",
            metadata={"config_id": verified.id, "property_url": verified.property_url},
        )
        self.db.commit()
        self.db.refresh(verified)
        return self._google_response(verified)

    def delete_google_config(self, config_id: int, *, user_id: int | None = None) -> None:
        cfg = self._get_provider(config_id, expected_type="google_search_console")
        name = cfg.name
        self.db.delete(cfg)
        self._log_activity(
            user_id=user_id,
            action="indexing.google_config_deleted",
            message=f"Removed Google Search Console integration '{name}'.",
            metadata={"config_id": config_id},
        )
        self.db.commit()

    def _to_backlink_item(
        self,
        rec: BacklinkRecord,
        result: BacklinkIndexingResult | None,
        website_names: dict[int, str],
    ) -> BacklinkIndexingItem:
        res = result or ensure_result_row(self.db, rec)
        return BacklinkIndexingItem(
            id=rec.id,
            root_website_id=rec.root_website_id,
            root_website_name=website_names.get(
                rec.root_website_id, f"Website #{rec.root_website_id}"
            ),
            backlink_tier=rec.backlink_tier,
            parent_backlink_id=rec.parent_backlink_id,
            medium_id=rec.medium_id,
            medium_account_name=rec.medium_account_name,
            manual_platform_id=rec.manual_platform_id,
            duplicate_review_required=bool(rec.duplicate_review_required),
            can_edit_url=bool(
                rec.manual_platform_id is not None
                or rec.source_kind in {"manual", "medium_manual"}
            ),
            platform_key=rec.platform_key,
            referring_url=rec.referring_url,
            referring_host=rec.referring_host,
            destination_url=rec.destination_url,
            target_content_id=rec.target_content_id,
            anchor_text=rec.anchor_text,
            link_rel=rec.link_rel,
            source_kind=rec.source_kind,
            published_at=ensure_utc(rec.published_at),
            backlink_verification_status=rec.backlink_verification_status,
            http_status=rec.http_status,
            http_accessible=rec.http_accessible,
            is_indexable=res.is_indexable,
            non_indexable_reason=res.non_indexable_reason,
            google_index_status=rec.google_index_status,
            google_request_status=rec.google_request_status,
            indexnow_status=rec.indexnow_status,
            twoindex_status=res.twoindex_status or "not_submitted",
            twoindex_project_id=res.twoindex_project_id,
            twoindex_provider_status=res.twoindex_provider_status,
            twoindex_last_http_status=res.twoindex_last_http_status,
            twoindex_last_response=res.twoindex_last_response,
            twoindex_retry_after_at=ensure_utc(res.twoindex_retry_after_at),
            twoindex_submitted_at=ensure_utc(res.twoindex_submitted_at),
            last_checked_at=ensure_utc(rec.last_checked_at),
            last_submitted_at=ensure_utc(rec.last_submitted_at),
            next_scheduled_check_at=ensure_utc(rec.next_scheduled_check_at),
            google_property_url=res.google_property_url,
            gsc_verdict=res.gsc_verdict,
            gsc_coverage_state=res.gsc_coverage_state,
            gsc_indexing_state=res.gsc_indexing_state,
            gsc_robots_txt_state=res.gsc_robots_txt_state,
            gsc_page_fetch_state=res.gsc_page_fetch_state,
            gsc_google_canonical=res.gsc_google_canonical,
            gsc_user_canonical=res.gsc_user_canonical,
            gsc_last_crawl_time=ensure_utc(res.gsc_last_crawl_time),
            gsc_inspection_result_url=res.gsc_inspection_result_url,
            gsc_search_console_url=res.gsc_search_console_url,
            google_requested_at=ensure_utc(res.google_requested_at),
            indexnow_last_http_status=res.indexnow_last_http_status,
            indexnow_last_response=res.indexnow_last_response,
            fetch_method=res.fetch_method,
            login_required=bool(res.login_required),
            robots_txt_allowed=res.robots_txt_allowed,
            meta_robots=res.meta_robots,
            x_robots_tag=res.x_robots_tag,
            html_canonical_url=res.html_canonical_url,
            found_destination_url=res.found_destination_url,
            found_anchor_text=res.found_anchor_text,
            found_link_rel=res.found_link_rel,
            last_error=res.last_error,
        )

    @staticmethod
    def _job_response(job: BacklinkIndexingJob | None) -> BacklinkIndexingJobResponse | None:
        if job is None:
            return None
        return BacklinkIndexingJobResponse(
            id=job.id,
            job_uuid=job.job_uuid,
            trigger=job.trigger,
            mode="twoindex" if (job.filters_json or {}).get("mode") == "twoindex" else "standard",
            status=job.status,
            requested_count=job.requested_count,
            processed_count=job.processed_count,
            progress_count=job.progress_count,
            verified_count=job.verified_count,
            google_indexed_count=job.google_indexed_count,
            indexnow_accepted_count=job.indexnow_accepted_count,
            twoindex_accepted_count=job.twoindex_accepted_count or 0,
            skipped_count=job.skipped_count,
            failed_count=job.failed_count,
            attempt_count=job.attempt_count,
            max_attempts=job.max_attempts,
            deferred_reason=job.deferred_reason,
            error_message=job.error_message,
            started_at=ensure_utc(job.started_at),
            completed_at=ensure_utc(job.completed_at),
            created_at=ensure_utc(job.created_at),
        )

    def _active_or_latest_job(self) -> BacklinkIndexingJob | None:
        active = self.db.scalar(
            select(BacklinkIndexingJob)
            .where(BacklinkIndexingJob.status.in_(_ACTIVE_JOB_STATUSES))
            .order_by(BacklinkIndexingJob.id.desc())
            .limit(1)
        )
        if active is not None:
            return active
        return self.db.scalar(
            select(BacklinkIndexingJob).order_by(BacklinkIndexingJob.id.desc()).limit(1)
        )

    def list_backlinks(
        self,
        *,
        page: int = 1,
        page_size: int = 20,
        website_id: int | None = None,
        medium_id: int | None = None,
        platform_key: str | None = None,
        backlink_tier: str | None = None,
        google_index_status: str | None = None,
        indexnow_status: str | None = None,
        sync_first: bool = True,
    ) -> BacklinkIndexingListResponse:
        if sync_first:
            sync_backlink_bank_from_publications(self.db, website_id=website_id)
            self.recover_stale_jobs()

        scope_filters = []
        if website_id is not None:
            scope_filters.append(BacklinkRecord.root_website_id == website_id)
        if medium_id is not None:
            scope_filters.append(BacklinkRecord.medium_id == medium_id)
        if platform_key:
            scope_filters.append(BacklinkRecord.platform_key == platform_key)
        if backlink_tier:
            scope_filters.append(BacklinkRecord.backlink_tier == backlink_tier)

        scoped_pairs = self.db.execute(
            select(BacklinkRecord, BacklinkIndexingResult)
            .outerjoin(
                BacklinkIndexingResult,
                BacklinkIndexingResult.backlink_record_id == BacklinkRecord.id,
            )
            .where(*scope_filters)
        ).all()

        summary = BacklinkIndexingSummary(total_published_backlinks=len(scoped_pairs))
        for rec, res in scoped_pairs:
            if rec.google_index_status == "indexed":
                summary.google_indexed += 1
            elif rec.google_index_status in {"not_indexed", "canonical_mismatch"}:
                summary.google_not_indexed += 1
            elif rec.google_index_status == "not_verifiable":
                summary.google_not_verifiable += 1

            if rec.google_index_status in {"not_checked", "checking"} or (
                rec.backlink_verification_status == "not_checked"
            ):
                summary.pending_verification += 1

            if rec.indexnow_status == "accepted":
                summary.indexnow_accepted += 1

            if (
                rec.indexnow_status in {"failed", "rate_limited"}
                or rec.google_index_status == "inspection_failed"
                or rec.google_request_status == "failed"
                or rec.backlink_verification_status == "verification_failed"
            ):
                summary.failed_submissions += 1

            if (res and res.is_indexable is False) or rec.backlink_verification_status in {
                "removed",
                "inaccessible",
            }:
                summary.non_indexable_pages += 1

        table_filters = list(scope_filters)
        if google_index_status:
            table_filters.append(BacklinkRecord.google_index_status == google_index_status)
        if indexnow_status:
            table_filters.append(BacklinkRecord.indexnow_status == indexnow_status)

        total_items = int(
            self.db.scalar(
                select(func.count(BacklinkRecord.id)).where(*table_filters)
            )
            or 0
        )
        offset = (page - 1) * page_size
        rows = self.db.execute(
            select(BacklinkRecord, BacklinkIndexingResult)
            .outerjoin(
                BacklinkIndexingResult,
                BacklinkIndexingResult.backlink_record_id == BacklinkRecord.id,
            )
            .where(*table_filters)
            .order_by(
                func.coalesce(BacklinkRecord.published_at, BacklinkRecord.created_at).desc(),
                BacklinkRecord.id.desc(),
            )
            .offset(offset)
            .limit(page_size)
        ).all()

        website_names = {
            site.id: site.name
            for site in self.db.scalars(select(Website).order_by(Website.name.asc()))
        }
        medium_items = [
            {"id": m.id, "account_name": m.account_name}
            for m in self.db.scalars(
                select(Medium).where(Medium.is_archived.is_(False)).order_by(Medium.account_name)
            )
        ]
        platform_keys = sorted(
            {
                str(k)
                for k in self.db.scalars(select(BacklinkRecord.platform_key).distinct())
                if k
            }
        )
        filters_meta = BacklinkIndexingFiltersMeta(
            websites=[{"id": wid, "name": name} for wid, name in website_names.items()],
            mediums=medium_items,
            platforms=[
                BacklinkIndexingFilterOption(value=pk, label=pk.replace("_", " ").title())
                for pk in platform_keys
            ],
            tiers=[
                BacklinkIndexingFilterOption(value="unclassified", label="Unclassified"),
                BacklinkIndexingFilterOption(value="tier_1", label="Tier 1"),
                BacklinkIndexingFilterOption(value="tier_2", label="Tier 2"),
                BacklinkIndexingFilterOption(value="tier_3", label="Tier 3"),
            ],
        )

        total_pages = (total_items + page_size - 1) // page_size if total_items else 0
        return BacklinkIndexingListResponse(
            items=[self._to_backlink_item(rec, res, website_names) for rec, res in rows],
            meta=PaginationMeta(
                page=page,
                page_size=page_size,
                total_items=total_items,
                total_pages=total_pages,
            ),
            summary=summary,
            filters=filters_meta,
            active_job=self._job_response(self._active_or_latest_job()),
            twoindex_available=self.twoindex.configuration().ready,
        )

    def get_backlink_detail(self, backlink_id: int) -> BacklinkIndexingDetailResponse:
        rec = self.db.get(BacklinkRecord, backlink_id)
        if rec is None:
            raise NotFoundError(f"Backlink #{backlink_id} not found.")
        res = ensure_result_row(self.db, rec)
        site = self.db.get(Website, rec.root_website_id)
        history = list(
            self.db.scalars(
                select(IndexingSubmissionHistory)
                .where(IndexingSubmissionHistory.backlink_record_id == backlink_id)
                .order_by(IndexingSubmissionHistory.id.desc())
                .limit(50)
            )
        )
        website_label = site.name if site else f"Website #{rec.root_website_id}"
        item = self._to_backlink_item(rec, res, {rec.root_website_id: website_label})
        return BacklinkIndexingDetailResponse(
            item=item,
            history=[
                IndexingSubmissionHistoryItem(
                    id=h.id,
                    job_id=h.job_id,
                    backlink_record_id=h.backlink_record_id,
                    provider=h.provider,
                    action=h.action,
                    url=h.url,
                    host=h.host,
                    outcome=h.outcome,
                    http_status=h.http_status,
                    retry_after_seconds=h.retry_after_seconds,
                    request_payload_json=h.request_payload_json,
                    response_payload_json=h.response_payload_json,
                    error_message=h.error_message,
                    created_at=ensure_utc(h.created_at) or utc_now_naive(),
                )
                for h in history
            ],
        )

    def list_website_backlink_bank(
        self,
        website_id: int,
        *,
        page: int = 1,
        page_size: int = 20,
        backlink_tier: str | None = None,
    ) -> BacklinkBankListResponse:
        site = self.db.get(Website, website_id)
        if site is None:
            raise NotFoundError(f"Website #{website_id} not found.")
        res = self.list_backlinks(
            page=page,
            page_size=page_size,
            website_id=website_id,
            backlink_tier=backlink_tier,
            sync_first=True,
        )
        return BacklinkBankListResponse(items=res.items, meta=res.meta)

    def create_website_backlink(
        self, website_id: int, payload: BacklinkBankCreateRequest
    ) -> BacklinkIndexingItem:
        rec = create_or_update_manual_backlink(
            self.db,
            website_id=website_id,
            referring_url=payload.referring_url or "",
            destination_url=payload.destination_url,
            target_content_id=payload.target_content_id,
            anchor_text=payload.anchor_text,
            backlink_tier=payload.backlink_tier,
            medium_id=payload.medium_id,
            parent_backlink_id=payload.parent_backlink_id,
            platform_key=payload.platform_key,
        )
        site = self.db.get(Website, website_id)
        res = ensure_result_row(self.db, rec)
        return self._to_backlink_item(
            rec, res, {website_id: site.name if site else f"Website #{website_id}"}
        )

    def create_medium_backlink(
        self, medium_id: int, payload: MediumBacklinkCreateRequest
    ) -> BacklinkIndexingItem:
        rec = create_or_update_manual_backlink(
            self.db,
            website_id=payload.website_id,
            referring_url=payload.referring_url or "",
            medium_id=medium_id,
            require_manual_medium=True,
        )
        site = self.db.get(Website, payload.website_id)
        res = ensure_result_row(self.db, rec)
        return self._to_backlink_item(
            rec,
            res,
            {payload.website_id: site.name if site else f"Website #{payload.website_id}"},
        )

    def get_medium_backlink_availability(
        self, medium_id: int
    ) -> MediumBacklinkAvailabilityResponse:
        med = self.db.get(Medium, medium_id)
        if med is None:
            raise NotFoundError(f"Medium #{medium_id} not found.")
        mplat = self.db.get(MediumPlatform, med.platform_id)
        if mplat is None:
            raise NotFoundError(f"Platform #{med.platform_id} not found.")
        existing_backlinks: list[ExistingManualPlatformBacklink] = []
        registered_website_ids: list[int] = []
        if mplat.category == "manual":
            rows = list(
                self.db.scalars(
                    select(BacklinkRecord)
                    .where(BacklinkRecord.manual_platform_id == mplat.id)
                    .order_by(BacklinkRecord.root_website_id.asc(), BacklinkRecord.id.asc())
                )
            )
            seen_sites: set[int] = set()
            for row in rows:
                existing_backlinks.append(
                    ExistingManualPlatformBacklink(
                        backlink_id=row.id,
                        website_id=row.root_website_id,
                        referring_url=row.referring_url,
                        duplicate_review_required=bool(row.duplicate_review_required),
                    )
                )
                if row.root_website_id not in seen_sites:
                    seen_sites.add(row.root_website_id)
                    registered_website_ids.append(row.root_website_id)
        return MediumBacklinkAvailabilityResponse(
            medium_id=med.id,
            platform_id=mplat.id,
            platform_key=mplat.key,
            platform_name=mplat.name,
            category=mplat.category,
            registered_website_ids=registered_website_ids,
            existing_backlinks=existing_backlinks,
        )

    def update_backlink_url(
        self, backlink_id: int, payload: BacklinkUrlUpdateRequest
    ) -> BacklinkIndexingItem:
        rec = update_manual_backlink_url(
            self.db,
            backlink_id=backlink_id,
            referring_url=payload.referring_url or "",
        )
        site = self.db.get(Website, rec.root_website_id)
        res = ensure_result_row(self.db, rec)
        return self._to_backlink_item(
            rec,
            res,
            {rec.root_website_id: site.name if site else f"Website #{rec.root_website_id}"},
        )

    def _active_in_flight_backlink_ids(self) -> tuple[set[int], set[str]]:
        active_jobs = list(
            self.db.scalars(
                select(BacklinkIndexingJob).where(
                    BacklinkIndexingJob.status.in_(_ACTIVE_JOB_STATUSES)
                )
            )
        )
        ids: set[int] = set()
        for job in active_jobs:
            if (job.filters_json or {}).get("mode") == "twoindex":
                continue
            for item_id in job.backlink_ids_json or []:
                if isinstance(item_id, int):
                    ids.add(item_id)
        hashes: set[str] = set()
        if ids:
            hashes = set(
                self.db.scalars(
                    select(BacklinkRecord.referring_url_hash).where(BacklinkRecord.id.in_(ids))
                )
            )
        return ids, hashes

    def select_eligible_backlinks(
        self,
        payload: RunBacklinkIndexingRequest,
        *,
        limit: int | None = None,
        due_rechecks_only: bool = False,
        only_unverified: bool = False,
        only_indexnow_eligible: bool = False,
        only_google_authorized: bool = False,
    ) -> list[BacklinkRecord]:
        general = self.get_general_settings()
        target_limit = max(1, min(200, int(limit or general.max_urls_per_run)))
        active_ids, active_hashes = self._active_in_flight_backlink_ids()
        now = utc_now_naive()
        cooldown_cutoff = now - timedelta(hours=min(24, general.recheck_frequency_hours))

        filters = []
        if payload.website_id is not None:
            filters.append(BacklinkRecord.root_website_id == payload.website_id)
        if payload.medium_id is not None:
            filters.append(BacklinkRecord.medium_id == payload.medium_id)
        if payload.platform_key:
            filters.append(BacklinkRecord.platform_key == payload.platform_key)
        if payload.backlink_tier:
            filters.append(BacklinkRecord.backlink_tier == payload.backlink_tier)
        if payload.google_index_status:
            filters.append(BacklinkRecord.google_index_status == payload.google_index_status)
        if payload.indexnow_status:
            filters.append(BacklinkRecord.indexnow_status == payload.indexnow_status)

        if general.skip_already_indexed:
            filters.append(BacklinkRecord.google_index_status != "indexed")

        if only_unverified:
            filters.append(BacklinkRecord.backlink_verification_status != "verified")

        if due_rechecks_only:
            filters.append(
                or_(
                    BacklinkRecord.next_scheduled_check_at.is_(None),
                    BacklinkRecord.next_scheduled_check_at <= now,
                )
            )
        else:
            filters.append(
                or_(
                    BacklinkRecord.last_checked_at.is_(None),
                    BacklinkRecord.last_checked_at <= cooldown_cutoff,
                    BacklinkRecord.next_scheduled_check_at <= now,
                )
            )

        rows = list(
            self.db.scalars(
                select(BacklinkRecord)
                .where(*filters)
                .order_by(
                    BacklinkRecord.last_checked_at.is_not(None).asc(),
                    func.coalesce(BacklinkRecord.last_checked_at, BacklinkRecord.created_at).asc(),
                    BacklinkRecord.id.asc(),
                )
            )
        )

        selected: list[BacklinkRecord] = []
        seen_hashes: set[str] = set(active_hashes)
        verified_inow_hosts = self._verified_indexnow_hosts()
        for row in rows:
            if row.id in active_ids or row.referring_url_hash in seen_hashes:
                continue
            if only_indexnow_eligible and row.referring_host not in verified_inow_hosts:
                continue
            if (
                only_google_authorized
                and self.gsc.match_property_for_url(row.referring_url) is None
            ):
                continue
            seen_hashes.add(row.referring_url_hash)
            selected.append(row)
            if len(selected) >= target_limit:
                break
        return selected

    def _verified_indexnow_hosts(self) -> dict[str, IndexingProviderConfiguration]:
        rows = list(
            self.db.scalars(
                select(IndexingProviderConfiguration)
                .where(
                    IndexingProviderConfiguration.provider_type == "indexnow",
                    IndexingProviderConfiguration.is_enabled.is_(True),
                    IndexingProviderConfiguration.host_verification_status == "verified",
                )
                .order_by(IndexingProviderConfiguration.id.asc())
            )
        )
        return {(row.hostname or "").strip().lower(): row for row in rows if row.hostname}

    def start_run(
        self,
        payload: RunBacklinkIndexingRequest | None = None,
        *,
        trigger: str = "manual",
        limit: int | None = None,
        due_rechecks_only: bool = False,
        only_unverified: bool = False,
        only_indexnow_eligible: bool = False,
        only_google_authorized: bool = False,
        execute_inline: bool = False,
        filters_override: dict[str, Any] | None = None,
        user_id: int | None = None,
    ) -> BacklinkIndexingJobResponse:
        req = payload or RunBacklinkIndexingRequest()
        if req.mode == "twoindex":
            if trigger != "manual":
                raise ConflictError("2index submissions require a manual Backlink Indexing run.")
            self.twoindex.require_project()
        sync_backlink_bank_from_publications(self.db, website_id=req.website_id)
        self.recover_stale_jobs()

        if req.mode == "twoindex":
            return self._start_twoindex_run(req, user_id=user_id, execute_inline=execute_inline)

        eligible = self.select_eligible_backlinks(
            req,
            limit=limit,
            due_rechecks_only=due_rechecks_only,
            only_unverified=only_unverified,
            only_indexnow_eligible=only_indexnow_eligible,
            only_google_authorized=only_google_authorized,
        )
        general = self.get_general_settings()
        if not eligible:
            empty_job = BacklinkIndexingJob(
                job_uuid=f"blidx-{uuid.uuid4().hex[:16]}",
                trigger=trigger,
                website_id=req.website_id,
                medium_id=req.medium_id,
                filters_json=filters_override or req.model_dump(exclude_none=True),
                status="completed",
                requested_count=0,
                max_attempts=general.retry_limit,
                backlink_ids_json=[],
                available_at=utc_now_naive(),
                started_at=utc_now_naive(),
                completed_at=utc_now_naive(),
            )
            self.db.add(empty_job)
            self.db.commit()
            self.db.refresh(empty_job)
            return self._job_response(empty_job)  # type: ignore[return-value]

        for row in eligible:
            if row.google_index_status == "not_checked":
                row.google_index_status = "checking"
                ensure_result_row(self.db, row).google_index_status = "checking"

        job = BacklinkIndexingJob(
            job_uuid=f"blidx-{uuid.uuid4().hex[:16]}",
            trigger=trigger,
            website_id=req.website_id,
            medium_id=req.medium_id,
            filters_json=filters_override or req.model_dump(exclude_none=True),
            status="queued",
            requested_count=len(eligible),
            max_attempts=max(1, general.retry_limit),
            backlink_ids_json=[row.id for row in eligible],
            available_at=utc_now_naive(),
        )
        self.db.add(job)
        self._log_activity(
            user_id=user_id,
            action="indexing.backlink_run_queued",
            message=f"Queued backlink indexing job for {len(eligible)} URL(s).",
            metadata={"requested_count": len(eligible), "trigger": trigger},
        )
        self.db.commit()
        self.db.refresh(job)

        if execute_inline:
            done = self.execute_job(job.id)
            return self._job_response(done)  # type: ignore[return-value]

        if self.dispatcher is not None:
            self.dispatcher(job.id)
        else:
            self._spawn_worker(job.id)
        return self._job_response(job)  # type: ignore[return-value]

    def _start_twoindex_run(
        self, request: RunBacklinkIndexingRequest, *, user_id: int | None, execute_inline: bool,
    ) -> BacklinkIndexingJobResponse:
        project_id = self.twoindex.require_project(lock=True)
        if self.twoindex.repo.active_job() is not None:
            raise ConflictError("A 2index submission run is already active.")
        settings = self.get_general_settings()
        now = utc_now_naive()
        _, busy_hashes = self._active_in_flight_backlink_ids()
        records = self.twoindex.repo.backlinks(
            request, project_id=project_id, limit=settings.max_urls_per_run, now=now,
            skip_already_indexed=settings.skip_already_indexed, busy_hashes=busy_hashes,
        )
        job = BacklinkIndexingJob(
            job_uuid=f"blidx-{uuid.uuid4().hex[:16]}",
            trigger="manual", website_id=request.website_id, medium_id=request.medium_id,
            filters_json={
                **request.model_dump(exclude_none=True), "twoindex_project_id": project_id,
            },
            status="queued" if records else "completed",
            requested_count=len(records), backlink_ids_json=[record.id for record in records],
            max_attempts=max(1, settings.retry_limit), available_at=now,
            started_at=now if not records else None, completed_at=now if not records else None,
        )
        self.db.add(job)
        if records:
            self._log_activity(
                user_id=user_id, action="indexing.twoindex_run_queued",
                message=f"Queued 2index submission for {len(records)} backlink URL(s).",
                metadata={"requested_count": len(records), "project_id": project_id},
            )
        self.db.commit()
        self.db.refresh(job)
        if records:
            if execute_inline:
                job = self.execute_job(job.id)
            elif self.dispatcher is not None:
                self.dispatcher(job.id)
            else:
                self._spawn_worker(job.id)
        response = self._job_response(job)
        assert response is not None
        return response

    def _spawn_worker(self, job_id: int) -> None:
        log_file = None
        with contextlib.suppress(OSError):
            log_dir = self.settings.resolved_storage_root / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            log_file = (log_dir / "backlink-indexing-worker.log").open("ab")
        try:
            subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "app.cli",
                    "run-backlink-indexing-job",
                    "--job-id",
                    str(job_id),
                ],
                cwd=str(BACKEND_ROOT),
                stdout=log_file if log_file is not None else subprocess.DEVNULL,
                stderr=log_file if log_file is not None else subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            job = self.db.get(BacklinkIndexingJob, job_id)
            if job is not None:
                job.status = "failed"
                job.error_message = f"Worker launch failed: {exc}"[:480]
                if (job.filters_json or {}).get("mode") != "twoindex":
                    self._restore_checking_statuses(job)
                self.db.commit()
        finally:
            if log_file is not None:
                with contextlib.suppress(OSError):
                    log_file.close()

    def _restore_checking_statuses(self, job: BacklinkIndexingJob) -> None:
        for bid in job.backlink_ids_json or []:
            rec = self.db.get(BacklinkRecord, bid)
            if rec is not None and rec.google_index_status == "checking":
                rec.google_index_status = "not_checked"
                res = ensure_result_row(self.db, rec)
                res.google_index_status = "not_checked"

    def get_job(self, job_id: int) -> BacklinkIndexingJobResponse:
        self.recover_stale_jobs()
        job = self.db.get(BacklinkIndexingJob, job_id)
        if job is None:
            raise NotFoundError(f"Backlink indexing job #{job_id} not found.")
        return self._job_response(job)  # type: ignore[return-value]

    def cancel_job(self, job_id: int) -> BacklinkIndexingJobResponse:
        job = self.db.get(BacklinkIndexingJob, job_id, with_for_update=True, populate_existing=True)
        if job is None:
            raise NotFoundError(f"Backlink indexing job #{job_id} not found.")
        if job.status in {"completed", "failed", "cancelled"}:
            return self._job_response(job)  # type: ignore[return-value]
        twoindex = (job.filters_json or {}).get("mode") == "twoindex"
        if twoindex and job.status == "processing":
            raise ConflictError("A 2index run is processing. Wait for the current run to finish.")
        job.status = "cancelled"
        job.completed_at = utc_now_naive()
        if not twoindex:
            self._restore_checking_statuses(job)
        self.db.commit()
        self.db.refresh(job)
        return self._job_response(job)  # type: ignore[return-value]

    def retry_job(
        self, job_id: int, *, execute_inline: bool = False
    ) -> BacklinkIndexingJobResponse:
        job = self.db.get(BacklinkIndexingJob, job_id)
        if job is None:
            raise NotFoundError(f"Backlink indexing job #{job_id} not found.")
        twoindex = (job.filters_json or {}).get("mode") == "twoindex"
        if twoindex:
            project_id = self.twoindex.require_project(lock=True)
            if (job.filters_json or {}).get("twoindex_project_id") != project_id:
                raise ConflictError("The configured 2index project changed. Start a new run.")
            active = self.twoindex.repo.active_job()
            if active is not None and active.id != job.id:
                raise ConflictError("A 2index submission run is already active.")
        job = self.db.get(BacklinkIndexingJob, job_id, with_for_update=True, populate_existing=True)
        if job is None:
            raise NotFoundError(f"Backlink indexing job #{job_id} not found.")
        if job.status not in {"failed", "deferred", "cancelled"}:
            raise ConflictError("Only failed, deferred, or cancelled jobs can be retried.")
        if twoindex and job.status == "deferred" and job.available_at > utc_now_naive():
            raise ConflictError("Wait until 2index is ready for another request.")
        job.status = "queued"
        job.deferred_reason = None
        job.error_message = None
        job.available_at = utc_now_naive()
        job.completed_at = None
        self.db.commit()
        if execute_inline:
            return self._job_response(self.execute_job(job.id))  # type: ignore[return-value]
        if self.dispatcher is not None:
            self.dispatcher(job.id)
        else:
            self._spawn_worker(job.id)
        self.db.refresh(job)
        return self._job_response(job)  # type: ignore[return-value]

    def recover_stale_jobs(self) -> list[BacklinkIndexingJob]:
        now = utc_now_naive()
        cutoff = now - timedelta(minutes=self.STALE_TIMEOUT_MINUTES)
        stale = list(
            self.db.scalars(
                select(BacklinkIndexingJob).where(
                    BacklinkIndexingJob.status == "processing",
                    or_(
                        BacklinkIndexingJob.heartbeat_at < cutoff,
                        (
                            BacklinkIndexingJob.heartbeat_at.is_(None)
                            & (BacklinkIndexingJob.started_at < cutoff)
                        ),
                    ),
                )
            )
        )
        for job in stale:
            job.status = "deferred"
            job.deferred_reason = (
                f"Recovered stale worker after {self.STALE_TIMEOUT_MINUTES} minutes."
            )
            job.available_at = now
            job.heartbeat_at = now
        if stale:
            self.db.commit()
        return stale

    def _remaining_daily_google_budget(self, requests_per_day: int) -> int:
        tz = ZoneInfo(self.settings.app_timezone)
        now_local = utc_now_naive().replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
        day_start_naive = (
            now_local.replace(hour=0, minute=0, second=0, microsecond=0)
            .astimezone(ZoneInfo("UTC"))
            .replace(tzinfo=None)
        )
        used = int(
            self.db.scalar(
                select(func.count(IndexingSubmissionHistory.id)).where(
                    IndexingSubmissionHistory.provider == "google_inspection",
                    IndexingSubmissionHistory.created_at >= day_start_naive,
                    IndexingSubmissionHistory.outcome != "skipped",
                )
            )
            or 0
        )
        return max(0, requests_per_day - used)

    @staticmethod
    def _next_recheck_at(
        *,
        google_index_status: str,
        check_count: int,
        monitoring_expires_at: Any,
        recheck_frequency_hours: int,
        now: Any,
    ) -> Any:
        if google_index_status == "indexed":
            return None
        if monitoring_expires_at is not None and now >= monitoring_expires_at:
            return None
        idx = min(max(0, check_count - 1), len(_MONITORING_HOURS_SCHEDULE) - 1)
        hours = (
            _MONITORING_HOURS_SCHEDULE[idx]
            if check_count <= len(_MONITORING_HOURS_SCHEDULE)
            else recheck_frequency_hours
        )
        candidate = now + timedelta(hours=hours)
        if monitoring_expires_at is not None and candidate > monitoring_expires_at:
            return monitoring_expires_at
        return candidate

    def execute_job(self, job_id: int) -> BacklinkIndexingJob:
        self.recover_stale_jobs()
        job = self.db.get(
            BacklinkIndexingJob, job_id, with_for_update=True, populate_existing=True
        )
        if job is None:
            raise NotFoundError(f"Backlink indexing job #{job_id} not found.")
        if job.status not in {"queued", "deferred"}:
            return job
        if job.status == "deferred" and job.available_at > utc_now_naive():
            return job

        guardian = self.health_service.get_system_resources()
        if guardian.guardian_status == "critical":
            job.status = "deferred"
            job.deferred_reason = "Resource Guardian critical pressure."
            job.available_at = utc_now_naive() + timedelta(minutes=2)
            self.db.commit()
            return job

        job.status = "processing"
        job.attempt_count += 1
        job.started_at = job.started_at or utc_now_naive()
        job.heartbeat_at = utc_now_naive()
        self.db.commit()

        general = self.get_general_settings()
        filters = dict(job.filters_json or {})
        run_mode = str(filters.get("mode") or "full")
        if run_mode == "twoindex":
            return self.twoindex.execute(
                job.id, job.attempt_count, skip_already_indexed=general.skip_already_indexed,
            )
        skip_google = run_mode in {"verify_only", "indexnow_only"}
        skip_indexnow = run_mode in {"verify_only", "google_only"}

        all_indexnow_configs = list(
            self.db.scalars(
                select(IndexingProviderConfiguration).where(
                    IndexingProviderConfiguration.provider_type == "indexnow"
                )
            )
        )
        verified_inow_by_host = {
            (c.hostname or "").lower(): c
            for c in all_indexnow_configs
            if c.is_enabled and c.host_verification_status == "verified" and c.hostname
        }
        any_inow_by_host = {
            (c.hostname or "").lower(): c for c in all_indexnow_configs if c.hostname
        }

        pending_ids = list(job.backlink_ids_json or [])[job.progress_count :]
        pending_records = [
            rec for bid in pending_ids if (rec := self.db.get(BacklinkRecord, bid)) is not None
        ]

        pending_website_ids = {rec.root_website_id for rec in pending_records}
        website_domains: dict[int, str] = {}
        site_backlink_rows: dict[int, list[tuple[int, str, str, str]]] = {}
        if pending_website_ids:
            website_domains = {
                site.id: site.domain
                for site in self.db.scalars(
                    select(Website).where(Website.id.in_(pending_website_ids))
                )
                if site.domain
            }
            for row_id, site_id, ref_url, ref_hash, tier in self.db.execute(
                select(
                    BacklinkRecord.id,
                    BacklinkRecord.root_website_id,
                    BacklinkRecord.referring_url,
                    BacklinkRecord.referring_url_hash,
                    BacklinkRecord.backlink_tier,
                ).where(BacklinkRecord.root_website_id.in_(pending_website_ids))
            ).all():
                site_backlink_rows.setdefault(site_id, []).append(
                    (row_id, ref_url, ref_hash, tier)
                )

        def _known_targets_for(rec: BacklinkRecord) -> dict[str, tuple[int, str]]:
            if rec.destination_url:
                return {}
            targets: dict[str, tuple[int, str]] = {}
            for other_id, other_url, other_hash, other_tier in site_backlink_rows.get(
                rec.root_website_id, ()
            ):
                if other_id == rec.id or other_hash == rec.referring_url_hash:
                    continue
                exact_u, base_u = _comparable_destination(other_url)
                if exact_u and exact_u not in targets:
                    targets[exact_u] = (other_id, other_tier)
                if base_u and base_u not in targets:
                    targets[base_u] = (other_id, other_tier)
            return targets

        # Pre-run thread-safe HTTP technical inspections up to background_concurrency
        tech_by_id: dict[int, TechnicalInspectionResult] = {}
        workers = max(1, min(5, int(general.background_concurrency)))
        if workers > 1 and len(pending_records) > 1 and self.fetcher.transport is None:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {
                    rec.id: pool.submit(
                        inspect_backlink_url,
                        url=rec.referring_url,
                        destination_url=rec.destination_url,
                        settings=self.settings,
                        fetcher=SafeHttpFetcher(settings=self.settings),
                        platform_key=rec.platform_key,
                        root_website_domain=website_domains.get(rec.root_website_id),
                        known_backlink_targets=_known_targets_for(rec),
                    )
                    for rec in pending_records
                }
                for bid, fut in futures.items():
                    tech_by_id[bid] = fut.result()
        else:
            for rec in pending_records:
                tech_by_id[rec.id] = inspect_backlink_url(
                    url=rec.referring_url,
                    destination_url=rec.destination_url,
                    settings=self.settings,
                    fetcher=self.fetcher,
                    platform_key=rec.platform_key,
                    root_website_domain=website_domains.get(rec.root_website_id),
                    known_backlink_targets=_known_targets_for(rec),
                )

        remaining_google = self._remaining_daily_google_budget(general.requests_per_day)
        indexnow_batches: dict[int, list[tuple[BacklinkRecord, BacklinkIndexingResult, str]]] = {}

        for rec in pending_records:
            now = utc_now_naive()
            job.heartbeat_at = now
            res = ensure_result_row(self.db, rec)
            if res.monitoring_started_at is None:
                res.monitoring_started_at = now
                res.monitoring_expires_at = now + timedelta(days=general.max_monitoring_days)

            tech = tech_by_id[rec.id]
            res.http_status = tech.http_status
            res.final_url = tech.final_url
            res.redirect_chain_json = tech.redirect_chain
            res.http_accessible = tech.http_accessible
            res.login_required = tech.login_required
            res.robots_txt_allowed = tech.robots_txt_allowed
            res.meta_robots = tech.meta_robots
            res.x_robots_tag = tech.x_robots_tag
            res.html_canonical_url = tech.html_canonical_url
            res.is_indexable = tech.is_indexable
            res.non_indexable_reason = tech.non_indexable_reason
            res.backlink_found = tech.backlink_found
            res.found_destination_url = tech.found_destination_url
            res.found_anchor_text = tech.found_anchor_text
            res.found_link_rel = tech.found_link_rel
            res.backlink_verification_status = tech.backlink_verification_status
            res.fetch_method = tech.fetch_method
            res.content_fingerprint = tech.content_fingerprint
            res.check_count += 1
            res.last_checked_at = now
            res.last_error = tech.error_message

            # Populate missing metadata discovered during verification without overwriting existing
            # explicit or historical tier/parent/destination records.
            if tech.backlink_found is True:
                if not rec.destination_url and tech.found_destination_url:
                    rec.destination_url = tech.found_destination_url
                if not rec.anchor_text and tech.found_anchor_text:
                    rec.anchor_text = tech.found_anchor_text[:255]
                if not rec.link_rel and tech.found_link_rel:
                    rec.link_rel = tech.found_link_rel[:100]
                if (
                    rec.parent_backlink_id is None
                    and tech.matched_parent_backlink_id is not None
                    and tech.matched_parent_backlink_id != rec.id
                ):
                    rec.parent_backlink_id = tech.matched_parent_backlink_id
                if rec.backlink_tier == "unclassified" and tech.inferred_backlink_tier in {
                    "tier_1",
                    "tier_2",
                    "tier_3",
                }:
                    rec.backlink_tier = tech.inferred_backlink_tier

            if tech.backlink_verification_status == "verified":
                job.verified_count += 1
            elif (
                tech.backlink_verification_status in {"verification_failed", "removed"}
                and tech.error_message
            ):
                job.failed_count += 1

            self.db.add(
                IndexingSubmissionHistory(
                    job_id=job.id,
                    backlink_record_id=rec.id,
                    provider="technical",
                    action="technical_check",
                    url=rec.referring_url,
                    host=rec.referring_host,
                    outcome=tech.backlink_verification_status,
                    http_status=tech.http_status,
                    response_payload_json={
                        "http_accessible": tech.http_accessible,
                        "is_indexable": tech.is_indexable,
                        "non_indexable_reason": tech.non_indexable_reason,
                        "fetch_method": tech.fetch_method,
                    },
                    error_message=tech.error_message,
                )
            )

            # Determine IndexNow eligibility without submitting unverified/third-party hosts
            if not skip_indexnow:
                host_key = rec.referring_host.lower()
                verified_cfg = verified_inow_by_host.get(host_key)
                if verified_cfg is not None:
                    res.indexnow_config_id = verified_cfg.id
                    if not tech.http_accessible or not tech.is_indexable:
                        if res.indexnow_status not in {"accepted", "rate_limited"}:
                            res.indexnow_status = "unsupported"
                    elif (
                        res.indexnow_retry_after_at is not None
                        and res.indexnow_retry_after_at > now
                    ):
                        res.indexnow_status = "rate_limited"
                    elif (
                        tech.content_fingerprint
                        and res.indexnow_last_submitted_hash == tech.content_fingerprint
                        and res.indexnow_status == "accepted"
                    ):
                        # Already submitted & materially unchanged: do not re-submit
                        pass
                    else:
                        res.indexnow_status = "queued"
                        indexnow_batches.setdefault(verified_cfg.id, []).append(
                            (rec, res, tech.content_fingerprint or "")
                        )
                elif host_key in any_inow_by_host:
                    res.indexnow_status = "key_verification_pending"
                elif host_key in _THIRD_PARTY_UNSUPPORTED_HOSTS or all_indexnow_configs:
                    res.indexnow_status = "unsupported"
                else:
                    res.indexnow_status = "not_configured"

            # Determine Google Search Console URL Inspection eligibility
            if not skip_google:
                if general.skip_already_indexed and rec.google_index_status == "indexed":
                    job.skipped_count += 1
                else:
                    matched_prop = self.gsc.match_property_for_url(rec.referring_url)
                    if matched_prop is None:
                        res.google_index_status = "not_verifiable"
                        res.google_request_status = "unsupported"
                        res.google_property_config_id = None
                        res.google_property_url = None
                    elif remaining_google <= 0:
                        job.status = "deferred"
                        job.deferred_reason = "Daily Google inspection request quota reached."
                        job.available_at = now + timedelta(hours=1)
                        self._sync_record_from_result(rec, res)
                        self.db.commit()
                        return job
                    else:
                        remaining_google -= 1
                        outcome = self.gsc.inspect_url(matched_prop, rec.referring_url)
                        if outcome.transient and outcome.retry_after_seconds:
                            res.google_index_status = "inspection_failed"
                            res.last_error = outcome.error_message
                            self._sync_record_from_result(rec, res)
                            job.status = "deferred"
                            job.deferred_reason = outcome.error_message or "Google rate limit hit."
                            job.available_at = now + timedelta(
                                seconds=outcome.retry_after_seconds
                            )
                            self.db.add(
                                IndexingSubmissionHistory(
                                    job_id=job.id,
                                    backlink_record_id=rec.id,
                                    provider="google_inspection",
                                    action="url_inspect",
                                    url=rec.referring_url,
                                    host=rec.referring_host,
                                    outcome="rate_limited",
                                    retry_after_seconds=outcome.retry_after_seconds,
                                    error_message=outcome.error_message,
                                )
                            )
                            self.db.commit()
                            return job

                        res.google_property_config_id = matched_prop.config_id
                        res.google_property_url = matched_prop.property_url
                        res.google_index_status = outcome.google_index_status
                        res.gsc_verdict = outcome.verdict
                        res.gsc_coverage_state = outcome.coverage_state
                        res.gsc_indexing_state = outcome.indexing_state
                        res.gsc_robots_txt_state = outcome.robots_txt_state
                        res.gsc_page_fetch_state = outcome.page_fetch_state
                        res.gsc_google_canonical = outcome.google_canonical
                        res.gsc_user_canonical = outcome.user_canonical
                        res.gsc_last_crawl_time = outcome.last_crawl_time
                        res.gsc_inspection_result_url = outcome.inspection_result_url
                        res.gsc_search_console_url = outcome.search_console_url
                        res.gsc_raw_json = outcome.raw_json
                        res.gsc_inspected_at = now

                        if outcome.google_index_status == "indexed":
                            job.google_indexed_count += 1
                            if res.google_request_status == "ready_to_request":
                                res.google_request_status = "not_requested"
                        elif outcome.google_index_status == "inspection_failed":
                            res.last_error = outcome.error_message
                            if res.google_request_status == "not_requested":
                                res.google_request_status = "failed"
                            job.failed_count += 1
                        else:
                            if not tech.is_indexable or not tech.http_accessible:
                                res.google_request_status = "unsupported"
                            elif res.google_request_status != "requested":
                                res.google_request_status = "ready_to_request"

                        self.db.add(
                            IndexingSubmissionHistory(
                                job_id=job.id,
                                backlink_record_id=rec.id,
                                provider="google_inspection",
                                action="url_inspect",
                                url=rec.referring_url,
                                host=rec.referring_host,
                                outcome=outcome.google_index_status,
                                response_payload_json={
                                    "property_url": matched_prop.property_url,
                                    "verdict": outcome.verdict,
                                    "coverageState": outcome.coverage_state,
                                    "googleCanonical": outcome.google_canonical,
                                },
                                error_message=outcome.error_message,
                            )
                        )

            res.next_scheduled_check_at = self._next_recheck_at(
                google_index_status=res.google_index_status,
                check_count=res.check_count,
                monitoring_expires_at=res.monitoring_expires_at,
                recheck_frequency_hours=general.recheck_frequency_hours,
                now=now,
            )
            self._sync_record_from_result(rec, res)
            job.progress_count += 1
            job.processed_count += 1
            self.db.commit()

        # Submit host-scoped IndexNow batches after inspecting eligibility
        for cfg_id, items in indexnow_batches.items():
            cfg = self.db.get(IndexingProviderConfiguration, cfg_id)
            if cfg is None or not cfg.is_enabled or cfg.host_verification_status != "verified":
                continue
            url_list = [rec.referring_url for rec, _, _ in items]
            batch_res = submit_indexnow_batch(
                api_endpoint=cfg.api_endpoint or INDEXNOW_DEFAULT_ENDPOINT,
                host=cfg.hostname or "",
                key=cfg.indexnow_key or "",
                key_location=cfg.key_location or "",
                url_list=url_list,
                transport=self.indexnow_transport,
            )
            submitted_at = utc_now_naive()
            for rec, res, fp in items:
                res.indexnow_status = batch_res.status
                res.indexnow_last_http_status = batch_res.http_status
                res.indexnow_last_response = batch_res.message[:480]
                res.last_submitted_at = submitted_at
                if batch_res.status == "accepted":
                    res.indexnow_last_submitted_hash = fp or res.content_fingerprint
                    res.indexnow_retry_after_at = None
                    job.indexnow_accepted_count += 1
                elif batch_res.status == "rate_limited" and batch_res.retry_after_seconds:
                    res.indexnow_retry_after_at = submitted_at + timedelta(
                        seconds=batch_res.retry_after_seconds
                    )
                elif batch_res.status == "failed":
                    job.failed_count += 1
                self._sync_record_from_result(rec, res)
                self.db.add(
                    IndexingSubmissionHistory(
                        job_id=job.id,
                        backlink_record_id=rec.id,
                        provider="indexnow",
                        action="submit_batch",
                        url=rec.referring_url,
                        host=cfg.hostname,
                        outcome=batch_res.status,
                        http_status=batch_res.http_status,
                        retry_after_seconds=batch_res.retry_after_seconds,
                        request_payload_json={
                            "host": cfg.hostname,
                            "keyLocation": cfg.key_location,
                            "urlCount": len(url_list),
                        },
                        response_payload_json=(
                            batch_res.response_body
                            if isinstance(batch_res.response_body, dict)
                            else {"message": batch_res.message}
                        ),
                        error_message=None if batch_res.status == "accepted" else batch_res.message,
                    )
                )
            self.db.commit()

        job.status = "completed"
        job.completed_at = utc_now_naive()
        self.db.commit()
        self.db.refresh(job)
        return job

    @staticmethod
    def _sync_record_from_result(rec: BacklinkRecord, res: BacklinkIndexingResult) -> None:
        rec.referring_url = res.referring_url
        rec.backlink_verification_status = res.backlink_verification_status
        rec.http_status = res.http_status
        rec.http_accessible = res.http_accessible
        rec.google_index_status = res.google_index_status
        rec.google_request_status = res.google_request_status
        rec.indexnow_status = res.indexnow_status
        rec.last_checked_at = res.last_checked_at
        rec.last_submitted_at = res.last_submitted_at
        rec.next_scheduled_check_at = res.next_scheduled_check_at

    def record_google_request(
        self,
        backlink_id: int,
        *,
        note: str | None = None,
        user_id: int | None = None,
    ) -> BacklinkIndexingItem:
        rec = self.db.get(BacklinkRecord, backlink_id)
        if rec is None:
            raise NotFoundError(f"Backlink #{backlink_id} not found.")
        res = ensure_result_row(self.db, rec)
        matched = self.gsc.match_property_for_url(rec.referring_url)
        if matched is None:
            raise ValidationAppError(
                "Only URLs matching an authorized Google Search Console property can be requested."
            )
        if res.is_indexable is False:
            raise ValidationAppError(
                res.non_indexable_reason or "Non-indexable page cannot be requested for indexing."
            )
        now = utc_now_naive()
        general = self.get_general_settings()
        res.google_property_config_id = matched.config_id
        res.google_property_url = matched.property_url
        res.google_request_status = "requested"
        res.google_requested_at = now
        res.google_request_note = (note or "").strip()[:480] or None
        res.last_submitted_at = now
        res.monitoring_started_at = res.monitoring_started_at or now
        res.monitoring_expires_at = res.monitoring_expires_at or (
            now + timedelta(days=general.max_monitoring_days)
        )
        res.next_scheduled_check_at = now + timedelta(hours=24)
        self._sync_record_from_result(rec, res)
        self.db.add(
            IndexingSubmissionHistory(
                job_id=None,
                backlink_record_id=rec.id,
                provider="google_request",
                action="manual_request_recorded",
                url=rec.referring_url,
                host=rec.referring_host,
                outcome="requested",
                request_payload_json={
                    "property_url": matched.property_url,
                    "note": res.google_request_note,
                },
            )
        )
        self._log_activity(
            user_id=user_id,
            action="indexing.google_request_recorded",
            message=f"Recorded Search Console indexing request for {rec.referring_url}.",
            metadata={"backlink_id": rec.id, "property_url": matched.property_url},
        )
        self.db.commit()
        site = self.db.get(Website, rec.root_website_id)
        website_label = site.name if site else f"Website #{rec.root_website_id}"
        return self._to_backlink_item(rec, res, {rec.root_website_id: website_label})

    def submit_website_sitemap(
        self, website_id: int, *, sitemap_url: str | None = None, user_id: int | None = None
    ) -> dict[str, Any]:
        site = self.db.get(Website, website_id)
        if site is None:
            raise NotFoundError(f"Website #{website_id} not found.")
        from app.services.indexing_service import IndexingService

        target_urls: list[str] = []
        if sitemap_url and sitemap_url.strip():
            target_urls = [sitemap_url.strip()]
        else:
            legacy = IndexingService(
                db=self.db, settings=self.settings, health_service=self.health_service
            )
            target_urls = legacy._discover_website_sitemaps(site)
        if not target_urls:
            raise ValidationAppError("No sitemap URL found or configured for this website.")

        matched = self.gsc.match_property_for_url(target_urls[0])
        if matched is None:
            raise ValidationAppError(
                "No verified Search Console property authorizes this website sitemap."
            )

        submitted = 0
        failed = 0
        last_msg = ""
        for sm in target_urls:
            ok, _code, msg = self.gsc.submit_sitemap(matched, sm)
            last_msg = msg
            if ok:
                submitted += 1
            else:
                failed += 1
        self._log_activity(
            user_id=user_id,
            action="indexing.google_sitemap_submitted",
            level="info" if failed == 0 else "warning",
            message=f"Submitted {submitted}/{len(target_urls)} sitemap(s) for '{site.name}'.",
            metadata={"website_id": site.id, "property_url": matched.property_url},
        )
        self.db.commit()
        return {
            "website_id": website_id,
            "property_url": matched.property_url,
            "submitted": submitted,
            "failed": failed,
            "sitemap_urls": target_urls,
            "message": last_msg or f"Submitted {submitted} sitemap(s) to Search Console.",
        }

    def _log_activity(
        self,
        *,
        user_id: int | None,
        action: str,
        message: str,
        level: str = "info",
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.db.add(
            ActivityLog(
                user_id=user_id,
                actor_type="admin" if user_id else "scheduler",
                category="indexing",
                action=action,
                level=level,
                message=redact_text(message)[:500],
                metadata_json=metadata or {},
            )
        )
