"""End-to-end MySQL tests for full-scan one-by-one LocalAI unapproved keyword generation."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import sessionmaker

from app.config import BACKEND_ROOT
from app.models.activity_log import ActivityLog
from app.models.ai_generation_log import AiGenerationLog
from app.models.ai_provider import AiProvider
from app.models.content_approval import ContentApproval, ContentApprovalHistory
from app.models.content_keyword import ContentKeyword, ContentKeywordRevision
from app.models.website import Website
from app.models.website_content import WebsiteContent
from app.models.website_discovery_source import WebsiteDiscoverySource
from app.models.website_scan_log import WebsiteScanLog
from app.repositories.activity_log_repo import SQLAlchemyActivityLogRepository
from app.repositories.ai_repo import SQLAlchemyAiRepository
from app.repositories.content_repo import SQLAlchemyContentRepository
from app.repositories.keyword_approval_repo import SQLAlchemyKeywordApprovalRepository
from app.repositories.media_repo import SQLAlchemyMediaRepository
from app.repositories.scan_log_repo import SQLAlchemyScanLogRepository
from app.repositories.settings_repo import SQLAlchemySettingsRepository
from app.repositories.website_repo import SQLAlchemyWebsiteRepository
from app.repositories.website_source_repo import SQLAlchemyWebsiteSourceConfigRepository
from app.schemas.keyword_approval import ApproveContentRequest, RejectContentRequest
from app.services.ai.localai import LocalAiProvider
from app.services.content.extractor import ContentExtractionEngine
from app.services.content_approval_service import ContentApprovalService
from app.services.monitoring.health_service import HealthService
from app.services.scan_executor import ScanExecutorService
from app.services.scanner.security import FetchedResponse, SafeHttpFetcher
from app.services.scanner.url_normalizer import hash_url
from app.services.settings_service import SettingsService
from tests.test_phase6_1_editorial_mysql import _get_isolated_test_url


def _page_html(title: str, h1: str, body: str, *, og_type: str = "website") -> bytes:
    return (
        "<html><head>"
        f"<title>{title}</title>"
        f'<meta property="og:type" content="{og_type}"/>'
        f'<meta name="description" content="{title} detailed overview and guide."/>'
        "</head><body><main>"
        f"<h1>{h1}</h1><p>{body}</p>"
        "</main></body></html>"
    ).encode()


@pytest.mark.mysql
def test_full_scan_mysql_generates_localai_keywords_one_by_one_excluding_game_pages(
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
    domain = f"localai-kw-{suffix}.example.test"
    home_url = f"https://{domain}/"
    guide_url = f"https://{domain}/betting-guide"
    blog_url = f"https://{domain}/blog/odds-calculator-guide"
    game_url = f"https://{domain}/game/fortune-tiger"
    approved_url = f"https://{domain}/blog/approved-article"
    rejected_url = f"https://{domain}/rejected-landing"

    website_id: int | None = None
    provider_id: int | None = None
    localai_user_prompts: list[str] = []

    class _FakeFetcher(SafeHttpFetcher):
        def fetch(self, url: str, **_kwargs: object) -> FetchedResponse:
            clean = url.split("#", 1)[0]
            if clean.endswith("/robots.txt"):
                return FetchedResponse(
                    clean,
                    clean,
                    200,
                    {"content-type": "text/plain"},
                    f"User-agent: *\nAllow: /\nSitemap: https://{domain}/sitemap.xml\n".encode(),
                )
            if clean.endswith("/sitemap.xml"):
                xml = (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                    f"<url><loc>{home_url}</loc></url>"
                    f"<url><loc>{guide_url}</loc></url>"
                    f"<url><loc>{blog_url}</loc></url>"
                    f"<url><loc>{game_url}</loc></url>"
                    f"<url><loc>{approved_url}</loc></url>"
                    f"<url><loc>{rejected_url}</loc></url>"
                    "</urlset>"
                )
                return FetchedResponse(
                    clean, clean, 200, {"content-type": "application/xml"}, xml.encode()
                )
            if clean.rstrip("/") == home_url.rstrip("/"):
                return FetchedResponse(
                    home_url,
                    home_url,
                    200,
                    {"content-type": "text/html"},
                    _page_html(
                        "Manila Odds Portal Home",
                        "Manila Sports & Live Markets",
                        "Comprehensive sports betting odds and daily market guides. " * 10,
                    ),
                )
            if clean == guide_url:
                return FetchedResponse(
                    clean,
                    clean,
                    200,
                    {"content-type": "text/html"},
                    _page_html(
                        "Beginner Sports Betting Guide",
                        "Beginner Sports Betting Guide",
                        "Learn decimal odds, implied probability, and bankroll rules. " * 10,
                    ),
                )
            if clean == blog_url:
                return FetchedResponse(
                    clean,
                    clean,
                    200,
                    {"content-type": "text/html"},
                    _page_html(
                        "How to Use an Odds Calculator",
                        "Odds Calculator Strategy Guide",
                        "Convert fractional, American, and decimal payouts quickly. " * 10,
                        og_type="article",
                    ),
                )
            if clean == game_url:
                return FetchedResponse(
                    clean,
                    clean,
                    200,
                    {"content-type": "text/html"},
                    _page_html(
                        "Fortune Tiger Slots",
                        "Fortune Tiger",
                        "Provider: PG Soft. Play Fortune Tiger multiplier reels online. " * 10,
                    ),
                )
            if clean == approved_url:
                return FetchedResponse(
                    clean,
                    clean,
                    200,
                    {"content-type": "text/html"},
                    _page_html(
                        "Approved Reference Article",
                        "Approved Reference Article",
                        "Existing approved evergreen reference post text unchanged. " * 10,
                        og_type="article",
                    ),
                )
            if clean == rejected_url:
                return FetchedResponse(
                    clean,
                    clean,
                    200,
                    {"content-type": "text/html"},
                    _page_html(
                        "Old Rejected Landing",
                        "Old Rejected Landing",
                        "Temporary landing campaign kept rejected across scans. " * 10,
                    ),
                )
            return FetchedResponse(clean, clean, 404, {"content-type": "text/html"}, b"Not found")

    def _mock_localai_request(
        _self: LocalAiProvider, base_url: str, method: str, path: str, **kwargs: object
    ) -> httpx.Response:
        assert method == "POST" and path == "/chat/completions"
        prompt = str(kwargs["json"]["messages"][1]["content"])  # type: ignore[index]
        localai_user_prompts.append(prompt)
        if f"Page URL: {blog_url}\n" in prompt:
            payload = {
                "focus_keyphrase": "Sports Odds Calculator Guide",
                "secondary_keywords": [
                    "Decimal to American odds converter",
                    "Implied probability formula",
                    "Parlay payout calculator",
                ],
            }
        elif f"Page URL: {guide_url}\n" in prompt:
            payload = {
                "focus_keyphrase": "Sports Betting Beginner Guide",
                "secondary_keywords": [
                    "Understanding decimal odds",
                    "Implied probability basics",
                    "Safe stake sizing rules",
                ],
            }
        else:
            payload = {
                "focus_keyphrase": "Manila Sports Odds Portal",
                "secondary_keywords": [
                    "Daily live sports markets",
                    "Odds comparison hub",
                ],
            }
        return httpx.Response(
            200,
            json={
                "model": "qwen3.8-9b-q4",
                "usage": {"prompt_tokens": 45, "completion_tokens": 22, "total_tokens": 67},
                "choices": [{"message": {"content": json.dumps(payload)}}],
            },
            request=httpx.Request("POST", f"{base_url}{path}"),
        )

    monkeypatch.setattr(LocalAiProvider, "_request", _mock_localai_request)

    try:
        with sessions() as db:
            provider = AiProvider(
                name=f"LocalAI Test {suffix}",
                provider_type="localai",
                base_url="http://127.0.0.1:8081/v1",
                selected_model="qwen3.8-9b-q4",
                is_active=True,
                generation_enabled=True,
                is_default=False,
            )
            db.add(provider)
            site = Website(
                name=f"LocalAI Scan Site {suffix}",
                brand_name=f"LocalAI Brand {suffix}",
                domain=domain,
                status="active",
                sitemap_url=f"https://{domain}/sitemap.xml",
                discovery_method="sitemap",
            )
            db.add(site)
            db.commit()
            provider_id = provider.id
            website_id = site.id

            # Pre-seed approved and rejected items BEFORE running full scan
            content_repo = SQLAlchemyContentRepository(db)
            kw_repo = SQLAlchemyKeywordApprovalRepository(db)
            ai_repo = SQLAlchemyAiRepository(db)
            activity_repo = SQLAlchemyActivityLogRepository(db)
            approval_svc = ContentApprovalService(
                settings=settings,
                keyword_approval_repo=kw_repo,
                content_repo=content_repo,
                website_repo=SQLAlchemyWebsiteRepository(db),
                media_repo=SQLAlchemyMediaRepository(db),
                activity_repo=activity_repo,
                ai_repo=ai_repo,
            )

            fetcher = _FakeFetcher(settings=settings)
            extractor = ContentExtractionEngine(settings=settings)
            appr_ext = extractor.extract_from_html(
                fetcher.fetch(approved_url).text,
                page_url=approved_url,
                domain=domain,
                default_language="en",
            )
            rej_ext = extractor.extract_from_html(
                fetcher.fetch(rejected_url).text,
                page_url=rejected_url,
                domain=domain,
                default_language="en",
            )
            pre_approved = content_repo.create(
                {
                    "website_id": site.id,
                    "content_type": "blog_post",
                    "classification_method": "path",
                    "url": approved_url,
                    "canonical_url": approved_url,
                    "url_hash": hash_url(approved_url),
                    "title": appr_ext.title,
                    "h1_text": appr_ext.h1_text,
                    "meta_description": appr_ext.meta_description,
                    "extracted_content": appr_ext.extracted_content,
                    "markdown_content": appr_ext.markdown_content,
                    "optimized_context": appr_ext.optimized_context,
                    "content_hash": appr_ext.content_hash,
                    "word_count": appr_ext.word_count,
                    "extraction_status": "extracted",
                    "status": "extracted",
                    "is_historical_baseline": True,
                }
            )
            pre_rejected = content_repo.create(
                {
                    "website_id": site.id,
                    "content_type": "page",
                    "classification_method": "path",
                    "url": rejected_url,
                    "canonical_url": rejected_url,
                    "url_hash": hash_url(rejected_url),
                    "title": rej_ext.title,
                    "h1_text": rej_ext.h1_text,
                    "meta_description": rej_ext.meta_description,
                    "extracted_content": rej_ext.extracted_content,
                    "markdown_content": rej_ext.markdown_content,
                    "optimized_context": rej_ext.optimized_context,
                    "content_hash": rej_ext.content_hash,
                    "word_count": rej_ext.word_count,
                    "extraction_status": "extracted",
                    "status": "extracted",
                    "is_historical_baseline": True,
                }
            )
            approval_svc.approve_content(
                pre_approved.id,
                ApproveContentRequest(
                    focus_keyphrase="Locked Approved Focus",
                    secondary_keywords=["Locked Secondary Term"],
                    trigger_auto_generation=False,
                ),
                user_id=None,
                ip_address=None,
            )
            approval_svc.reject_content(
                pre_rejected.id,
                RejectContentRequest(rejection_reason="Unwanted landing"),
                user_id=None,
                ip_address=None,
            )

            executor = ScanExecutorService(
                settings=settings,
                website_repo=SQLAlchemyWebsiteRepository(db),
                source_config_repo=SQLAlchemyWebsiteSourceConfigRepository(db),
                content_repo=content_repo,
                scan_log_repo=SQLAlchemyScanLogRepository(db),
                media_repo=SQLAlchemyMediaRepository(db),
                activity_repo=activity_repo,
                health_service=HealthService(settings=settings),
                settings_service=SettingsService(
                    settings=settings,
                    settings_repo=SQLAlchemySettingsRepository(db),
                    activity_repo=activity_repo,
                ),
                fetcher=fetcher,
                dispatcher=lambda _scan_id: None,
                approval_service=approval_svc,
            )

            scan = executor.enqueue_scan(
                site.id, scan_mode="full", trigger_type="manual", dispatch=False
            )
            finished = executor.execute_scan(scan.id)
            assert finished.status == "completed"

            # Expect exactly 3 sequential LocalAI calls: home_url, guide_url, blog_url
            assert len(localai_user_prompts) == 3
            assert all(game_url not in p for p in localai_user_prompts)
            assert all(approved_url not in p for p in localai_user_prompts)
            assert all(rejected_url not in p for p in localai_user_prompts)

            # Verify one-by-one isolation: each prompt contains only 1 Page URL line
            for prompt in localai_user_prompts:
                url_lines = [line for line in prompt.splitlines() if line.startswith("Page URL: ")]
                assert len(url_lines) == 1

            contents = {
                row.canonical_url.rstrip("/"): row
                for row in content_repo.list_for_website(site.id, limit=None)
            }

            home_kw = kw_repo.get_keyword_by_content_id(contents[home_url.rstrip("/")].id)
            assert home_kw is not None
            assert home_kw.focus_keyphrase == "Manila Sports Odds Portal"
            assert home_kw.keyword_generation_method == "localai"
            assert home_kw.suggestion_source == "localai_assisted"
            assert home_kw.keyword_model == "qwen3.8-9b-q4"
            assert home_kw.approval_status == "pending_review"
            assert home_kw.is_admin_locked is False

            guide_kw = kw_repo.get_keyword_by_content_id(contents[guide_url].id)
            assert guide_kw is not None
            assert guide_kw.focus_keyphrase == "Sports Betting Beginner Guide"
            assert guide_kw.secondary_keywords_json == [
                "Understanding decimal odds",
                "Implied probability basics",
                "Safe stake sizing rules",
            ]
            assert len(kw_repo.list_keyword_revisions(guide_kw.id)) >= 2

            blog_kw = kw_repo.get_keyword_by_content_id(contents[blog_url].id)
            assert blog_kw is not None
            assert blog_kw.focus_keyphrase == "Sports Odds Calculator Guide"
            assert blog_kw.keyword_generation_method == "localai"

            # Game page MUST remain template-generated and uncalled by LocalAI
            game_row = contents[game_url]
            assert game_row.content_type == "game_page"
            game_kw = kw_repo.get_keyword_by_content_id(game_row.id)
            assert game_kw is not None
            assert game_kw.keyword_generation_method == "template"
            assert game_kw.suggestion_source == "template_generated"

            # Approved item remains preserved
            app_kw = kw_repo.get_keyword_by_content_id(contents[approved_url].id)
            assert app_kw is not None
            assert app_kw.focus_keyphrase == "Locked Approved Focus"

            # Prompt logs recorded for all 3 unapproved non-game calls
            logs, total_logs = ai_repo.list_logs(
                website_id=site.id,
                task_type="keyword_refinement",
                page=1,
                page_size=20,
            )
            assert total_logs == 3
            assert all(log.status == "succeeded" for log in logs)
    finally:
        with sessions() as db:
            if website_id is not None:
                db.execute(delete(AiGenerationLog).where(AiGenerationLog.website_id == website_id))
                db.execute(delete(ActivityLog).where(ActivityLog.message.contains(suffix)))
                db.execute(delete(WebsiteScanLog).where(WebsiteScanLog.website_id == website_id))
                db.execute(
                    delete(WebsiteDiscoverySource).where(
                        WebsiteDiscoverySource.website_id == website_id
                    )
                )
                app_ids = list(
                    db.scalars(
                        select(ContentApproval.id).where(ContentApproval.website_id == website_id)
                    )
                )
                if app_ids:
                    db.execute(
                        delete(ContentApprovalHistory).where(
                            ContentApprovalHistory.content_approval_id.in_(app_ids)
                        )
                    )
                kw_ids = list(
                    db.scalars(
                        select(ContentKeyword.id).where(ContentKeyword.website_id == website_id)
                    )
                )
                if kw_ids:
                    db.execute(
                        delete(ContentKeywordRevision).where(
                            ContentKeywordRevision.content_keyword_id.in_(kw_ids)
                        )
                    )
                db.execute(delete(ContentApproval).where(ContentApproval.website_id == website_id))
                db.execute(delete(ContentKeyword).where(ContentKeyword.website_id == website_id))
                db.execute(delete(WebsiteContent).where(WebsiteContent.website_id == website_id))
                db.execute(delete(Website).where(Website.id == website_id))
            if provider_id is not None:
                db.execute(delete(AiProvider).where(AiProvider.id == provider_id))
            db.commit()
    engine.dispose()
