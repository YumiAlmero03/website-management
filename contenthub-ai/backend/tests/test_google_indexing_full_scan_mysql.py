"""End-to-end isolated MySQL tests for full-scan index checks and daily Google submissions."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import unquote
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import create_engine, delete
from sqlalchemy.orm import sessionmaker

from app.config import BACKEND_ROOT
from app.core.security import encrypt_secret
from app.models.activity_log import ActivityLog
from app.models.indexing import IndexingHistory, IndexingJob
from app.models.website import Website
from app.models.website_content import WebsiteContent
from app.models.website_discovery_source import WebsiteDiscoverySource
from app.models.website_scan_log import WebsiteScanLog
from app.repositories.activity_log_repo import SQLAlchemyActivityLogRepository
from app.repositories.content_repo import SQLAlchemyContentRepository
from app.repositories.media_repo import SQLAlchemyMediaRepository
from app.repositories.scan_log_repo import SQLAlchemyScanLogRepository
from app.repositories.settings_repo import SQLAlchemySettingsRepository
from app.repositories.website_repo import SQLAlchemyWebsiteRepository
from app.repositories.website_source_repo import SQLAlchemyWebsiteSourceConfigRepository
from app.services.automation_handlers import HandlerRegistry
from app.services.indexing_service import IndexingService
from app.services.monitoring.health_service import HealthService
from app.services.scan_executor import ScanExecutorService
from app.services.scanner.security import FetchedResponse, SafeHttpFetcher
from app.services.settings_service import SettingsService
from tests.test_phase6_1_editorial_mysql import _get_isolated_test_url


def _make_service_account_json(suffix: str) -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    return json.dumps(
        {
            "type": "service_account",
            "client_email": f"indexer-{suffix}@contenthub-test.iam.gserviceaccount.com",
            "private_key": pem,
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    )


@pytest.mark.mysql
def test_full_scan_checks_google_index_and_daily_schedule_submits_urls_and_sitemap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, test_url = _get_isolated_test_url()
    alembic_cfg = AlembicConfig(str(Path(BACKEND_ROOT) / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(Path(BACKEND_ROOT) / "migrations"))
    alembic_cfg.set_main_option("sqlalchemy.url", test_url)
    alembic_command.upgrade(alembic_cfg, "head")
    engine = create_engine(test_url, pool_pre_ping=True)
    sessions = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    suffix = uuid4().hex[:8]
    domain = f"gsc-{suffix}.example.test"
    indexed_url = f"https://{domain}/already-indexed"
    unindexed_url = f"https://{domain}/needs-submission"
    inconclusive_url = f"https://{domain}/inconclusive-inspection"
    sitemap_url = f"https://{domain}/sitemap_index.xml"
    sa_json = _make_service_account_json(suffix)
    health_service = Mock(spec=HealthService)
    health_service.get_system_resources.return_value = SimpleNamespace(guardian_status="normal")

    website_id: int | None = None
    unverified_website_id: int | None = None

    inspected_urls: list[str] = []
    submitted_urls: list[str] = []
    submitted_sitemaps: list[str] = []
    oauth_scopes: list[str] = []
    allow_indexing_api = True

    def mock_httpx_post(url: str, **kwargs):
        if url == "https://oauth2.googleapis.com/token":
            oauth_scopes.append("jwt")
            return httpx.Response(
                200,
                json={"access_token": f"token-{len(oauth_scopes)}"},
                request=httpx.Request("POST", url),
            )
        if url == "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect":
            payload = kwargs.get("json") or {}
            target = str(payload.get("inspectionUrl") or "")
            inspected_urls.append(target)
            if target == indexed_url:
                result = {
                    "inspectionResult": {
                        "indexStatusResult": {
                            "verdict": "PASS",
                            "coverageState": "Submitted and indexed",
                        }
                    }
                }
            elif target == unindexed_url:
                result = {
                    "inspectionResult": {
                        "indexStatusResult": {
                            "verdict": "NEUTRAL",
                            "coverageState": "Discovered - currently not indexed",
                        }
                    }
                }
            else:
                result = {"inspectionResult": {}}
            return httpx.Response(200, json=result, request=httpx.Request("POST", url))
        if url == IndexingService.INDEXING_PUBLISH_URL:
            if not allow_indexing_api:
                return httpx.Response(
                    403,
                    json={
                        "error": {
                            "code": 403,
                            "message": "Permission denied. Failed to verify ownership.",
                            "status": "PERMISSION_DENIED",
                        }
                    },
                    request=httpx.Request("POST", url),
                )
            payload = kwargs.get("json") or {}
            submitted_urls.append(str(payload.get("url") or ""))
            return httpx.Response(
                200,
                json={"urlNotificationMetadata": {"url": payload.get("url")}},
                request=httpx.Request("POST", url),
            )
        return httpx.Response(404, json={}, request=httpx.Request("POST", url))

    def mock_httpx_put(url: str, **_kwargs):
        if "/sitemaps/" in url:
            submitted_sitemaps.append(unquote(url.split("/sitemaps/", 1)[1]))
            return httpx.Response(204, request=httpx.Request("PUT", url))
        return httpx.Response(404, request=httpx.Request("PUT", url))

    monkeypatch.setattr("app.services.indexing_service.httpx.post", mock_httpx_post)
    monkeypatch.setattr("app.services.indexing_service.httpx.put", mock_httpx_put)

    def _html_body(title: str, canonical: str, text_body: str) -> bytes:
        return (
            f"<html><head><title>{title}</title>"
            f'<link rel="canonical" href="{canonical}" /></head>'
            f"<body><main><article><h1>{title}</h1><p>{text_body}</p></article></main></body>"
            "</html>"
        ).encode()

    class FakeFetcher(SafeHttpFetcher):
        def fetch(self, url: str, **_kw) -> FetchedResponse:
            if url == indexed_url:
                return FetchedResponse(
                    url,
                    url,
                    200,
                    {"content-type": "text/html"},
                    _html_body(
                        "Already Indexed Page",
                        indexed_url,
                        "Already indexed guide content words for extraction validation. " * 20,
                    ),
                )
            if url == unindexed_url:
                return FetchedResponse(
                    url,
                    url,
                    200,
                    {"content-type": "text/html"},
                    _html_body(
                        "Needs Submission Page",
                        unindexed_url,
                        "Unindexed article content words awaiting submission to Google. " * 20,
                    ),
                )
            return FetchedResponse(
                f"https://{domain}/",
                f"https://{domain}/",
                200,
                {"content-type": "text/html"},
                (
                    f'<html><body><a href="{indexed_url}">Indexed</a>'
                    f'<a href="{unindexed_url}">Needs</a></body></html>'
                ).encode(),
            )

    try:
        with sessions() as db:
            verified_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=2)
            site = Website(
                name=f"GSC Site {suffix}",
                brand_name=f"GSC Brand {suffix}",
                domain=domain,
                status="active",
                sitemap_url=sitemap_url,
                discovery_method="html",
                gsc_property_url=f"sc-domain:{domain}",
                gsc_property_verified_at=verified_at,
                encrypted_gsc_service_account_json=encrypt_secret(
                    sa_json, settings.app_encryption_key
                ),
                google_index_auto_submit=True,
                google_index_submit_hour=11,
                google_index_submit_minute=30,
                google_index_daily_limit=50,
                google_index_submit_sitemap=True,
            )
            unverified = Website(
                name=f"No GSC {suffix}",
                brand_name=f"No GSC {suffix}",
                domain=f"nogsc-{suffix}.example.test",
                status="active",
                discovery_method="html",
            )
            db.add_all([site, unverified])
            db.flush()
            website_id = site.id
            unverified_website_id = unverified.id

            # Previously checked pages need a fresh result after the next full scan.
            prior_check = verified_at - timedelta(days=1)
            c_idx = WebsiteContent(
                website_id=site.id,
                url=indexed_url,
                canonical_url=indexed_url,
                url_hash="idx-" + uuid4().hex[:56],
                content_hash="hidx-" + uuid4().hex[:55],
                title="Already Indexed Page",
                extracted_content="Indexed article content body.",
                extraction_status="extracted",
                content_type="blog_post",
                google_index_status="failed",
                google_index_last_attempt_at=prior_check,
            )
            c_unidx = WebsiteContent(
                website_id=site.id,
                url=unindexed_url,
                canonical_url=unindexed_url,
                url_hash="uidx-" + uuid4().hex[:56],
                content_hash="huidx-" + uuid4().hex[:54],
                title="Needs Submission Page",
                extracted_content="Unindexed article content body.",
                extraction_status="extracted",
                content_type="blog_post",
                google_index_status="indexed",
                google_index_last_attempt_at=prior_check,
                google_index_verified_at=prior_check,
            )
            c_inconclusive = WebsiteContent(
                website_id=site.id,
                url=inconclusive_url,
                canonical_url=inconclusive_url,
                url_hash="unknown-" + uuid4().hex[:52],
                content_hash="unknown-" + uuid4().hex[:52],
                title="Inconclusive Inspection",
                extraction_status="extracted",
                content_type="blog_post",
                google_index_status="uninspected",
            )
            db.add_all([c_idx, c_unidx, c_inconclusive])
            db.commit()

            fetcher = FakeFetcher(settings=settings)
            dispatched_index_jobs: list[int] = []
            idx_service = IndexingService(
                db=db,
                settings=settings,
                health_service=health_service,
                dispatcher=dispatched_index_jobs.append,
                fetcher=fetcher,
            )
            activity_repo = SQLAlchemyActivityLogRepository(db)
            scan_service = ScanExecutorService(
                settings=settings,
                website_repo=SQLAlchemyWebsiteRepository(db),
                source_config_repo=SQLAlchemyWebsiteSourceConfigRepository(db),
                content_repo=SQLAlchemyContentRepository(db),
                scan_log_repo=SQLAlchemyScanLogRepository(db),
                media_repo=SQLAlchemyMediaRepository(db),
                activity_repo=activity_repo,
                health_service=health_service,
                settings_service=SettingsService(
                    settings=settings,
                    settings_repo=SQLAlchemySettingsRepository(db),
                    activity_repo=activity_repo,
                ),
                fetcher=fetcher,
                dispatcher=lambda _scan_id: None,
                indexing_service=idx_service,
            )

            # 1. Full scan queues first checks and rechecks through the same worker.
            scan = scan_service.enqueue_scan(
                site.id, scan_mode="full", trigger_type="manual", dispatch=False
            )
            monkeypatch.setattr(
                ScanExecutorService,
                "_extract_pending_in_batches",
                lambda *_a, **_kw: False,
            )
            scan_service._finalize_scan_log(
                scan_id=scan.id,
                site=site,
                scan_mode="full",
                started_monotonic=0.0,
                discovery_output=None,
                paused_mid_run=False,
                candidate_content_ids=[c_idx.id, c_unidx.id],
            )
            assert len(dispatched_index_jobs) == 1
            db.refresh(c_unidx)
            assert c_unidx.google_index_status == "indexed"

            # Execute queued IndexingJob -> marks already-indexed as 'indexed', clean as 'ready'
            done_job = idx_service.execute_job(dispatched_index_jobs[0], verify_backlinks=False)
            assert done_job.status == "completed"
            assert set(inspected_urls) == {indexed_url, unindexed_url, inconclusive_url}
            db.refresh(c_idx)
            db.refresh(c_unidx)
            assert c_idx.google_index_status == "indexed"
            assert c_idx.google_index_verified_at is not None
            assert c_unidx.google_index_status == "ready_to_request"
            db.refresh(c_inconclusive)
            assert c_inconclusive.google_index_status == "failed"
            not_indexed, total = SQLAlchemyContentRepository(db).list_paginated(
                page=1, page_size=10, website_id=site.id, google_index_status="not_indexed",
            )
            assert total == 1
            assert [content.id for content in not_indexed] == [c_unidx.id]

            # Repeated scans on the same day reuse the results.
            assert idx_service.inspect_after_full_scan(site.id)["started"] is False
            assert len(dispatched_index_jobs) == 1

            # Unverified site skips post-full-scan Google Index check cleanly
            skip_res = idx_service.inspect_after_full_scan(unverified.id)
            assert skip_res["started"] is False

            # 2. Daily submission schedule BEFORE 11:30 Manila skips
            manila = ZoneInfo("Asia/Manila")
            before_utc = datetime.now(manila).replace(
                hour=11, minute=29, second=0, microsecond=0,
            ).astimezone(UTC)
            res_before = idx_service.run_scheduled_google_submissions(now_utc=before_utc)
            assert res_before["ran"] == 0

            # Due at 11:30 Manila -> submits ONLY non-indexed URL + sitemap
            due_utc = before_utc + timedelta(minutes=1)
            res_due = idx_service.run_scheduled_google_submissions(now_utc=due_utc)
            assert res_due["ran"] == 1, res_due
            assert res_due["total_urls_submitted"] == 1
            assert res_due["total_sitemaps_submitted"] == 1
            assert submitted_urls == [unindexed_url]
            assert indexed_url not in submitted_urls
            assert submitted_sitemaps == [sitemap_url]

            db.refresh(site)
            db.refresh(c_unidx)
            assert site.google_index_last_submitted_at is not None
            assert c_unidx.google_index_last_submitted_at is not None
            assert site.google_index_last_submit_summary_json is not None
            assert site.google_index_last_submit_summary_json["urls_submitted"] == 1

            # Second run same Manila calendar day skips duplicate submission
            later_same_day = due_utc + timedelta(hours=4, minutes=30)
            res_dup = idx_service.run_scheduled_google_submissions(now_utc=later_same_day)
            assert res_dup["total_urls_submitted"] == 0
            assert len(submitted_urls) == 1

            # 3. Verify 403 Permission Denied falls back gracefully to Sitemap submit + Automation
            allow_indexing_api = False
            c_unidx.google_index_last_submitted_at = None
            db.commit()
            fallback_res = idx_service.submit_website_to_google(site.id, trigger="manual")
            assert fallback_res["permission_denied"] is True
            assert fallback_res["sitemaps_submitted"] == 1
            assert fallback_res["status"] == "partial"

            reg = HandlerRegistry(settings, db)
            assert reg.readiness("google_submit", site.id)["ready"] is True
            assert reg.readiness("google_submit", unverified.id)["ready"] is False
    finally:
        with sessions() as db:
            ids = [i for i in (website_id, unverified_website_id) if i is not None]
            if ids:
                db.execute(delete(ActivityLog).where(ActivityLog.message.contains(suffix)))
                db.execute(delete(IndexingHistory).where(IndexingHistory.website_id.in_(ids)))
                db.execute(delete(IndexingJob).where(IndexingJob.website_id.in_(ids)))
                db.execute(delete(WebsiteScanLog).where(WebsiteScanLog.website_id.in_(ids)))
                db.execute(
                    delete(WebsiteDiscoverySource).where(
                        WebsiteDiscoverySource.website_id.in_(ids)
                    )
                )
                db.execute(delete(WebsiteContent).where(WebsiteContent.website_id.in_(ids)))
                db.execute(delete(Website).where(Website.id.in_(ids)))
                db.commit()
    engine.dispose()
