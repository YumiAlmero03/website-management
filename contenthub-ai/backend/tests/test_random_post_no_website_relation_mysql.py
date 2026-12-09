"""Isolated MySQL tests ensuring random posts never relate to any website."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.database import create_mysql_engine
from app.models.ai_generation_job import AiGenerationJob
from app.models.ai_generation_log import AiGenerationLog
from app.models.ai_provider import AiProvider
from app.models.ai_response_cache import AiResponseCache
from app.models.base import utc_now_naive
from app.models.content_approval import ContentApproval
from app.models.content_keyword import ContentKeyword
from app.models.content_source import ContentSource, ContentSourceItem
from app.models.editorial import (
    EditorialArticle,
    EditorialArticleRevision,
    EditorialArticleSource,
    EditorialPlan,
    EditorialTopic,
)
from app.models.medium import Medium, MediumPlatform, MediumReservation, WebsiteMediumAssignment
from app.models.platform import Platform
from app.models.social_post import SocialPost, SocialPostRevision
from app.models.social_profile import SocialProfile
from app.models.website import Website
from app.models.website_content import WebsiteContent
from app.models.website_knowledge_profile import WebsiteKnowledgeProfile
from app.repositories.activity_log_repo import SQLAlchemyActivityLogRepository
from app.repositories.ai_repo import SQLAlchemyAiRepository
from app.repositories.category_repo import SQLAlchemyWebsiteCategoryRepository
from app.repositories.content_repo import SQLAlchemyContentRepository
from app.repositories.editorial_repo import SQLAlchemyEditorialRepository
from app.repositories.keyword_approval_repo import SQLAlchemyKeywordApprovalRepository
from app.repositories.settings_repo import SQLAlchemySettingsRepository
from app.repositories.social_post_repo import SQLAlchemySocialPostRepository
from app.repositories.social_profile_repo import SQLAlchemySocialProfileRepository
from app.repositories.website_repo import SQLAlchemyWebsiteRepository
from app.schemas.medium import MediumCreate
from app.services.ai.generation_service import AiGenerationService
from app.services.ai.localai import LocalAiProvider, LocalAiRandomTopicItem
from app.services.ai.provider import ProviderGenerationResult
from app.services.editorial.editorial_service import EditorialService
from app.services.medium_scheduling import MANILA, calendar_period_window
from app.services.mediums import MediumService
from app.services.monitoring.health_service import HealthService
from app.services.scanner.security import SafeHttpFetcher
from app.services.seo.analysis import normalize_keyword
from app.services.settings_service import SettingsService
from tests.test_phase6_1_editorial_mysql import _get_isolated_test_url


def _cleanup(
    engine,
    *,
    website_ids: list[int],
    medium_ids: list[int],
    source_id: int | None,
    provider_id: int | None,
) -> None:
    with engine.begin() as conn:
        if website_ids:
            post_ids = list(
                conn.scalars(select(SocialPost.id).where(SocialPost.website_id.in_(website_ids)))
            )
            if post_ids:
                conn.execute(
                    delete(SocialPostRevision).where(
                        SocialPostRevision.social_post_id.in_(post_ids)
                    )
                )
            article_ids = list(
                conn.scalars(
                    select(EditorialArticle.id).where(
                        EditorialArticle.website_id.in_(website_ids)
                    )
                )
            )
            if article_ids:
                conn.execute(
                    delete(EditorialArticleSource).where(
                        EditorialArticleSource.article_id.in_(article_ids)
                    )
                )
                conn.execute(
                    delete(EditorialArticleRevision).where(
                        EditorialArticleRevision.article_id.in_(article_ids)
                    )
                )
            conn.execute(delete(AiResponseCache).where(AiResponseCache.website_id.in_(website_ids)))
            conn.execute(
                delete(AiGenerationLog).where(AiGenerationLog.website_id.in_(website_ids))
            )
            conn.execute(
                delete(AiGenerationJob).where(AiGenerationJob.website_id.in_(website_ids))
            )
            conn.execute(
                delete(EditorialArticle).where(EditorialArticle.website_id.in_(website_ids))
            )
            conn.execute(
                delete(EditorialTopic).where(EditorialTopic.website_id.in_(website_ids))
            )
            conn.execute(delete(EditorialPlan).where(EditorialPlan.website_id.in_(website_ids)))
            conn.execute(delete(SocialPost).where(SocialPost.website_id.in_(website_ids)))
            conn.execute(delete(SocialProfile).where(SocialProfile.website_id.in_(website_ids)))
            conn.execute(
                delete(MediumReservation).where(MediumReservation.website_id.in_(website_ids))
            )
            conn.execute(
                delete(WebsiteMediumAssignment).where(
                    WebsiteMediumAssignment.website_id.in_(website_ids)
                )
            )
            conn.execute(delete(ContentKeyword).where(ContentKeyword.website_id.in_(website_ids)))
            conn.execute(
                delete(ContentApproval).where(ContentApproval.website_id.in_(website_ids))
            )
            conn.execute(
                delete(WebsiteContent).where(WebsiteContent.website_id.in_(website_ids))
            )
            conn.execute(
                delete(WebsiteKnowledgeProfile).where(
                    WebsiteKnowledgeProfile.website_id.in_(website_ids)
                )
            )
        if medium_ids:
            m_post_ids = list(
                conn.scalars(
                    select(SocialPost.id)
                    .join(SocialProfile, SocialProfile.id == SocialPost.social_profile_id)
                    .where(SocialProfile.medium_id.in_(medium_ids))
                )
            )
            if m_post_ids:
                conn.execute(
                    delete(SocialPostRevision).where(
                        SocialPostRevision.social_post_id.in_(m_post_ids)
                    )
                )
                conn.execute(delete(SocialPost).where(SocialPost.id.in_(m_post_ids)))
            conn.execute(delete(SocialProfile).where(SocialProfile.medium_id.in_(medium_ids)))
            conn.execute(delete(EditorialTopic).where(EditorialTopic.medium_id.in_(medium_ids)))
            conn.execute(delete(EditorialPlan).where(EditorialPlan.medium_id.in_(medium_ids)))
            conn.execute(
                delete(MediumReservation).where(MediumReservation.medium_id.in_(medium_ids))
            )
            conn.execute(
                delete(WebsiteMediumAssignment).where(
                    WebsiteMediumAssignment.medium_id.in_(medium_ids)
                )
            )
            conn.execute(delete(Medium).where(Medium.id.in_(medium_ids)))
        if website_ids:
            conn.execute(delete(Website).where(Website.id.in_(website_ids)))
        if source_id is not None:
            conn.execute(
                delete(ContentSourceItem).where(ContentSourceItem.source_id == source_id)
            )
            conn.execute(delete(ContentSource).where(ContentSource.id == source_id))
        if provider_id is not None:
            conn.execute(delete(AiProvider).where(AiProvider.id == provider_id))


@pytest.mark.mysql
def test_random_posts_ignore_website_brands_keywords_and_seo_domain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, url = _get_isolated_test_url()
    engine = create_mysql_engine(settings=settings, url_override=url)
    label = uuid4().hex[:8]
    website_ids: list[int] = []
    medium_ids: list[int] = []
    source_id: int | None = None
    ai_provider_id: int | None = None

    captured_random_prompts: list[tuple[str, str]] = []
    captured_topic_prompts: list[tuple[str, str]] = []
    captured_article_prompts: list[tuple[str, str]] = []

    def _fake_random(self, **kwargs):
        captured_random_prompts.append(
            (kwargs.get("system_instruction", ""), kwargs.get("user_prompt", ""))
        )
        count = max(1, int(kwargs.get("count") or 1))
        return [
            LocalAiRandomTopicItem(
                title=f"Global Tech Roundup #{idx + 1} ({label})",
                caption=f"Independent summary of tech digest updates #{idx + 1}.",
                angle="Neutral industry commentary",
            )
            for idx in range(count)
        ]

    def _fake_topics(self, **kwargs):
        captured_topic_prompts.append(
            (kwargs.get("system_instruction", ""), kwargs.get("user_prompt", ""))
        )
        return []

    def _fake_article(self, **kwargs):
        captured_article_prompts.append(
            (kwargs.get("system_instruction", ""), kwargs.get("user_prompt", ""))
        )
        para = "<p>Developer tooling continues evolving with open standards and fast runtimes. </p>"
        body = "<h1>Independent Tech Roundup</h1>" + (para * 30)
        return ProviderGenerationResult(
            raw_text=json.dumps(
                {
                    "title": "Independent Tech Roundup",
                    "seo_title": "Independent Tech Roundup Overview",
                    "meta_description": (
                        "Summary of recent open-source runtime updates and community milestones."
                    ),
                    "body_html": body,
                }
            ),
            model_name="test-localai",
            latency_ms=42,
            measured_input_tokens=100,
            measured_output_tokens=200,
            total_measured_tokens=300,
            raw_usage_available=True,
        )

    monkeypatch.setattr(LocalAiProvider, "generate_random_topics", _fake_random)
    monkeypatch.setattr(LocalAiProvider, "generate_topics", _fake_topics)
    monkeypatch.setattr(LocalAiProvider, "generate_article", _fake_article)

    with Session(engine, expire_on_commit=False) as db:
        fetcher = SafeHttpFetcher(settings=settings)
        try:
            sg77 = Website(
                name=f"sg77-{label}",
                brand_name=f"sg77Brand-{label}",
                domain=f"sg77-{label}.example.test",
                brand_description=f"Online slots portal sg77-{label}",
                writing_guidelines=f"Always mention sg77-{label} promotions.",
                ai_instructions=f"Promote sg77-{label} bonus codes.",
                target_keywords=[f"sg77slots-{label}", f"sg77bonus-{label}"],
                status="active",
            )
            bygame = Website(
                name=f"bygame-{label}",
                brand_name=f"bygameBrand-{label}",
                domain=f"bygame-{label}.example.test",
                brand_description=f"Live casino hub bygame-{label}",
                writing_guidelines=f"Always promote bygame-{label} jackpots.",
                ai_instructions=f"Highlight bygame-{label} VIP links.",
                target_keywords=[f"bygamecasino-{label}", f"bygamevip-{label}"],
                status="active",
            )
            db.add_all([sg77, bygame])
            db.flush()
            website_ids.extend([sg77.id, bygame.id])

            for site, brand_label in [(sg77, "sg77"), (bygame, "bygame")]:
                db.add(
                    WebsiteKnowledgeProfile(
                        website_id=site.id,
                        brand_name=f"{brand_label}Knowledge-{label}",
                        primary_language="en",
                        business_overview=f"Secret brand profile for {brand_label}-{label}.",
                        administrator_notes=f"Internal {brand_label}-{label} notes.",
                        profile_version=1,
                    )
                )
                page_url = f"https://{site.domain}/slots"
                page_hash = hashlib.sha256(page_url.encode("utf-8")).hexdigest()[:64]
                wc = WebsiteContent(
                    website_id=site.id,
                    url=page_url,
                    canonical_url=page_url,
                    url_hash=page_hash,
                    title=f"{brand_label} Slots Guide",
                    content_type="article",
                    word_count=150,
                    extracted_content=f"{brand_label} slots content " * 20,
                    content_hash=page_hash,
                    extraction_status="extracted",
                )
                db.add(wc)
                db.flush()
                db.add(
                    ContentApproval(
                        website_id=site.id,
                        website_content_id=wc.id,
                        submitted_content_hash=page_hash,
                        status="approved",
                    )
                )
                db.add(
                    ContentKeyword(
                        website_id=site.id,
                        website_content_id=wc.id,
                        focus_keyphrase=f"{brand_label} secret keyphrase {label}",
                        focus_keyphrase_norm=normalize_keyword(
                            f"{brand_label} secret keyphrase {label}"
                        ),
                        approval_status="approved",
                    )
                )

            provider = AiProvider(
                name=f"localai-{label}",
                provider_type="localai",
                base_url="http://127.0.0.1:8081/v1",
                selected_model="test-localai",
                is_active=True,
                is_default=True,
                generation_enabled=True,
            )
            db.add(provider)
            db.flush()
            ai_provider_id = provider.id

            source = ContentSource(
                name=f"Open Source Wire {label}",
                source_type="manual_reference",
                usage_modes=["use_reference"],
                instructions="Cover general web engineering milestones with no brand ties.",
            )
            db.add(source)
            db.flush()
            source_id = source.id
            src_item = ContentSourceItem(
                source_id=source.id,
                source_url=f"https://opensource.example.test/post-{label}",
                original_id=f"item-{label}",
                identity_hash=hashlib.sha256(label.encode()).hexdigest()[:64],
                title=f"Runtime Release Digest {label}",
                extracted_text="Neutral open-source benchmark updates.",
                published_at=utc_now_naive(),
                content_hash=hashlib.sha256(f"body-{label}".encode()).hexdigest()[:64],
                retrieval_method="manual",
            )
            db.add(src_item)
            db.flush()

            tg_plat = db.scalar(
                select(MediumPlatform).where(
                    MediumPlatform.category == "editorial", MediumPlatform.key == "telegraph"
                )
            )
            fb_plat = db.scalar(
                select(MediumPlatform).where(
                    MediumPlatform.category == "social", MediumPlatform.key == "facebook"
                )
            )
            fb_native = db.scalar(select(Platform).where(Platform.platform_key == "facebook"))
            assert tg_plat is not None and fb_plat is not None and fb_native is not None

            medium_service = MediumService(db)
            tg_med = medium_service.create_medium(
                MediumCreate(
                    platform_id=tg_plat.id,
                    account_name=f"Curious Telegraph {label}",
                    ai_instructions="Neutral editorial updates",
                    backlink_post_count=0,
                    backlink_post_frequency="daily",
                    random_post_count=1,
                    random_post_frequency="daily",
                )
            )
            fb_med = medium_service.create_medium(
                MediumCreate(
                    platform_id=fb_plat.id,
                    account_name=f"Community FB {label}",
                    ai_instructions="Neutral community engagement",
                    backlink_post_count=0,
                    backlink_post_frequency="weekly",
                    random_post_count=2,
                    random_post_frequency="weekly",
                )
            )
            medium_ids.extend([tg_med.id, fb_med.id])

            db.add(
                SocialProfile(
                    website_id=sg77.id,
                    platform_id=fb_native.id,
                    medium_id=fb_med.id,
                    profile_name=f"Community FB {label}",
                    publishing_method="manual",
                    is_active=True,
                    generation_enabled=True,
                )
            )
            db.commit()

            editorial_repo = SQLAlchemyEditorialRepository(db)
            website_repo = SQLAlchemyWebsiteRepository(db)
            ai_repo = SQLAlchemyAiRepository(db)
            activity_repo = SQLAlchemyActivityLogRepository(db)
            ai_service = AiGenerationService(
                settings=settings,
                ai_repo=ai_repo,
                website_repo=website_repo,
                category_repo=SQLAlchemyWebsiteCategoryRepository(db),
                content_repo=SQLAlchemyContentRepository(db),
                social_profile_repo=SQLAlchemySocialProfileRepository(db),
                social_post_repo=SQLAlchemySocialPostRepository(db),
                activity_repo=activity_repo,
                health_service=HealthService(settings=settings),
                settings_service=SettingsService(
                    settings=settings,
                    settings_repo=SQLAlchemySettingsRepository(db),
                    activity_repo=activity_repo,
                ),
                provider_client=object(),
                dispatcher=lambda _job_id: None,
                keyword_approval_repo=SQLAlchemyKeywordApprovalRepository(db),
                editorial_repo=editorial_repo,
            )
            ai_service._guardian_allows = lambda: (True, "healthy")

            ed_service = EditorialService(
                settings=settings,
                website_repo=website_repo,
                content_repo=SQLAlchemyContentRepository(db),
                keyword_repo=SQLAlchemyKeywordApprovalRepository(db),
                editorial_repo=editorial_repo,
                fetcher=fetcher,
                medium_service=medium_service,
                ai_repo=ai_repo,
                ai_generation_service=ai_service,
            )

            # 1. suggest_topics for random_post omits website brands/keywords and uses sources
            suggested = ed_service.suggest_topics(
                sg77.id, post_type="random_post", medium_id=tg_med.id, count=3
            )
            assert captured_topic_prompts
            sys_p, usr_p = captured_topic_prompts[0]
            forbidden_tokens = [
                f"sg77-{label}",
                f"sg77Brand-{label}",
                f"bygame-{label}",
                f"bygameBrand-{label}",
                f"sg77slots-{label}",
                f"bygamecasino-{label}",
                f"sg77 secret keyphrase {label}",
            ]
            for tok in forbidden_tokens:
                assert tok not in sys_p
                assert tok not in usr_p
            assert suggested["items"]
            assert all(item["post_type"] == "random_post" for item in suggested["items"])
            assert all(item["target_url"] is None for item in suggested["items"])
            assert all(item["focus_keyphrase"] == "" for item in suggested["items"])
            assert all("Open Source Wire" in item["title"] for item in suggested["items"])

            # 2. generate_weekly_plan creates random posts once per medium (not once per site)
            captured_random_prompts.clear()
            base_mon, _ = calendar_period_window(
                datetime.now(MANILA).date() + timedelta(days=7), "weekly"
            )
            plan_res = ed_service.generate_weekly_plan(
                starts_at=base_mon.replace(tzinfo=UTC),
                ends_at=(base_mon + timedelta(days=7) - timedelta(seconds=1)).replace(tzinfo=UTC),
                website_id=None,
                user_id=None,
            )
            assert plan_res["editorial_random_created"] == 7
            assert plan_res["social_random_created"] == 2
            # Chunked calls per medium (never scaled by N websites)
            assert 2 <= len(captured_random_prompts) <= 6
            for rand_sys, rand_usr in captured_random_prompts:
                for tok in forbidden_tokens:
                    assert tok not in rand_sys
                    assert tok not in rand_usr

            random_topics = list(
                db.scalars(
                    select(EditorialTopic).where(
                        EditorialTopic.medium_id == tg_med.id,
                        EditorialTopic.post_type == "random_post",
                    )
                )
            )
            assert len(random_topics) == 7
            assert all(t.focus_keyphrase == "" and t.target_url is None for t in random_topics)
            # Weekly random editorial topics stay under a single carrier (not alternating sites)
            assert len({t.website_id for t in random_topics}) == 1

            # 3. Generating an approved random topic sends ZERO website knowledge/guidelines
            target_topic = random_topics[0]
            ed_service.update_topic(
                target_topic.website_id, target_topic.id, {"status": "approved"}
            )
            article = ed_service.create_article(
                target_topic.website_id, target_topic.id, user_id=None
            )
            job = ai_service.enqueue_article_generation(
                target_topic.website_id,
                article.id,
                provider_id=provider.id,
                user_id=None,
                ip_address=None,
                dispatch=False,
            )
            claimed = db.get(AiGenerationJob, job.id)
            claimed.status = "processing"
            claimed.worker_id = "test-worker"
            claimed.attempt_count = 1
            db.commit()

            site_carrier = db.get(Website, target_topic.website_id)
            ai_service._execute_article_generation_job(claimed, site_carrier)
            assert len(captured_article_prompts) == 1
            art_sys, art_usr = captured_article_prompts[0]
            parsed_ctx = json.loads(art_usr)
            assert parsed_ctx["website_knowledge"] == ""
            assert parsed_ctx["website_guidelines"] == ""
            assert parsed_ctx["website_ai_instructions"] == ""
            assert parsed_ctx["approved_website_keywords"] == []
            assert parsed_ctx["approved_internal_links"] == []
            assert parsed_ctx["editorial_settings"] == "{}"
            assert parsed_ctx["tone"] == ""
            for tok in forbidden_tokens:
                assert tok not in art_sys
                assert tok not in art_usr

            # 4. SEO validation skips internal links check for random posts
            val = ed_service.validate_article(target_topic.website_id, article.id)
            links_check = next(c for c in val["checks"] if c["name"] == "internal_links")
            assert links_check["status"] == "not_applicable"
        finally:
            fetcher.close()
            db.close()
            _cleanup(
                engine,
                website_ids=website_ids,
                medium_ids=medium_ids,
                source_id=source_id,
                provider_id=ai_provider_id,
            )
            engine.dispose()
