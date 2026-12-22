import hashlib
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from app.core.dependencies import get_editorial_service
from app.database import create_mysql_engine
from app.models.ai_provider import AiProvider
from app.models.base import utc_now_naive
from app.models.content_approval import ContentApproval
from app.models.content_keyword import ContentKeyword
from app.models.content_source import ContentSource, ContentSourceItem
from app.models.editorial import EditorialArticle, EditorialPlan, EditorialTopic
from app.models.medium import Medium, MediumManualTask, MediumPlatform, MediumReservation
from app.models.platform import Platform
from app.models.publishing import PublishingJob, PublishingLog, PublishingSchedule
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
from app.services.editorial.editorial_service import EditorialService
from app.services.medium_scheduling import MANILA, calendar_period_window
from app.services.mediums import MediumService
from app.services.scanner.security import SafeHttpFetcher
from app.services.seo.analysis import normalize_keyword
from tests.test_mysql_live import _get_isolated_test_url


def test_clear_rechecks_approval_after_selecting_candidates() -> None:
    db = Mock(spec=Session)
    db.scalars.return_value = [42]
    db.execute.return_value.tuples.return_value.all.return_value = [(1, 7), (2, 8), (1, 9)]
    db.scalar.return_value = 7  # The plan still contains the protected topic.
    approved = EditorialTopic(
        id=7, website_id=1, status="approved", medium_id=3, reservation_id=10, plan_id=42
    )
    pending = EditorialTopic(id=8, website_id=2, status="planned")
    published = EditorialTopic(id=9, website_id=1, status="published")
    repo = Mock(spec=SQLAlchemyEditorialRepository)
    repo.get_topic.side_effect = [approved, pending, published]
    repo.get_article_for_topic.return_value = None
    mediums = Mock(db=db)
    service = EditorialService(
        settings=Mock(), website_repo=Mock(), content_repo=Mock(), keyword_repo=Mock(),
        editorial_repo=repo, fetcher=Mock(), medium_service=mediums,
    )
    start = datetime(2026, 12, 21, tzinfo=UTC)
    result = service.clear_weekly_plan(
        starts_at=start, ends_at=start + timedelta(days=7), category="editorial",
    )
    repo.get_topic.assert_any_call(1, 7, for_update=True)
    repo.get_article_for_topic.assert_called_once_with(2, 8)
    repo.delete_topic.assert_called_once_with(pending, article=None)
    mediums.release_reservation.assert_not_called()
    assert approved.reservation_id == 10
    assert result["total_cleared"] == result["editorial_deleted"] == 1
    assert result["skipped_published"] == 1


def test_clear_weekly_plan_endpoint_requires_csrf_and_forwards_filters(
    app: FastAPI,
    auth_client: tuple[TestClient, str],
) -> None:
    client, csrf = auth_client
    start, end = calendar_period_window(datetime.now(MANILA).date(), "weekly")
    mock_service = Mock()
    mock_service.clear_weekly_plan.return_value = {
        "starts_at": start,
        "ends_at": end,
        "editorial_deleted": 3,
        "social_removed": 2,
        "manual_removed": 1,
        "total_cleared": 6,
        "skipped_published": 1,
    }
    app.dependency_overrides[get_editorial_service] = lambda: mock_service

    payload = {
        "starts_at": start.isoformat() + "Z",
        "ends_at": end.isoformat() + "Z",
        "website_id": 12,
        "medium_id": 34,
        "category": "social",
        "content_type": "backlink",
    }
    unauth_csrf = client.post("/api/v1/editorial/weekly-plans/clear", json=payload)
    assert unauth_csrf.status_code == 403

    res = client.post(
        "/api/v1/editorial/weekly-plans/clear",
        headers={"X-CSRF-Token": csrf},
        json=payload,
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["editorial_deleted"] == 3
    assert body["social_removed"] == 2
    assert body["manual_removed"] == 1
    assert body["total_cleared"] == 6
    assert body["skipped_published"] == 1
    mock_service.clear_weekly_plan.assert_called_once()
    _, kwargs = mock_service.clear_weekly_plan.call_args
    assert kwargs["website_id"] == 12
    assert kwargs["medium_id"] == 34
    assert kwargs["category"] == "social"
    assert kwargs["content_type"] == "backlink"


@pytest.mark.mysql
def test_weekly_plan_assigns_distinct_times_clears_unpublished_and_regenerates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, url = _get_isolated_test_url()
    engine = create_mysql_engine(settings=settings, url_override=url)
    label = f"clear-times-{uuid4().hex[:10]}"
    website_id: int | None = None
    medium_ids: list[int] = []
    platform_ids: list[int] = []
    ai_provider_id: int | None = None
    source_id: int | None = None
    source_tag = f"src-{uuid4().hex[:8]}"

    def _fake_random(self, **kwargs):
        count = max(1, int(kwargs.get("count") or 1))
        return [
            LocalAiRandomTopicItem(
                title=f"Source Brief {idx + 1} ({source_tag})",
                caption=f"Insights grounded strictly in {source_tag}.",
                angle="Educational spotlight",
            )
            for idx in range(count)
        ]

    def _fake_topics(self, **_kwargs):
        return [
            LocalAiTopicSuggestion(
                title=f"Backlink Topic {uuid4().hex[:6]}",
                focus_keyphrase=f"cloud engineering {uuid4().hex[:5]}",
                secondary_keywords=["architecture", "scaling"],
                content_category="Engineering",
                caption=f"Tailored LocalAI summary for {label}.",
                angle="Practical walkthrough",
            )
        ]

    monkeypatch.setattr(LocalAiProvider, "generate_random_topics", _fake_random)
    monkeypatch.setattr(LocalAiProvider, "generate_topics", _fake_topics)

    with Session(engine, expire_on_commit=False) as db:
        fetcher = SafeHttpFetcher(settings=settings)
        try:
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

            for slug, kw, title_text in [
                ("cloud", "cloud architecture guide", "Cloud Architecture Guide"),
                ("api", "fastapi observability guide", "FastAPI Observability Guide"),
            ]:
                page_url = f"https://{label}.example.test/guides/{slug}"
                page_text = f"{title_text} for engineering teams " * 20
                page_hash = hashlib.sha256(page_text.encode("utf-8")).hexdigest()[:64]
                content = WebsiteContent(
                    website_id=site.id,
                    url=page_url,
                    canonical_url=page_url,
                    url_hash=hashlib.sha256(page_url.encode("utf-8")).hexdigest()[:64],
                    title=title_text,
                    content_type="article",
                    word_count=140,
                    extracted_content=page_text,
                    content_hash=page_hash,
                    extraction_status="extracted",
                )
                db.add(content)
                db.flush()
                db.add(
                    ContentApproval(
                        website_id=site.id,
                        website_content_id=content.id,
                        submitted_content_hash=page_hash,
                        status="approved",
                    )
                )
                db.add(
                    ContentKeyword(
                        website_id=site.id,
                        website_content_id=content.id,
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
                name=f"Editorial Feed {source_tag}",
                source_type="manual_reference",
                usage_modes=["use_reference"],
                instructions="Cover general platform engineering insights.",
            )
            db.add(source)
            db.flush()
            source_id = source.id
            for idx in range(6):
                db.add(
                    ContentSourceItem(
                        source_id=source.id,
                        source_url=f"https://feed.example.test/{source_tag}/{idx}",
                        original_id=f"{source_tag}-{idx}",
                        identity_hash=hashlib.sha256(f"{source_tag}-{idx}".encode()).hexdigest()[
                            :64
                        ],
                        title=f"Feed Article {idx + 1} ({source_tag})",
                        extracted_text="Neutral source insight.",
                        published_at=utc_now_naive(),
                        content_hash=hashlib.sha256(f"item-{source_tag}-{idx}".encode()).hexdigest()[
                            :64
                        ],
                        retrieval_method="manual",
                    )
                )

            ed_plat = db.scalar(
                select(MediumPlatform).where(
                    MediumPlatform.category == "editorial", MediumPlatform.key == "wordpress"
                )
            )
            soc_plat = db.scalar(
                select(MediumPlatform).where(
                    MediumPlatform.category == "social", MediumPlatform.key == "facebook"
                )
            )
            man_plat = db.scalar(
                select(MediumPlatform).where(
                    MediumPlatform.category == "manual", MediumPlatform.key == "quora"
                )
            )
            if ed_plat is None:
                ed_plat = MediumPlatform(category="editorial", key="wordpress", name="WordPress")
                db.add(ed_plat)
                db.flush()
                platform_ids.append(ed_plat.id)
            if soc_plat is None:
                soc_plat = MediumPlatform(category="social", key="facebook", name="Facebook")
                db.add(soc_plat)
                db.flush()
                platform_ids.append(soc_plat.id)
            if man_plat is None:
                man_plat = MediumPlatform(category="manual", key="quora", name="Quora")
                db.add(man_plat)
                db.flush()
                platform_ids.append(man_plat.id)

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
                    account_name=f"ed-{label}",
                    platform_id=ed_plat.id,
                    assigned_website_ids=[site.id],
                    backlink_post_count=2,
                    backlink_post_frequency="weekly",
                    random_post_count=3,
                    random_post_frequency="weekly",
                )
            )
            soc_medium = medium_service.create_medium(
                MediumCreate(
                    account_name=f"soc-{label}",
                    platform_id=soc_plat.id,
                    assigned_website_ids=[site.id],
                    backlink_posts_per_day=1,
                    backlink_posts_per_month=2,
                    random_posts_per_day=1,
                    random_posts_per_month=2,
                )
            )
            man_medium = medium_service.create_medium(
                MediumCreate(
                    account_name=f"man-{label}",
                    platform_id=man_plat.id,
                    assigned_website_ids=[site.id],
                    backlink_posts_per_day=1,
                    backlink_posts_per_month=2,
                    random_posts_per_day=1,
                    random_posts_per_month=2,
                )
            )
            medium_ids.extend([ed_medium.id, soc_medium.id, man_medium.id])

            service = EditorialService(
                settings=settings,
                website_repo=SQLAlchemyWebsiteRepository(db),
                content_repo=SQLAlchemyContentRepository(db),
                keyword_repo=SQLAlchemyKeywordApprovalRepository(db),
                editorial_repo=SQLAlchemyEditorialRepository(db),
                fetcher=fetcher,
                medium_service=medium_service,
            )
            raw_start, raw_end = calendar_period_window(datetime.now(MANILA).date(), "weekly")
            start = raw_start + timedelta(days=7)
            end = raw_end + timedelta(days=7)

            start_aware = start.replace(tzinfo=UTC)
            end_aware = end.replace(tzinfo=UTC)

            first = service.generate_weekly_plan(
                starts_at=start_aware, ends_at=end_aware, website_id=site.id
            )
            assert first["total_created"] >= 7
            assert first["manual_backlink_created"] == 0
            assert first["manual_random_created"] == 0

            ed_topics = list(
                db.scalars(
                    select(EditorialTopic).where(
                        EditorialTopic.website_id == site.id,
                        EditorialTopic.target_publish_at >= start,
                        EditorialTopic.target_publish_at <= end,
                    )
                )
            )
            soc_posts = list(
                db.scalars(
                    select(SocialPost).where(
                        SocialPost.website_id == site.id,
                        SocialPost.scheduled_for >= start,
                        SocialPost.scheduled_for <= end,
                    )
                )
            )
            man_rows = list(
                db.execute(
                    select(MediumManualTask, MediumReservation)
                    .join(
                        MediumReservation,
                        MediumManualTask.reservation_id == MediumReservation.id,
                    )
                    .where(
                        MediumReservation.website_id == site.id,
                        MediumReservation.scheduled_at >= start,
                        MediumReservation.scheduled_at <= end,
                    )
                ).tuples()
            )
            assert len(ed_topics) == 5
            ed_manila_days = [
                t.target_publish_at.replace(tzinfo=UTC).astimezone(MANILA).date()
                for t in ed_topics
                if t.target_publish_at is not None
            ]
            assert len(ed_manila_days) == len(set(ed_manila_days)), (
                f"Editorial medium exceeded 1 post/day: {ed_manila_days}"
            )
            for topic in [t for t in ed_topics if t.post_type == "random_post"]:
                assert topic.content_source_id is not None
                assert label not in topic.title
                assert site.domain not in topic.title
            assert len(soc_posts) >= 2
            assert len(man_rows) == 0

            # Seed 1 explicit manual task to confirm Clear Plan still removes manual tasks.
            man_res = medium_service.reserve(
                man_medium.id,
                site.id,
                "random_post",
                start + timedelta(days=3, hours=5),
                f"manual-seed:{label}",
                planned=True,
                allow_existing=False,
            )
            man_task = MediumManualTask(
                reservation_id=man_res.id,
                caption=f"Manual seed {label}",
                target_url=None,
                instructions="Seeded manual task for clear check",
            )
            db.add(man_task)
            db.commit()
            man_rows = [(man_task, man_res)]

            scheduled_times = (
                [t.target_publish_at for t in ed_topics if t.target_publish_at is not None]
                + [p.scheduled_for for p in soc_posts if p.scheduled_for is not None]
            )
            assert len(scheduled_times) >= 7
            assert len(scheduled_times) == len(set(scheduled_times)), (
                f"Expected distinct timestamps across mediums/post types: {scheduled_times}"
            )

            # Mark 1 editorial topic & 1 social post as published; attach schedule + job to another
            published_topic = ed_topics[0]
            published_topic.status = "published"
            approved_topic = ed_topics[1]
            approved_topic.status = "approved"
            approved_slot = approved_topic.reservation_id
            approved_plan = approved_topic.plan_id
            draft = EditorialArticle(
                website_id=site.id, topic_id=approved_topic.id, title="Keep this draft",
                status="needs_review",
            )
            db.add(draft)
            published_post = soc_posts[0]
            published_post.publishing_status = "published"
            unpublished_post = soc_posts[1]
            sched = PublishingSchedule(
                website_id=site.id,
                social_post_id=unpublished_post.id,
                platform_key="facebook",
                scheduled_at=unpublished_post.scheduled_for or start,
                status="scheduled",
            )
            db.add(sched)
            db.flush()
            job = PublishingJob(
                job_uuid=str(uuid4()),
                website_id=site.id,
                social_post_id=unpublished_post.id,
                publishing_schedule_id=sched.id,
                platform_key="facebook",
                idempotency_key=f"test-clear-{uuid4().hex[:10]}",
                status="queued",
            )
            db.add(job)
            db.commit()

            cleared = service.clear_weekly_plan(
                starts_at=start_aware, ends_at=end_aware, website_id=site.id
            )
            assert cleared["editorial_deleted"] == len(ed_topics) - 2
            assert cleared["social_removed"] == len(soc_posts) - 1
            assert cleared["manual_removed"] == len(man_rows)
            assert cleared["skipped_published"] == 2
            assert cleared["total_cleared"] == (
                cleared["editorial_deleted"] + cleared["social_removed"] + cleared["manual_removed"]
            )

            db.expire_all()
            assert db.get(EditorialTopic, published_topic.id) is not None
            assert approved_topic.status == "approved"
            assert approved_topic.reservation_id == approved_slot
            assert db.get(MediumReservation, approved_slot) is not None
            assert db.get(EditorialPlan, approved_plan) is not None
            assert draft.topic_id == approved_topic.id
            assert draft.status == "needs_review"
            assert db.get(SocialPost, published_post.id) is not None
            archived_post = db.get(SocialPost, unpublished_post.id)
            assert archived_post is not None
            assert archived_post.status == "archived"
            assert archived_post.dedupe_key is None
            assert db.get(PublishingSchedule, sched.id).status == "cancelled"
            assert db.get(PublishingJob, job.id).status == "cancelled"
            assert (
                db.scalar(
                    select(MediumManualTask.id)
                    .join(
                        MediumReservation,
                        MediumManualTask.reservation_id == MediumReservation.id,
                    )
                    .where(MediumReservation.website_id == site.id)
                )
                is None
            )

            # Regenerating the same week succeeds cleanly and avoids preserved published times
            regenerated = service.generate_weekly_plan(
                starts_at=start_aware, ends_at=end_aware, website_id=site.id
            )
            assert regenerated["total_created"] > 0
            assert regenerated["manual_backlink_created"] == 0
            assert regenerated["manual_random_created"] == 0

            regen_times = (
                [
                    t.target_publish_at
                    for t in db.scalars(
                        select(EditorialTopic).where(
                            EditorialTopic.website_id == site.id,
                            EditorialTopic.target_publish_at >= start,
                            EditorialTopic.target_publish_at <= end,
                        )
                    )
                    if t.target_publish_at is not None
                ]
                + [
                    p.scheduled_for
                    for p in db.scalars(
                        select(SocialPost).where(
                            SocialPost.website_id == site.id,
                            SocialPost.status != "archived",
                            SocialPost.scheduled_for >= start,
                            SocialPost.scheduled_for <= end,
                        )
                    )
                    if p.scheduled_for is not None
                ]
                + [
                    res.scheduled_at
                    for res in db.scalars(
                        select(MediumReservation)
                        .join(
                            MediumManualTask,
                            MediumManualTask.reservation_id == MediumReservation.id,
                        )
                        .where(
                            MediumReservation.website_id == site.id,
                            MediumReservation.scheduled_at >= start,
                            MediumReservation.scheduled_at <= end,
                        )
                    )
                ]
            )
            assert len(regen_times) == len(set(regen_times))
        finally:
            fetcher.close()
            db.rollback()
            if website_id is not None:
                post_ids = list(
                    db.scalars(select(SocialPost.id).where(SocialPost.website_id == website_id))
                )
                if post_ids:
                    db.execute(delete(PublishingJob).where(PublishingJob.social_post_id.in_(post_ids)))
                    db.execute(delete(PublishingLog).where(PublishingLog.social_post_id.in_(post_ids)))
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
