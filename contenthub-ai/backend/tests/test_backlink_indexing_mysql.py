"""Isolated MySQL integration tests for Phase 6.2: Backlink Indexing Manager."""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import unquote
from uuid import uuid4

import httpx
import pytest
from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import BACKEND_ROOT
from app.core.dependencies import (
    get_backlink_indexing_service,
    get_db_health_checker,
    get_db_session,
)
from app.core.security import encrypt_secret
from app.database import DatabaseDiagnostic
from app.main import create_app
from app.models.activity_log import ActivityLog
from app.models.automation import AutomationJob, AutomationRule
from app.models.backlink_indexing import (
    BacklinkIndexingJob,
    BacklinkIndexingResult,
    BacklinkRecord,
    IndexingHostVerification,
    IndexingProviderConfiguration,
    IndexingSubmissionHistory,
)
from app.models.base import utc_now_naive
from app.models.editorial import (
    ArticlePublicationRecord,
    ArticlePublishingProfile,
    EditorialArticle,
    EditorialArticleLink,
    EditorialTopic,
)
from app.models.medium import Medium, MediumManualTask, MediumPlatform, MediumReservation
from app.models.platform import Platform
from app.models.publishing import PublicationRecord
from app.models.setting import ApplicationSetting
from app.models.social_post import SocialPost
from app.models.social_profile import SocialProfile
from app.models.user import User
from app.models.website import Website
from app.models.website_content import WebsiteContent
from app.schemas.backlink_indexing import (
    BacklinkBankCreateRequest,
    GeneralIndexingSettingsPayload,
    GoogleConfigCreate,
    IndexNowConfigCreate,
    RunBacklinkIndexingRequest,
)
from app.services.automation_handlers import HANDLER_CATALOG, HandlerRegistry
from app.services.backlink_indexing.backlink_bank_sync import (
    sync_backlink_bank_from_publications,
)
from app.services.backlink_indexing.service import BacklinkIndexingManagerService
from app.services.monitoring.health_service import HealthService
from app.services.scanner.security import SafeHttpFetcher
from tests.test_phase6_1_editorial_mysql import _get_isolated_test_url


def _setup_mysql_session_factory() -> tuple[Any, sessionmaker[Session], Any]:
    settings, test_url = _get_isolated_test_url()
    alembic_cfg = AlembicConfig(str(Path(BACKEND_ROOT) / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(Path(BACKEND_ROOT) / "migrations"))
    alembic_cfg.set_main_option("sqlalchemy.url", test_url)
    alembic_command.upgrade(alembic_cfg, "head")
    engine = create_engine(test_url, pool_pre_ping=True)
    sessions = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    return settings, sessions, engine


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
            "client_email": f"bl-indexer-{suffix}@contenthub-test.iam.gserviceaccount.com",
            "private_key": pem,
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    )


def _public_dns(_hostname: str, _port: int) -> list[str]:
    return ["93.184.216.34"]


def _get_or_create_platform(db: Session, key: str, display_name: str) -> Platform:
    row = db.scalar(select(Platform).where(Platform.platform_key == key))
    if row is not None:
        return row
    row = Platform(platform_key=key, display_name=display_name, category="social", is_enabled=True)
    db.add(row)
    db.flush()
    return row


def _get_or_create_medium_platform(
    db: Session, category: str, key: str, name: str
) -> MediumPlatform:
    row = db.scalar(
        select(MediumPlatform).where(
            MediumPlatform.category == category, MediumPlatform.key == key
        )
    )
    if row is not None:
        return row
    row = MediumPlatform(category=category, key=key, name=name, is_active=True)
    db.add(row)
    db.flush()
    return row


def _cleanup_fixtures(
    db: Session,
    *,
    website_ids: list[int],
    provider_ids: list[int],
    job_ids: list[int],
    medium_ids: list[int],
    user_ids: list[int] | None = None,
    setting_keys: list[str] | None = None,
) -> None:
    db.rollback()
    if website_ids:
        bl_ids = list(
            db.scalars(select(BacklinkRecord.id).where(BacklinkRecord.root_website_id.in_(website_ids)))
        )
        if bl_ids:
            db.execute(
                delete(IndexingSubmissionHistory).where(
                    IndexingSubmissionHistory.backlink_record_id.in_(bl_ids)
                )
            )
            db.execute(
                delete(BacklinkIndexingResult).where(
                    BacklinkIndexingResult.backlink_record_id.in_(bl_ids)
                )
            )
            db.execute(
                delete(BacklinkRecord).where(
                    BacklinkRecord.id.in_(bl_ids), BacklinkRecord.parent_backlink_id.is_not(None)
                )
            )
            db.execute(delete(BacklinkRecord).where(BacklinkRecord.id.in_(bl_ids)))
        db.execute(
            delete(AutomationJob).where(AutomationJob.website_id.in_(website_ids))
        )
        db.execute(
            delete(AutomationRule).where(AutomationRule.website_id.in_(website_ids))
        )
        art_ids = list(
            db.scalars(select(EditorialArticle.id).where(EditorialArticle.website_id.in_(website_ids)))
        )
        if art_ids:
            db.execute(
                delete(ArticlePublicationRecord).where(
                    ArticlePublicationRecord.article_id.in_(art_ids)
                )
            )
            db.execute(
                delete(EditorialArticleLink).where(EditorialArticleLink.article_id.in_(art_ids))
            )
            db.execute(delete(EditorialArticle).where(EditorialArticle.id.in_(art_ids)))
        db.execute(
            delete(ArticlePublishingProfile).where(
                ArticlePublishingProfile.website_id.in_(website_ids)
            )
        )
        db.execute(delete(EditorialTopic).where(EditorialTopic.website_id.in_(website_ids)))
        db.execute(delete(PublicationRecord).where(PublicationRecord.website_id.in_(website_ids)))
        db.execute(delete(SocialPost).where(SocialPost.website_id.in_(website_ids)))
        db.execute(delete(SocialProfile).where(SocialProfile.website_id.in_(website_ids)))
        res_ids = list(
            db.scalars(
                select(MediumReservation.id).where(MediumReservation.website_id.in_(website_ids))
            )
        )
        if res_ids:
            db.execute(
                delete(MediumManualTask).where(MediumManualTask.reservation_id.in_(res_ids))
            )
            db.execute(delete(MediumReservation).where(MediumReservation.id.in_(res_ids)))
        db.execute(delete(WebsiteContent).where(WebsiteContent.website_id.in_(website_ids)))
    if job_ids:
        db.execute(
            delete(IndexingSubmissionHistory).where(IndexingSubmissionHistory.job_id.in_(job_ids))
        )
        db.execute(delete(BacklinkIndexingJob).where(BacklinkIndexingJob.id.in_(job_ids)))
    if provider_ids:
        db.execute(
            delete(IndexingHostVerification).where(
                IndexingHostVerification.provider_config_id.in_(provider_ids)
            )
        )
        db.execute(
            delete(IndexingProviderConfiguration).where(
                IndexingProviderConfiguration.id.in_(provider_ids)
            )
        )
    if website_ids:
        db.execute(delete(Website).where(Website.id.in_(website_ids)))
    if medium_ids:
        db.execute(delete(Medium).where(Medium.id.in_(medium_ids)))
    if setting_keys:
        db.execute(
            delete(ApplicationSetting).where(ApplicationSetting.setting_key.in_(setting_keys))
        )
    if user_ids:
        db.execute(delete(ActivityLog).where(ActivityLog.user_id.in_(user_ids)))
    db.execute(
        delete(ActivityLog).where(
            ActivityLog.action.in_(
                [
                    "indexing.indexnow_created",
                    "indexing.indexnow_verified",
                    "indexing.indexnow_updated",
                    "indexing.google_created",
                    "indexing.google_tested",
                    "indexing.backlink_run_queued",
                    "indexing.google_manual_request_recorded",
                    "indexing.sitemap_submitted",
                ]
            )
        )
    )
    if user_ids:
        db.execute(delete(User).where(User.id.in_(user_ids)))
    db.commit()


@pytest.mark.mysql
def test_backlink_bank_sync_dedupe_tiers_and_social_permalink_rules() -> None:
    settings, sessions, engine = _setup_mysql_session_factory()
    suffix = uuid4().hex[:8]
    website_ids: list[int] = []
    medium_ids: list[int] = []
    job_ids: list[int] = []
    provider_ids: list[int] = []

    with sessions() as db:
        try:
            site = Website(
                name=f"Root Site {suffix}",
                domain=f"root-{suffix}.example.test",
                brand_name="RootBrand",
                website_type="wordpress",
            )
            db.add(site)
            db.flush()
            website_ids.append(site.id)

            target_url = f"https://root-{suffix}.example.test/pillar-guide"
            content = WebsiteContent(
                website_id=site.id,
                url=target_url,
                canonical_url=target_url,
                url_hash=hashlib.sha256(target_url.encode()).hexdigest(),
                title="Pillar Guide",
                content_hash=hashlib.sha256(b"pillar").hexdigest(),
            )
            db.add(content)
            db.flush()

            mp_wp = _get_or_create_medium_platform(db, "editorial", "wordpress", "WordPress")
            mp_tg = _get_or_create_medium_platform(db, "editorial", "telegraph", "Telegraph")
            mp_fb = _get_or_create_medium_platform(db, "social", "facebook", "Facebook")

            med_wp = Medium(platform_id=mp_wp.id, account_name=f"WP Partner {suffix}")
            med_tg = Medium(platform_id=mp_tg.id, account_name=f"TG Channel {suffix}")
            med_fb = Medium(platform_id=mp_fb.id, account_name=f"FB Page {suffix}")
            db.add_all([med_wp, med_tg, med_fb])
            db.flush()
            medium_ids.extend([med_wp.id, med_tg.id, med_fb.id])

            # 1. Published editorial WordPress backlink article
            topic_wp = EditorialTopic(
                website_id=site.id,
                title=f"Editorial WP {suffix}",
                medium_id=med_wp.id,
                post_type="backlink_post",
                topic_hash=hashlib.sha256(f"wp-{suffix}".encode()).hexdigest(),
                focus_keyphrase="pillar guide",
                target_url=target_url,
                target_content_id=content.id,
                target_platform="wordpress",
                status="published",
                brief_json={"backlink_tier": "tier_1"},
            )
            db.add(topic_wp)
            db.flush()
            art_wp = EditorialArticle(
                website_id=site.id,
                topic_id=topic_wp.id,
                title="WP Guest Article",
                slug=f"wp-guest-{suffix}",
                focus_keyphrase="pillar guide",
                status="published",
            )
            db.add(art_wp)
            db.flush()
            db.add(
                EditorialArticleLink(
                    article_id=art_wp.id,
                    target_website_content_id=content.id,
                    target_url=target_url,
                    anchor_text="pillar guide resource",
                    link_type="external",
                    rel_attribute="dofollow",
                    status="approved",
                )
            )
            wp_pub_url = f"https://partner-wp-{suffix}.example.test/wp-guest-{suffix}"
            db.add(
                ArticlePublicationRecord(
                    article_id=art_wp.id,
                    medium_id=med_wp.id,
                    idempotency_key=f"art-wp-{suffix}",
                    platform="wordpress",
                    published_url=wp_pub_url,
                    status="published",
                    published_at=utc_now_naive(),
                )
            )

            # 2. Published Telegraph article (tier_1)
            topic_tg = EditorialTopic(
                website_id=site.id,
                title=f"Telegraph Post {suffix}",
                medium_id=med_tg.id,
                post_type="backlink_post",
                topic_hash=hashlib.sha256(f"tg-{suffix}".encode()).hexdigest(),
                focus_keyphrase="tg guide",
                target_url=target_url,
                target_platform="telegraph",
                status="published",
            )
            db.add(topic_tg)
            db.flush()
            art_tg = EditorialArticle(
                website_id=site.id,
                topic_id=topic_tg.id,
                title="TG Backlink",
                slug=f"tg-{suffix}",
                focus_keyphrase="tg guide",
                status="published",
            )
            db.add(art_tg)
            db.flush()
            tg_pub_url = f"https://telegra.ph/TG-Post-{suffix}"
            db.add(
                ArticlePublicationRecord(
                    article_id=art_tg.id,
                    medium_id=med_tg.id,
                    idempotency_key=f"art-tg-{suffix}",
                    platform="telegraph",
                    published_url=tg_pub_url,
                    status="published",
                    published_at=utc_now_naive(),
                )
            )

            # 3. Social posts: valid Facebook post permalink vs invalid profile-only URL
            fb_plat = _get_or_create_platform(db, "facebook", "Facebook")
            tw_plat = _get_or_create_platform(db, "twitter", "X (Twitter)")
            fb_profile = SocialProfile(
                website_id=site.id,
                platform_id=fb_plat.id,
                medium_id=med_fb.id,
                profile_name="Root FB",
                profile_url="https://www.facebook.com/rootbrand",
            )
            tw_profile = SocialProfile(
                website_id=site.id,
                platform_id=tw_plat.id,
                profile_name="Root X",
                profile_url="https://x.com/rootbrand",
            )
            db.add_all([fb_profile, tw_profile])
            db.flush()

            fb_post_ok = SocialPost(
                website_id=site.id,
                social_profile_id=fb_profile.id,
                platform_id=fb_plat.id,
                caption="Check guide",
                assembled_content="Check guide " + target_url,
                source_url=target_url,
                status="approved",
                publishing_status="published",
                published_url="https://www.facebook.com/rootbrand/posts/1234567890",
                published_at=utc_now_naive(),
            )
            fb_profile_only = SocialPost(
                website_id=site.id,
                social_profile_id=fb_profile.id,
                platform_id=fb_plat.id,
                caption="Profile URL mistakenly saved",
                assembled_content="Check guide " + target_url,
                source_url=target_url,
                status="approved",
                publishing_status="published",
                published_url="https://www.facebook.com/rootbrand",
                published_at=utc_now_naive(),
            )
            x_post_ok = SocialPost(
                website_id=site.id,
                social_profile_id=tw_profile.id,
                platform_id=tw_plat.id,
                caption="Tweet",
                assembled_content="Tweet " + target_url,
                source_url=target_url,
                status="approved",
                publishing_status="manually_published",
                published_url="https://x.com/rootbrand/status/9988776655",
                published_at=utc_now_naive(),
            )
            db.add_all([fb_post_ok, fb_profile_only, x_post_ok])
            db.flush()
            db.add(
                PublicationRecord(
                    website_id=site.id,
                    website_name_snapshot=site.name,
                    social_profile_id=fb_profile.id,
                    profile_name_snapshot=fb_profile.profile_name,
                    platform_id=fb_plat.id,
                    platform_key="facebook",
                    platform_display_name="Facebook",
                    social_post_id=fb_post_ok.id,
                    idempotency_key=f"pub-fb-{suffix}",
                    published_at=utc_now_naive(),
                    published_url="https://www.facebook.com/rootbrand/posts/1234567890",
                    source_url=target_url,
                    outcome="published",
                )
            )

            # 4. Manual medium reservation
            med_res = MediumReservation(
                medium_id=med_fb.id,
                website_id=site.id,
                post_type="backlink_post",
                scheduled_at=utc_now_naive(),
                status="published",
                idempotency_key=f"res-{suffix}",
                published_at=utc_now_naive(),
                published_url=f"https://manual-forum-{suffix}.example.test/thread/42",
            )
            db.add(med_res)
            db.flush()
            db.add(
                MediumManualTask(
                    reservation_id=med_res.id, caption="Manual post", target_url=target_url
                )
            )
            db.commit()

            # Sync twice: 2nd sync creates zero duplicates
            first = sync_backlink_bank_from_publications(db, website_id=site.id)
            second = sync_backlink_bank_from_publications(db, website_id=site.id)
            assert first["created"] == 5
            assert second["created"] == 0

            records = list(
                db.scalars(
                    select(BacklinkRecord)
                    .where(BacklinkRecord.root_website_id == site.id)
                    .order_by(BacklinkRecord.id.asc())
                )
            )
            urls = {r.referring_url for r in records}
            assert wp_pub_url in urls
            assert tg_pub_url in urls
            assert "https://www.facebook.com/rootbrand/posts/1234567890" in urls
            assert "https://x.com/rootbrand/status/9988776655" in urls
            assert f"https://manual-forum-{suffix}.example.test/thread/42" in urls
            assert "https://www.facebook.com/rootbrand" not in urls

            # Add Tier 2 & Tier 3 records via service linked up the tier chain
            wp_row = next(r for r in records if r.referring_url == wp_pub_url)
            svc = BacklinkIndexingManagerService(
                db=db, settings=settings, health_service=HealthService(settings=settings)
            )
            tier2 = svc.create_website_backlink(
                site.id,
                BacklinkBankCreateRequest(
                    referring_url=f"https://tier2-{suffix}.example.test/post-a",
                    destination_url=wp_pub_url,
                    anchor_text="Tier 2 link",
                    backlink_tier="tier_2",
                    parent_backlink_id=wp_row.id,
                ),
            )
            tier3 = svc.create_website_backlink(
                site.id,
                BacklinkBankCreateRequest(
                    referring_url=f"https://tier3-{suffix}.example.test/post-b",
                    destination_url=tier2.referring_url,
                    anchor_text="Tier 3 boost",
                    backlink_tier="tier_3",
                    parent_backlink_id=tier2.id,
                ),
            )
            assert tier2.backlink_tier == "tier_2"
            assert tier2.parent_backlink_id == wp_row.id
            assert tier3.backlink_tier == "tier_3"
            assert tier3.parent_backlink_id == tier2.id
        finally:
            _cleanup_fixtures(
                db,
                website_ids=website_ids,
                provider_ids=provider_ids,
                job_ids=job_ids,
                medium_ids=medium_ids,
            )
    engine.dispose()


@pytest.mark.mysql
def test_integrations_workflow_summary_filters_rate_limit_guardian_and_automation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, sessions, engine = _setup_mysql_session_factory()
    suffix = uuid4().hex[:8]
    website_ids: list[int] = []
    medium_ids: list[int] = []
    provider_ids: list[int] = []
    job_ids: list[int] = []
    user_ids: list[int] = []
    setting_keys = [
        "indexing.max_urls_per_run",
        "indexing.requests_per_day",
        "indexing.background_concurrency",
        "indexing.recheck_frequency_hours",
        "indexing.max_monitoring_days",
        "indexing.auto_processing_enabled",
        "indexing.skip_already_indexed",
        "indexing.retry_limit",
    ]

    sa_json = _make_service_account_json(suffix)
    wp_host = f"wp-{suffix}.example.test"
    wpcom_host = f"wpcom-{suffix}.example.test"
    blogger_host = f"blog-{suffix}.blogspot.test"
    root_domain = f"target-{suffix}.example.test"
    target_url = f"https://{root_domain}/money-page"

    wp_url = f"https://{wp_host}/guide-one"
    wpcom_url = f"https://{wpcom_host}/canonical-alt"
    blogger_url = f"https://{blogger_host}/not-indexed-yet"
    tg_url = f"https://telegra.ph/Guide-{suffix}"
    fb_url = f"https://www.facebook.com/page-{suffix}/posts/555"
    x_url = f"https://x.com/handle_{suffix}/status/777"
    noindex_url = f"https://{wp_host}/private-noindex"

    gsc_calls: list[dict[str, Any]] = []
    submitted_sitemaps: list[str] = []
    indexnow_submissions: list[dict[str, Any]] = []
    google_rate_limit_next = False

    def gsc_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://oauth2.googleapis.com/token":
            return httpx.Response(200, json={"access_token": f"gsc-tok-{suffix}"})
        if "/v3/sites" in url and request.method == "GET" and "/sitemaps/" not in url:
            return httpx.Response(
                200,
                json={
                    "siteEntry": [
                        {"siteUrl": f"sc-domain:{wp_host}", "permissionLevel": "siteOwner"},
                        {"siteUrl": f"https://{wpcom_host}/", "permissionLevel": "siteOwner"},
                        {"siteUrl": f"https://{blogger_host}/", "permissionLevel": "siteFullUser"},
                    ]
                },
            )
        if "/sitemaps/" in url and request.method == "PUT":
            submitted_sitemaps.append(unquote(url.split("/sitemaps/", 1)[1]))
            return httpx.Response(204)
        if url == "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect":
            payload = json.loads(request.content.decode())
            insp_url = payload["inspectionUrl"]
            gsc_calls.append({"url": url, "inspectionUrl": insp_url, "siteUrl": payload["siteUrl"]})
            if google_rate_limit_next:
                return httpx.Response(
                    429,
                    headers={"Retry-After": "90"},
                    json={"error": {"code": 429, "message": "Quota exhausted"}},
                )
            if insp_url == wp_url:
                return httpx.Response(
                    200,
                    json={
                        "inspectionResult": {
                            "inspectionResultLink": "https://search.google.com/search-console/inspect?id=wp",
                            "indexStatusResult": {
                                "verdict": "PASS",
                                "coverageState": "Submitted and indexed",
                                "indexingState": "INDEXING_ALLOWED",
                                "robotsTxtState": "ALLOWED",
                                "pageFetchState": "SUCCESSFUL",
                                "googleCanonical": wp_url,
                                "userCanonical": wp_url,
                                "lastCrawlTime": "2026-12-06T12:00:00Z",
                            },
                        }
                    },
                )
            if insp_url == wpcom_url:
                return httpx.Response(
                    200,
                    json={
                        "inspectionResult": {
                            "inspectionResultLink": "https://search.google.com/search-console/inspect?id=wpcom",
                            "indexStatusResult": {
                                "verdict": "PASS",
                                "coverageState": "Indexed, though blocked or canonicalized",
                                "indexingState": "INDEXING_ALLOWED",
                                "robotsTxtState": "ALLOWED",
                                "pageFetchState": "SUCCESSFUL",
                                "googleCanonical": f"https://{wpcom_host}/different-canonical",
                                "userCanonical": wpcom_url,
                            },
                        }
                    },
                )
            return httpx.Response(
                200,
                json={
                    "inspectionResult": {
                        "inspectionResultLink": "https://search.google.com/search-console/inspect?id=other",
                        "indexStatusResult": {
                            "verdict": "NEUTRAL",
                            "coverageState": "Discovered - currently not indexed",
                            "indexingState": "INDEXING_ALLOWED",
                            "robotsTxtState": "ALLOWED",
                            "pageFetchState": "SUCCESSFUL",
                        },
                    }
                },
            )
        if "urlNotifications:publish" in url:
            gsc_calls.append({"url": url, "forbidden": True})
            return httpx.Response(500, json={"error": "Must never call Indexing API"})
        return httpx.Response(404)

    indexnow_mode = "ok"
    verified_key_holder: dict[str, str] = {"key": ""}

    def indexnow_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith(".txt"):
            return httpx.Response(200, text=verified_key_holder["key"])
        payload = json.loads(request.content.decode())
        indexnow_submissions.append(payload)
        if indexnow_mode == "rate_limited":
            return httpx.Response(
                429, headers={"Retry-After": "120"}, json={"error": "Too many requests"}
            )
        return httpx.Response(200, json={"accepted": True})

    def tech_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://oauth2.googleapis.com/token" or "googleapis.com" in url:
            return gsc_handler(request)
        if url.endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if url.endswith(".txt"):
            return httpx.Response(200, text=verified_key_holder["key"])
        if url == noindex_url:
            html = (
                f'<html><head><meta name="robots" content="noindex,follow">'
                f'<link rel="canonical" href="{noindex_url}" /></head>'
                f'<body><a href="{target_url}">blocked link</a></body></html>'
            )
            return httpx.Response(200, headers={"content-type": "text/html"}, text=html)
        html = (
            f'<html><head><link rel="canonical" href="{url}" /></head>'
            f'<body><article><a href="{target_url}" rel="noopener">Best Guide {suffix}</a>'
            f"</article></body></html>"
        )
        return httpx.Response(200, headers={"content-type": "text/html"}, text=html)

    gsc_transport = httpx.MockTransport(gsc_handler)
    inow_transport = httpx.MockTransport(indexnow_handler)
    tech_fetcher = SafeHttpFetcher(
        settings=settings, resolver=_public_dns, transport=httpx.MockTransport(tech_handler)
    )

    with sessions() as db:
        try:
            # Ensure Gemini and LocalAI are never called by Backlink Indexing Manager
            monkeypatch.setattr(
                "app.services.ai.gemini.GeminiSdkProvider",
                lambda *_a, **_kw: pytest.fail("Gemini must never be constructed"),
            )
            monkeypatch.setattr(
                "app.services.ai.localai.LocalAiProvider",
                lambda *_a, **_kw: pytest.fail("LocalAI must never be constructed"),
            )
            monkeypatch.setattr(
                "app.core.dependencies.get_ai_provider_client",
                lambda *_a, **_kw: pytest.fail("AI client dependency must never be called"),
            )

            test_user = User(
                email=f"bl-admin-{suffix}@example.test",
                display_name="BL Admin",
                password_hash="not-a-real-hash",
                is_active=True,
            )
            db.add(test_user)
            db.flush()
            user_ids.append(test_user.id)

            site = Website(
                name=f"Money Site {suffix}",
                domain=root_domain,
                brand_name="MoneyBrand",
                website_type="wordpress",
                gsc_property_url=f"sc-domain:{wp_host}",
                gsc_property_verified_at=utc_now_naive(),
                encrypted_gsc_service_account_json=encrypt_secret(
                    sa_json, settings.app_encryption_key
                ),
                sitemap_url=f"https://{wp_host}/sitemap_index.xml",
            )
            db.add(site)
            db.flush()
            website_ids.append(site.id)

            mp_wp = _get_or_create_medium_platform(db, "editorial", "wordpress", "WordPress")
            med_wp = Medium(platform_id=mp_wp.id, account_name=f"WP Main {suffix}")
            db.add(med_wp)
            db.flush()
            medium_ids.append(med_wp.id)

            class FakeHealth(HealthService):
                def __init__(self) -> None:
                    super().__init__(settings=settings)
                    self.critical = False

                def get_system_resources(self) -> Any:
                    status = "critical" if self.critical else "normal"
                    return SimpleNamespace(guardian_status=status)

            health = FakeHealth()
            svc = BacklinkIndexingManagerService(
                db=db,
                settings=settings,
                health_service=health,
                fetcher=tech_fetcher,
                gsc_transport=gsc_transport,
                indexnow_transport=inow_transport,
            )

            # Configure 2 IndexNow hosts (wp_host verified; wpcom_host left unverified)
            cfg_wp_inow = svc.create_indexnow_config(
                IndexNowConfigCreate(name=f"WP Inow {suffix}", hostname=wp_host),
                user_id=None,
            )
            provider_ids.append(cfg_wp_inow.id)
            verified_key_holder["key"] = cfg_wp_inow.indexnow_key
            verif = svc.verify_indexnow_config(cfg_wp_inow.id)
            assert verif.status == "verified"

            cfg_alt_inow = svc.create_indexnow_config(
                IndexNowConfigCreate(name=f"Unverified {suffix}", hostname=wpcom_host),
                user_id=None,
            )
            provider_ids.append(cfg_alt_inow.id)

            # Configure multiple GSC properties: website_reuse + dedicated OAuth + SA JSON
            cfg_gsc_reuse = svc.create_google_config(
                GoogleConfigCreate(
                    name=f"WP GSC Reuse {suffix}",
                    auth_mode="website_reuse",
                    source_website_id=site.id,
                    property_url=f"sc-domain:{wp_host}",
                )
            )
            provider_ids.append(cfg_gsc_reuse.id)
            tested_reuse = svc.test_google_config(cfg_gsc_reuse.id)
            assert tested_reuse.connection_status == "connected"

            cfg_gsc_wpcom = svc.create_google_config(
                GoogleConfigCreate(
                    name=f"WP.com SA {suffix}",
                    auth_mode="service_account",
                    service_account_json=sa_json,
                    property_url=f"https://{wpcom_host}/",
                )
            )
            provider_ids.append(cfg_gsc_wpcom.id)
            svc.test_google_config(cfg_gsc_wpcom.id)

            cfg_gsc_oauth = svc.create_google_config(
                GoogleConfigCreate(
                    name=f"Blogger OAuth {suffix}",
                    auth_mode="oauth",
                    oauth_refresh_token=f"refresh-secret-{suffix}",
                    oauth_client_id=f"client-id-{suffix}",
                    oauth_client_secret=f"client-secret-{suffix}",
                    oauth_account_email="owner@example.test",
                    property_url=f"https://{blogger_host}/",
                )
            )
            provider_ids.append(cfg_gsc_oauth.id)
            svc.test_google_config(cfg_gsc_oauth.id)

            overview = svc.get_integrations_overview()
            serialized = json.dumps(overview.model_dump(mode="json"))
            assert f"refresh-secret-{suffix}" not in serialized
            assert f"client-secret-{suffix}" not in serialized
            assert "BEGIN PRIVATE KEY" not in serialized

            # Create 7 backlinks covering all platforms & noindex scenario
            rows_spec = [
                (wp_url, "wordpress", med_wp.id, "tier_1"),
                (wpcom_url, "wordpress_com", None, "tier_1"),
                (blogger_url, "blogger", None, "tier_1"),
                (tg_url, "telegraph", None, "tier_1"),
                (fb_url, "facebook", None, "tier_1"),
                (x_url, "twitter", None, "tier_1"),
                (noindex_url, "wordpress", med_wp.id, "tier_2"),
            ]
            created_items = {}
            for ref_url, pkey, mid, tier in rows_spec:
                item = svc.create_website_backlink(
                    site.id,
                    BacklinkBankCreateRequest(
                        referring_url=ref_url,
                        destination_url=target_url,
                        anchor_text=f"Best Guide {suffix}",
                        platform_key=pkey,
                        medium_id=mid,
                        backlink_tier=tier,
                    ),
                )
                created_items[ref_url] = item

            # Update general settings: concurrency 2, limit 10, skip already indexed True
            svc.update_general_settings(
                GeneralIndexingSettingsPayload(
                    max_urls_per_run=10,
                    requests_per_day=200,
                    background_concurrency=2,
                    recheck_frequency_hours=24,
                    max_monitoring_days=30,
                    auto_processing_enabled=False,
                    skip_already_indexed=True,
                    retry_limit=3,
                ),
                user_id=test_user.id,
                ip_address="127.0.0.1",
            )

            # Resource Guardian critical pressure defers job cleanly
            health.critical = True
            deferred_job = svc.start_run(
                RunBacklinkIndexingRequest(website_id=site.id),
                execute_inline=True,
            )
            job_ids.append(deferred_job.id)
            assert deferred_job.status == "deferred"
            assert "Resource Guardian" in (deferred_job.deferred_reason or "")

            # Cancel and Retry cleanly; restore checking status on cancel
            cancelled = svc.cancel_job(deferred_job.id)
            assert cancelled.status == "cancelled"

            health.critical = False
            completed = svc.retry_job(deferred_job.id, execute_inline=True)
            assert completed.status == "completed"
            assert completed.processed_count == 7

            # Verify zero Indexing API urlNotifications:publish calls
            assert not any(c.get("forbidden") for c in gsc_calls)

            # Verify IndexNow batch only included eligible verified indexable wp_url
            assert len(indexnow_submissions) == 1
            assert indexnow_submissions[0]["host"] == wp_host
            assert indexnow_submissions[0]["urlList"] == [wp_url]

            # Reload list & verify independent statuses + summary + filters
            listing = svc.list_backlinks(website_id=site.id, page=1, page_size=50, sync_first=False)
            by_url = {i.referring_url: i for i in listing.items}
            assert by_url[wp_url].google_index_status == "indexed"
            assert by_url[wp_url].indexnow_status == "accepted"
            assert by_url[wp_url].gsc_verdict == "PASS"
            assert by_url[wp_url].gsc_robots_txt_state == "ALLOWED"
            assert by_url[wp_url].backlink_verification_status == "verified"

            assert by_url[wpcom_url].google_index_status == "canonical_mismatch"
            assert by_url[wpcom_url].google_request_status == "ready_to_request"
            assert by_url[wpcom_url].indexnow_status == "key_verification_pending"

            assert by_url[blogger_url].google_index_status == "not_indexed"
            assert by_url[blogger_url].google_request_status == "ready_to_request"

            for third_party in (tg_url, fb_url, x_url):
                assert by_url[third_party].google_index_status == "not_verifiable"
                assert by_url[third_party].indexnow_status == "unsupported"

            assert by_url[noindex_url].is_indexable is False
            assert listing.summary.total_published_backlinks == 7
            assert listing.summary.google_indexed == 1
            assert listing.summary.google_not_indexed == 3
            assert listing.summary.google_not_verifiable == 3
            assert listing.summary.indexnow_accepted == 1
            assert listing.summary.non_indexable_pages == 1

            # Filters check
            filtered_t2 = svc.list_backlinks(
                website_id=site.id, backlink_tier="tier_2", sync_first=False
            )
            assert [i.referring_url for i in filtered_t2.items] == [noindex_url]

            # Record manual Google Indexing Request + Sitemap submission
            rec_item = svc.record_google_request(
                by_url[blogger_url].id, note="Submitted via GSC Inspect"
            )
            assert rec_item.google_request_status == "requested"
            assert rec_item.next_scheduled_check_at is not None

            sm_res = svc.submit_website_sitemap(site.id)
            assert sm_res["submitted"] == 1
            assert f"https://{wp_host}/sitemap_index.xml" in submitted_sitemaps

            # Reset last_checked_at & re-run: indexed wp_url MUST be skipped!
            past = utc_now_naive() - timedelta(days=3)
            recs_to_age = list(
                db.scalars(
                    select(BacklinkRecord).where(BacklinkRecord.root_website_id == site.id)
                )
            )
            for rec in recs_to_age:
                rec.last_checked_at = past
                rec.next_scheduled_check_at = past
            db.commit()

            gsc_calls_before = len(gsc_calls)
            run2 = svc.start_run(
                RunBacklinkIndexingRequest(website_id=site.id),
                execute_inline=True,
            )
            job_ids.append(run2.id)
            assert wp_url not in [c.get("inspectionUrl") for c in gsc_calls[gsc_calls_before:]]
            # Unchanged IndexNow not resubmitted either
            assert len(indexnow_submissions) == 1

            # Google 429 rate-limit defers active job cleanly
            google_rate_limit_next = True
            for rec in recs_to_age:
                rec.last_checked_at = past - timedelta(days=2)
                rec.next_scheduled_check_at = past - timedelta(days=2)
            db.commit()
            rate_job = svc.start_run(
                RunBacklinkIndexingRequest(website_id=site.id, platform_key="blogger"),
                execute_inline=True,
            )
            job_ids.append(rate_job.id)
            assert rate_job.status == "deferred"
            svc.cancel_job(rate_job.id)

            # IndexNow 429 rate-limit sets rate_limited status and retry_after timestamp
            google_rate_limit_next = False
            indexnow_mode = "rate_limited"
            wp2_url = f"https://{wp_host}/guide-rate-limit"
            wp2_item = svc.create_website_backlink(
                site.id,
                BacklinkBankCreateRequest(
                    referring_url=wp2_url,
                    destination_url=target_url,
                    anchor_text="Rate test",
                    platform_key="wordpress",
                    medium_id=med_wp.id,
                ),
            )
            inow_rate_job = svc.start_run(
                RunBacklinkIndexingRequest(website_id=site.id, platform_key="wordpress"),
                filters_override={"mode": "indexnow_only"},
                execute_inline=True,
            )
            job_ids.append(inow_rate_job.id)
            wp2_detail = svc.get_backlink_detail(wp2_item.id)
            assert wp2_detail.item.indexnow_status == "rate_limited"
            assert any(
                h.provider == "indexnow" and h.retry_after_seconds == 120
                for h in wp2_detail.history
            )
            indexnow_mode = "ok"

            # Automation Handlers: disabled by default & auto_processing_enabled guard
            for kind in (
                "backlink_detect",
                "backlink_verify",
                "backlink_indexnow",
                "backlink_google_inspect",
                "backlink_index_recheck",
            ):
                assert kind in HANDLER_CATALOG
                rule = AutomationRule(website_id=site.id, kind=kind)
                db.add(rule)
                db.flush()
                assert rule.enabled is False

            registry = HandlerRegistry(settings=settings, db=db)
            assert registry.readiness("backlink_indexnow", site.id)["ready"] is True
            dry = registry.dry_run("backlink_google_inspect", site.id)
            assert dry["dry_run"] is True
            detect_res = registry.execute("backlink_detect", site.id, run_id=1)
            assert "Synchronized" in detect_res["summary"]
            disabled_exec = registry.execute("backlink_verify", site.id, run_id=2)
            assert "disabled in Settings" in disabled_exec["summary"]

            # Authenticated API integration via FastAPI TestClient over same MySQL session
            app: FastAPI = create_app(settings_override=settings)
            app.dependency_overrides[get_db_session] = lambda: db
            app.dependency_overrides[get_backlink_indexing_service] = lambda: svc
            app.dependency_overrides[get_db_health_checker] = lambda: (
                lambda: DatabaseDiagnostic(
                    connected=True,
                    status="ok",
                    database_name=settings.db_name,
                    host=settings.db_host,
                    port=settings.db_port,
                    user=settings.db_user,
                    uses_root_user=False,
                    server_version="8.0.45",
                    character_set="utf8mb4",
                    innodb_available=True,
                    latency_ms=1.0,
                    pool_size=5,
                    max_overflow=5,
                    pool_recycle=1800,
                    error=None,
                )
            )
            # Use FastAPI dependency override for auth/admin session so HTTP contract is tested
            from app.core.dependencies import require_admin, require_csrf
            from app.models.session import AdminSession
            from app.services.auth_service import AuthenticatedSession

            fake_admin = AuthenticatedSession(
                user=test_user,
                session=AdminSession(
                    user_id=test_user.id,
                    token_hash="tok-hash-test",
                    csrf_token="csrf-test",
                    expires_at=utc_now_naive() + timedelta(days=1),
                ),
            )
            app.dependency_overrides[require_admin] = lambda: fake_admin
            app.dependency_overrides[require_csrf] = lambda: fake_admin

            with TestClient(app) as api_client:
                resp_list = api_client.get(
                    f"/api/v1/backlink-indexing?website_id={site.id}&sync=false"
                )
                assert resp_list.status_code == 200
                body = resp_list.json()
                assert body["summary"]["total_published_backlinks"] == 8

                resp_int = api_client.get("/api/v1/indexing-integrations")
                assert resp_int.status_code == 200
                assert "BEGIN PRIVATE KEY" not in resp_int.text
                assert f"refresh-secret-{suffix}" not in resp_int.text

                resp_dl = api_client.get(
                    f"/api/v1/indexing-integrations/indexnow/{cfg_wp_inow.id}/key-file"
                )
                assert resp_dl.status_code == 200
                assert resp_dl.text.strip() == cfg_wp_inow.indexnow_key

                resp_detail = api_client.get(f"/api/v1/backlink-indexing/{by_url[wp_url].id}")
                assert resp_detail.status_code == 200
                assert resp_detail.json()["item"]["google_index_status"] == "indexed"

                resp_bank = api_client.get(f"/api/v1/websites/{site.id}/backlink-bank")
                assert resp_bank.status_code == 200
                assert len(resp_bank.json()["items"]) == 8

                resp_req = api_client.post(
                    f"/api/v1/backlink-indexing/{by_url[wpcom_url].id}/record-google-request",
                    json={"note": "API test request"},
                )
                assert resp_req.status_code == 200
                assert resp_req.json()["google_request_status"] == "requested"

                resp_sm = api_client.post(
                    "/api/v1/backlink-indexing/submit-sitemap",
                    json={"website_id": site.id},
                )
                assert resp_sm.status_code == 200
                assert resp_sm.json()["submitted"] == 1
        finally:
            _cleanup_fixtures(
                db,
                website_ids=website_ids,
                provider_ids=provider_ids,
                job_ids=job_ids,
                medium_ids=medium_ids,
                user_ids=user_ids,
                setting_keys=setting_keys,
            )
    engine.dispose()
