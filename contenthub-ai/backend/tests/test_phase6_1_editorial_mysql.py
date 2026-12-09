import hashlib
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError
from app.database import create_mysql_engine
from app.models.ai_provider import AiProvider
from app.models.base import utc_now_naive
from app.models.content_approval import ContentApproval
from app.models.content_keyword import ContentKeyword
from app.models.content_source import ContentSource, ContentSourceItem
from app.models.editorial import EditorialArticle, EditorialPlan, EditorialTopic
from app.models.medium import Medium, MediumManualTask, MediumPlatform, MediumReservation
from app.models.platform import Platform
from app.models.publishing import PublishingLog, PublishingSchedule
from app.models.social_post import SocialPost, SocialPostRevision
from app.models.social_profile import SocialProfile
from app.models.website import Website
from app.models.website_content import WebsiteContent
from app.repositories.content_repo import SQLAlchemyContentRepository
from app.repositories.editorial_repo import SQLAlchemyEditorialRepository
from app.repositories.keyword_approval_repo import SQLAlchemyKeywordApprovalRepository
from app.repositories.website_repo import SQLAlchemyWebsiteRepository
from app.schemas.medium import MediumCreate
from app.services.ai.localai import (
    LocalAiProvider,
    LocalAiRandomTopicItem,
    LocalAiTopicSuggestion,
)
from app.services.automation_handlers import HandlerRegistry
from app.services.editorial.editorial_service import EditorialService
from app.services.medium_scheduling import MANILA, calendar_period_window
from app.services.mediums import MediumService
from app.services.scanner.security import SafeHttpFetcher
from app.services.seo.analysis import normalize_keyword
from tests.test_mysql_live import _get_isolated_test_url


@pytest.mark.mysql
def test_random_automation_creates_a_source_topic_and_respects_medium_capacity() -> None:
    settings, url = _get_isolated_test_url()
    engine = create_mysql_engine(settings=settings, url_override=url)
    label = f"phase61-plan-{uuid4().hex[:10]}"
    with Session(engine, expire_on_commit=False) as db:
        source = ContentSource(
            name=label,
            source_type="manual_reference",
            usage_modes=["use_reference"],
        )
        site = Website(name=label, brand_name=label, domain=f"{label}.example.test")
        db.add_all([site, source])
        db.flush()
        for index in range(2):
            db.add(
                ContentSourceItem(
                    source_id=source.id,
                    source_url=f"https://example.test/reference/{index}",
                    original_id=str(index),
                    identity_hash=f"identity-{index}",
                    title=f"Verified reference {index}",
                    extracted_text="A verified example fact.",
                    published_at=utc_now_naive(),
                    content_hash=f"hash-{index}",
                    retrieval_method="manual",
                )
            )
        platform_id = db.scalar(
            select(MediumPlatform.id).where(
                MediumPlatform.category == "editorial",
                MediumPlatform.key == "custom",
            )
        )
        assert platform_id is not None
        medium_service = MediumService(db)
        medium = medium_service.create_medium(
            MediumCreate(
                account_name=label,
                platform_id=platform_id,
                ai_instructions="Make it technical",
                assigned_website_ids=[site.id],
                random_posts_per_day=1,
                random_posts_per_month=1,
            )
        )
        fetcher = SafeHttpFetcher(settings=settings)
        try:
            registry = HandlerRegistry(settings, db)
            assert registry.readiness("random_prepare", site.id)["ready"]
            assert registry.execute("random_prepare", site.id, run_id=1)["succeeded"] == 1
            topic = db.scalar(select(EditorialTopic).where(EditorialTopic.website_id == site.id))
            assert topic is not None and topic.medium_id == medium.id
            assert topic.post_type == "random_post" and topic.target_url is None
            assert topic.source_item_id and topic.content_source_id == source.id

            repo = SQLAlchemyEditorialRepository(db)
            assert repo.topic_reference_is_current(topic)
            dest = repo.destination_instructions(topic)
            assert dest is not None and dest["medium_ai_instructions"] == "Make it technical"
            now = datetime.now(UTC)
            service = EditorialService(
                settings=settings,
                website_repo=SQLAlchemyWebsiteRepository(db),
                content_repo=SQLAlchemyContentRepository(db),
                keyword_repo=SQLAlchemyKeywordApprovalRepository(db),
                editorial_repo=repo,
                fetcher=fetcher,
                medium_service=medium_service,
            )
            topic = service.update_topic(site.id, topic.id, {"status": "approved"})
            article = service.create_article(site.id, topic.id, user_id=None)
            assert service.create_article(site.id, topic.id, user_id=None).id == article.id
            assert len(repo.list_sources(article.id)) == 1
            slots = medium_service.posting_targets(medium.id, day=topic.target_publish_at.date())
            assert slots.random_post.monthly.remaining == 0
            assert slots.backlink_post.monthly.planned == 0
            earlier = service.update_topic(site.id, topic.id, {"status": "archived"})
            assert db.get(MediumReservation, earlier.reservation_id).status == "cancelled"
            plan = service.generate_plan(
                site.id,
                plan_type="weekly",
                starts_at=now + timedelta(minutes=5),
                ends_at=now + timedelta(hours=1),
                article_count=1,
                user_id=None,
                medium_id=medium.id,
                post_type="random_post",
            )
            assert len(plan["topics"]) == 1
        finally:
            fetcher.close()
            db.rollback()
            for model in (EditorialArticle, EditorialTopic, EditorialPlan, MediumReservation):
                db.execute(delete(model).where(model.website_id == site.id))
            db.execute(delete(ContentSourceItem).where(ContentSourceItem.source_id == source.id))
            db.execute(delete(ContentSource).where(ContentSource.id == source.id))
            db.execute(delete(Medium).where(Medium.id == medium.id))
            db.execute(delete(Website).where(Website.id == site.id))
            db.commit()
    engine.dispose()


@pytest.mark.mysql
def test_unified_weekly_plan_generates_random_and_backlink_across_mediums(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, url = _get_isolated_test_url()
    engine = create_mysql_engine(settings=settings, url_override=url)
    label = f"phase61-weekly-{uuid4().hex[:10]}"
    website_id: int | None = None
    medium_ids: list[int] = []
    platform_ids: list[int] = []
    ai_provider_id: int | None = None
    source_id: int | None = None
    source_tag = f"src-{uuid4().hex[:8]}"

    def _fake_localai(self, **kwargs):
        count = max(1, int(kwargs.get("count") or 1))
        return [
            LocalAiRandomTopicItem(
                title=f"Source Insight {idx + 1}: {source_tag}",
                caption=f"Practical workflow digest from {source_tag}.",
                angle="Educational spotlight",
            )
            for idx in range(count)
        ]

    def _fake_localai_topics(self, **_kwargs):
        return [
            LocalAiTopicSuggestion(
                title=f"LocalAI Topic: Deep Dive {label}",
                focus_keyphrase=f"deep dive {label}",
                secondary_keywords=["architecture", "scaling"],
                content_category="Engineering",
                caption=f"LocalAI tailored summary for {label}.",
                angle="Practical technical walkthrough",
            )
        ]

    monkeypatch.setattr(LocalAiProvider, "generate_random_topics", _fake_localai)
    monkeypatch.setattr(LocalAiProvider, "generate_topics", _fake_localai_topics)

    with Session(engine, expire_on_commit=False) as db:
        site = Website(
            name=label,
            brand_name=label,
            domain=f"{label}.example.test",
            status="active",
            target_keywords=["cloud architecture", "fastapi guide"],
        )
        db.add(site)
        db.flush()
        website_id = site.id

        page_url = f"https://{label}.example.test/guides/cloud"
        page_url_2 = f"https://{label}.example.test/guides/mesh"
        contents_created: list[WebsiteContent] = []
        for u, t, kw in [
            (page_url, "Cloud Architecture Guide", "cloud architecture guide"),
            (page_url_2, "Service Mesh Observability", "service mesh observability"),
        ]:
            page_text = f"{t} for engineering teams " * 20
            page_hash = hashlib.sha256(page_text.encode("utf-8")).hexdigest()[:64]
            row_c = WebsiteContent(
                website_id=site.id,
                url=u,
                canonical_url=u,
                url_hash=hashlib.sha256(u.encode("utf-8")).hexdigest()[:64],
                title=t,
                content_type="article",
                word_count=140,
                extracted_content=page_text,
                content_hash=page_hash,
                extraction_status="extracted",
            )
            db.add(row_c)
            db.flush()
            contents_created.append(row_c)
            db.add(
                ContentApproval(
                    website_id=site.id,
                    website_content_id=row_c.id,
                    submitted_content_hash=page_hash,
                    status="approved",
                )
            )
            db.add(
                ContentKeyword(
                    website_id=site.id,
                    website_content_id=row_c.id,
                    focus_keyphrase=kw,
                    focus_keyphrase_norm=normalize_keyword(kw),
                    secondary_keywords_json=["api design"],
                    anchor_text_variations_json=[kw],
                    approval_status="approved",
                )
            )

        provider = AiProvider(
            name=f"localai-{label}",
            provider_type="localai",
            base_url="http://127.0.0.1:8081/v1",
            selected_model="test-localai",
            is_active=True,
            generation_enabled=True,
        )
        db.add(provider)
        db.flush()
        ai_provider_id = provider.id

        source = ContentSource(
            name=f"Engineering Digest {source_tag}",
            source_type="manual_reference",
            usage_modes=["use_reference"],
            instructions="Summarize developer reliability patterns and team postmortems.",
        )
        db.add(source)
        db.flush()
        source_id = source.id
        for idx in range(6):
            db.add(
                ContentSourceItem(
                    source_id=source.id,
                    source_url=f"https://digest.example.test/{source_tag}/{idx}",
                    original_id=f"{source_tag}-{idx}",
                    identity_hash=hashlib.sha256(f"{source_tag}-{idx}".encode()).hexdigest()[:64],
                    title=f"Reference Release Note {idx + 1} ({source_tag})",
                    extracted_text="Concise reliability takeaway without brand tie-ins.",
                    published_at=utc_now_naive(),
                    content_hash=hashlib.sha256(f"body-{source_tag}-{idx}".encode()).hexdigest()[:64],
                    retrieval_method="manual",
                )
            )

        wp_plat = db.scalar(
            select(MediumPlatform).where(
                MediumPlatform.category == "editorial", MediumPlatform.key == "wordpress"
            )
        )
        fb_plat = db.scalar(
            select(MediumPlatform).where(
                MediumPlatform.category == "social", MediumPlatform.key == "facebook"
            )
        )
        quora_plat = db.scalar(
            select(MediumPlatform).where(
                MediumPlatform.category == "manual", MediumPlatform.key == "quora"
            )
        )
        if wp_plat is None:
            wp_plat = MediumPlatform(category="editorial", key="wordpress", name="WordPress")
            db.add(wp_plat)
            db.flush()
            platform_ids.append(wp_plat.id)
        if fb_plat is None:
            fb_plat = MediumPlatform(category="social", key="facebook", name="Facebook")
            db.add(fb_plat)
            db.flush()
            platform_ids.append(fb_plat.id)
        if quora_plat is None:
            quora_plat = MediumPlatform(category="manual", key="quora", name="Quora")
            db.add(quora_plat)
            db.flush()
            platform_ids.append(quora_plat.id)

        social_fb_plat = db.scalar(select(Platform).where(Platform.platform_key == "facebook"))
        if social_fb_plat is not None:
            db.add(
                SocialProfile(
                    website_id=site.id,
                    platform_id=social_fb_plat.id,
                    profile_name=f"FB {label}",
                    publishing_method="manual",
                    is_active=True,
                    generation_enabled=True,
                )
            )
        db.commit()

        medium_service = MediumService(db)
        ed_medium = medium_service.create_medium(
            MediumCreate(
                platform_id=wp_plat.id,
                account_name=f"WP {label}",
                ai_instructions="Technical breakdown",
                backlink_post_count=1,
                backlink_post_frequency="weekly",
                random_post_count=2,
                random_post_frequency="weekly",
            )
        )
        soc_medium = medium_service.create_medium(
            MediumCreate(
                platform_id=fb_plat.id,
                account_name=f"FB {label}",
                ai_instructions="Short engaging post",
                backlink_post_count=2,
                backlink_post_frequency="weekly",
                random_post_count=3,
                random_post_frequency="weekly",
            )
        )
        man_medium = medium_service.create_medium(
            MediumCreate(
                platform_id=quora_plat.id,
                account_name=f"Quora {label}",
                ai_instructions="Direct helpful answer",
                backlink_post_count=0,
                backlink_post_frequency="daily",
                random_post_count=2,
                random_post_frequency="weekly",
            )
        )
        medium_ids.extend([ed_medium.id, soc_medium.id, man_medium.id])

        fetcher = SafeHttpFetcher(settings=settings)
        try:
            service = EditorialService(
                settings=settings,
                website_repo=SQLAlchemyWebsiteRepository(db),
                content_repo=SQLAlchemyContentRepository(db),
                keyword_repo=SQLAlchemyKeywordApprovalRepository(db),
                editorial_repo=SQLAlchemyEditorialRepository(db),
                fetcher=fetcher,
                medium_service=medium_service,
            )
            start, following = calendar_period_window(
                datetime.now(MANILA).date() + timedelta(days=7),
                "weekly",
            )
            starts_at = start.replace(tzinfo=UTC)
            ends_at = following.replace(tzinfo=UTC) - timedelta(seconds=1)
            result = service.generate_weekly_plan(
                starts_at=starts_at,
                ends_at=ends_at,
                website_id=site.id,
                user_id=None,
            )
            assert result["editorial_backlink_created"] >= 1
            assert result["editorial_random_created"] >= 2
            assert result["social_backlink_created"] >= 2
            assert result["social_random_created"] >= 3
            assert result["manual_backlink_created"] == 0
            assert result["manual_random_created"] == 0
            assert "Manual mediums are ignored during weekly plan generation." in result[
                "skipped_reasons"
            ]

            topics = list(
                db.scalars(
                    select(EditorialTopic).where(
                        EditorialTopic.website_id == site.id,
                        EditorialTopic.medium_id == ed_medium.id,
                    )
                )
            )
            ed_days = [
                t.target_publish_at.replace(tzinfo=UTC).astimezone(MANILA).date()
                for t in topics
                if t.target_publish_at is not None
            ]
            assert len(ed_days) == len(set(ed_days)), (
                f"Editorial medium must have at most 1 post per day: {ed_days}"
            )
            random_topics = [t for t in topics if t.post_type == "random_post"]
            assert len(random_topics) == 2
            assert all(t.content_source_id is not None for t in random_topics)
            assert all(label not in t.title and site.domain not in t.title for t in random_topics)
            assert any(
                "Source Insight" in t.title or "Reference Release Note" in t.title
                for t in random_topics
            )
            repo = SQLAlchemyEditorialRepository(db)
            assert repo.topic_reference_is_current(random_topics[0])
            approved_random = service.update_topic(
                site.id, random_topics[0].id, {"status": "approved"}
            )
            article = service.create_article(site.id, approved_random.id, user_id=None)
            assert article.id is not None

            social_posts = list(
                db.scalars(select(SocialPost).where(SocialPost.website_id == site.id))
            )
            social_random = [p for p in social_posts if p.website_content_id is None]
            social_backlink = [p for p in social_posts if p.website_content_id is not None]
            assert len(social_random) >= 3
            assert all(p.source_url is None for p in social_random)
            assert sorted(
                {
                    post.scheduled_for.replace(tzinfo=UTC).astimezone(MANILA).weekday()
                    for post in social_random
                }
            ) == [1, 3, 5]
            assert len(social_backlink) >= 2
            assert {p.website_content_id for p in social_backlink} == {
                row_c.id for row_c in contents_created
            }

            manual_tasks = medium_service.list_manual_tasks(
                medium_id=man_medium.id, website_id=site.id
            )
            assert len(manual_tasks) == 0

            # Re-running the same week for only this site creates 0 duplicates across mediums
            ed_res_before = len(medium_service.list_reservations(ed_medium.id, website_id=site.id))
            soc_res_before = len(
                medium_service.list_reservations(soc_medium.id, website_id=site.id)
            )
            man_res_before = len(
                medium_service.list_reservations(man_medium.id, website_id=site.id)
            )
            service.generate_weekly_plan(
                starts_at=starts_at,
                ends_at=ends_at,
                website_id=site.id,
                user_id=None,
            )
            assert (
                len(medium_service.list_reservations(ed_medium.id, website_id=site.id))
                == ed_res_before
            )
            assert (
                len(medium_service.list_reservations(soc_medium.id, website_id=site.id))
                == soc_res_before
            )
            assert (
                len(medium_service.list_reservations(man_medium.id, website_id=site.id))
                == man_res_before
            )

            assert (
                f"LocalAI Topic: Deep Dive {label}"
                in {t.title for t in topics if t.post_type == "backlink_post"}
            )
            assert any(p.generation_model == "localai" for p in social_backlink)

            suggested = service.suggest_topics(site.id, count=3, seed_hint="fastapi")
            assert suggested["used_localai"] is True
            assert suggested["model_name"] == "test-localai"
            assert any("LocalAI Topic" in item["title"] for item in suggested["items"])

            monkeypatch.setattr(LocalAiProvider, "generate_topics", lambda self, **_kw: [])
            fallback_suggested = service.suggest_topics(site.id, count=3, seed_hint="fastapi")
            assert fallback_suggested["used_localai"] is False
            assert fallback_suggested["items"]
            assert fallback_suggested["items"][0]["source"] == "context_fallback"

            # Removing an unpublished topic deletes it (and its draft workspace) and frees its slot
            deleted_topic_id = approved_random.id
            service.delete_topic(site.id, deleted_topic_id)
            assert repo.get_topic(site.id, deleted_topic_id) is None
            assert (
                len(medium_service.list_reservations(ed_medium.id, website_id=site.id))
                == ed_res_before - 1
            )
            replanned = service.generate_weekly_plan(
                starts_at=starts_at,
                ends_at=ends_at,
                website_id=site.id,
                user_id=None,
            )
            assert replanned["editorial_random_created"] >= 1

            # Published topics cannot be deleted
            remaining_ed = db.scalar(
                select(EditorialTopic).where(
                    EditorialTopic.website_id == site.id,
                    EditorialTopic.medium_id == ed_medium.id,
                )
            )
            assert remaining_ed is not None
            remaining_ed.status = "published"
            db.commit()
            with pytest.raises(ConflictError, match="Published editorial topics cannot be deleted"):
                service.delete_topic(site.id, remaining_ed.id)
        finally:
            fetcher.close()
            db.rollback()
            if website_id is not None:
                post_ids = list(
                    db.scalars(select(SocialPost.id).where(SocialPost.website_id == website_id))
                )
                if post_ids:
                    db.execute(
                        delete(PublishingLog).where(PublishingLog.social_post_id.in_(post_ids))
                    )
                    db.execute(
                        delete(PublishingSchedule).where(
                            PublishingSchedule.social_post_id.in_(post_ids)
                        )
                    )
                    db.execute(
                        delete(SocialPostRevision).where(
                            SocialPostRevision.social_post_id.in_(post_ids)
                        )
                    )
                    db.execute(delete(SocialPost).where(SocialPost.id.in_(post_ids)))
                db.execute(delete(SocialProfile).where(SocialProfile.website_id == website_id))
                for model in (EditorialArticle, EditorialTopic, EditorialPlan):
                    db.execute(delete(model).where(model.website_id == website_id))
                db.execute(delete(ContentKeyword).where(ContentKeyword.website_id == website_id))
                db.execute(delete(ContentApproval).where(ContentApproval.website_id == website_id))
                db.execute(delete(WebsiteContent).where(WebsiteContent.website_id == website_id))
            if website_id is not None or medium_ids:
                cond = []
                if website_id is not None:
                    cond.append(MediumReservation.website_id == website_id)
                if medium_ids:
                    cond.append(MediumReservation.medium_id.in_(medium_ids))
                res_ids = list(db.scalars(select(MediumReservation.id).where(or_(*cond))))
                if res_ids:
                    db.execute(
                        delete(MediumManualTask).where(MediumManualTask.reservation_id.in_(res_ids))
                    )
                    db.execute(delete(MediumReservation).where(MediumReservation.id.in_(res_ids)))
            if medium_ids:
                db.execute(delete(Medium).where(Medium.id.in_(medium_ids)))
            if ai_provider_id is not None:
                db.execute(delete(AiProvider).where(AiProvider.id == ai_provider_id))
            if source_id is not None:
                db.execute(
                    delete(ContentSourceItem).where(ContentSourceItem.source_id == source_id)
                )
                db.execute(delete(ContentSource).where(ContentSource.id == source_id))
            if platform_ids:
                db.execute(delete(MediumPlatform).where(MediumPlatform.id.in_(platform_ids)))
            if website_id is not None:
                db.execute(delete(Website).where(Website.id == website_id))
            db.commit()
    engine.dispose()
