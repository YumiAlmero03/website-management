"""Isolated MySQL tests for Editorial Planner rescheduling and platform backlinks."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.core.dependencies import (
    get_db_health_checker,
    get_db_session,
    get_editorial_service,
    require_admin,
    require_csrf,
)
from app.core.exceptions import ConflictError, ValidationAppError
from app.database import DatabaseDiagnostic, create_mysql_engine
from app.main import create_app
from app.models.ai_provider import AiProvider
from app.models.base import utc_now_naive
from app.models.content_approval import ContentApproval
from app.models.content_keyword import ContentKeyword
from app.models.editorial import EditorialArticle, EditorialPlan, EditorialTopic
from app.models.medium import (
    Medium,
    MediumManualTask,
    MediumPlatform,
    MediumReservation,
    WebsiteMediumAssignment,
)
from app.models.platform import Platform
from app.models.publishing import PublishingJob, PublishingSchedule
from app.models.session import AdminSession
from app.models.social_post import SocialPost, SocialPostRevision
from app.models.social_profile import SocialProfile
from app.models.user import User
from app.models.website import Website
from app.models.website_content import WebsiteContent
from app.repositories.automation_integration_repo import AutomationIntegrationRepository
from app.repositories.content_repo import SQLAlchemyContentRepository
from app.repositories.editorial_repo import SQLAlchemyEditorialRepository
from app.repositories.keyword_approval_repo import SQLAlchemyKeywordApprovalRepository
from app.repositories.website_repo import SQLAlchemyWebsiteRepository
from app.schemas.medium import ManualTaskCreate, MediumCreate
from app.services.ai.localai import LocalAiProvider
from app.services.auth_service import AuthenticatedSession
from app.services.editorial.editorial_service import EditorialService
from app.services.medium_scheduling import MANILA, calendar_period_window
from app.services.mediums import MediumService
from app.services.scanner.security import SafeHttpFetcher
from app.services.seo.analysis import normalize_keyword
from tests.test_phase6_1_editorial_mysql import _get_isolated_test_url


def _cleanup(
    engine,
    *,
    website_id: int | None,
    medium_ids: list[int],
    user_ids: list[int],
    provider_id: int | None,
) -> None:
    with engine.begin() as conn:
        if website_id is not None:
            post_ids = list(
                conn.scalars(select(SocialPost.id).where(SocialPost.website_id == website_id))
            )
            if post_ids:
                conn.execute(
                    delete(SocialPostRevision).where(
                        SocialPostRevision.social_post_id.in_(post_ids)
                    )
                )
            conn.execute(delete(PublishingJob).where(PublishingJob.website_id == website_id))
            conn.execute(
                delete(PublishingSchedule).where(PublishingSchedule.website_id == website_id)
            )
            res_ids = list(
                conn.scalars(
                    select(MediumReservation.id).where(MediumReservation.website_id == website_id)
                )
            )
            if res_ids:
                conn.execute(
                    delete(MediumManualTask).where(MediumManualTask.reservation_id.in_(res_ids))
                )
            conn.execute(
                delete(EditorialArticle).where(EditorialArticle.website_id == website_id)
            )
            conn.execute(delete(EditorialTopic).where(EditorialTopic.website_id == website_id))
            conn.execute(delete(EditorialPlan).where(EditorialPlan.website_id == website_id))
            conn.execute(delete(SocialPost).where(SocialPost.website_id == website_id))
            conn.execute(delete(SocialProfile).where(SocialProfile.website_id == website_id))
            conn.execute(
                delete(WebsiteMediumAssignment).where(
                    WebsiteMediumAssignment.website_id == website_id
                )
            )
            conn.execute(
                delete(MediumReservation).where(MediumReservation.website_id == website_id)
            )
            conn.execute(delete(ContentKeyword).where(ContentKeyword.website_id == website_id))
            conn.execute(delete(ContentApproval).where(ContentApproval.website_id == website_id))
            conn.execute(delete(WebsiteContent).where(WebsiteContent.website_id == website_id))
            conn.execute(delete(Website).where(Website.id == website_id))
        if medium_ids:
            conn.execute(delete(Medium).where(Medium.id.in_(medium_ids)))
        if provider_id is not None:
            conn.execute(delete(AiProvider).where(AiProvider.id == provider_id))
        if user_ids:
            conn.execute(delete(User).where(User.id.in_(user_ids)))


@pytest.mark.mysql
def test_one_backlink_per_platform_per_page_and_planner_drag_drop_reschedule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, url = _get_isolated_test_url()
    engine = create_mysql_engine(settings=settings, url_override=url)
    label = f"sg77-rule-{uuid4().hex[:8]}"
    website_id: int | None = None
    medium_ids: list[int] = []
    user_ids: list[int] = []
    ai_provider_id: int | None = None

    monkeypatch.setattr(LocalAiProvider, "select_keywords", lambda *_a, **_kw: pytest.fail("No AI"))
    monkeypatch.setattr(LocalAiProvider, "generate_topics", lambda *_a, **_kw: pytest.fail("No AI"))

    fetcher = SafeHttpFetcher(settings=settings)
    try:
        with engine.connect() as conn:
            from sqlalchemy.orm import Session

            db = Session(bind=conn)
            user = User(
                email=f"planner-{label}@example.test",
                display_name="Planner Admin",
                password_hash="not-real",
                is_active=True,
            )
            db.add(user)
            db.flush()
            user_ids.append(user.id)

            site = Website(
                name=f"SG77 {label}",
                domain=f"{label}.ph",
                status="active",
                target_keywords=["slots", "live casino"],
            )
            db.add(site)
            db.flush()
            website_id = site.id

            slots_url = f"https://{label}.ph/slots"
            casino_url = f"https://{label}.ph/live-casino"
            contents_by_slug: dict[str, WebsiteContent] = {}
            for slug, pg_url, kw, title_text in [
                ("slots", slots_url, "sg77 slot games", "SG77 Slot Games"),
                ("casino", casino_url, "sg77 live casino", "SG77 Live Casino"),
            ]:
                txt = f"{title_text} detailed overview for players " * 20
                h = hashlib.sha256(txt.encode("utf-8")).hexdigest()[:64]
                row = WebsiteContent(
                    website_id=site.id,
                    url=pg_url,
                    canonical_url=pg_url,
                    url_hash=hashlib.sha256(pg_url.encode("utf-8")).hexdigest()[:64],
                    title=title_text,
                    content_type="article",
                    word_count=120,
                    extracted_content=txt,
                    content_hash=h,
                    extraction_status="extracted",
                )
                db.add(row)
                db.flush()
                contents_by_slug[slug] = row
                db.add(
                    ContentApproval(
                        website_id=site.id,
                        website_content_id=row.id,
                        submitted_content_hash=h,
                        status="approved",
                    )
                )
                db.add(
                    ContentKeyword(
                        website_id=site.id,
                        website_content_id=row.id,
                        focus_keyphrase=kw,
                        focus_keyphrase_norm=normalize_keyword(kw),
                        secondary_keywords_json=["bonuses"],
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
                generation_enabled=False,
            )
            db.add(provider)
            db.flush()
            ai_provider_id = provider.id

            wp_mplat = db.scalar(
                select(MediumPlatform).where(
                    MediumPlatform.category == "editorial", MediumPlatform.key == "wordpress"
                )
            )
            tg_mplat = db.scalar(
                select(MediumPlatform).where(
                    MediumPlatform.category == "editorial", MediumPlatform.key == "telegraph"
                )
            )
            fb_mplat = db.scalar(
                select(MediumPlatform).where(
                    MediumPlatform.category == "social", MediumPlatform.key == "facebook"
                )
            )
            man_mplat = db.scalar(
                select(MediumPlatform).where(
                    MediumPlatform.category == "manual", MediumPlatform.key == "custom"
                )
            )
            if man_mplat is None:
                man_mplat = MediumPlatform(category="manual", key="custom", name="Custom Manual")
                db.add(man_mplat)
                db.flush()
            fb_plat = db.scalar(select(Platform).where(Platform.platform_key == "facebook"))
            assert wp_mplat and tg_mplat and fb_mplat and man_mplat and fb_plat

            medium_service = MediumService(db)
            wp_1 = medium_service.create_medium(
                MediumCreate(
                    platform_id=wp_mplat.id,
                    account_name=f"Curious Pad {label}",
                    assigned_website_ids=[site.id],
                    backlink_post_count=1,
                    backlink_post_frequency="daily",
                    random_post_count=0,
                    random_post_frequency="daily",
                )
            )
            wp_2 = medium_service.create_medium(
                MediumCreate(
                    platform_id=wp_mplat.id,
                    account_name=f"WP Mirror {label}",
                    assigned_website_ids=[site.id],
                    backlink_post_count=1,
                    backlink_post_frequency="daily",
                    random_post_count=0,
                    random_post_frequency="daily",
                )
            )
            tg_1 = medium_service.create_medium(
                MediumCreate(
                    platform_id=tg_mplat.id,
                    account_name=f"Telegraph {label}",
                    assigned_website_ids=[site.id],
                    backlink_post_count=1,
                    backlink_post_frequency="daily",
                    random_post_count=0,
                    random_post_frequency="daily",
                )
            )
            fb_1 = medium_service.create_medium(
                MediumCreate(
                    platform_id=fb_mplat.id,
                    account_name=f"FB Main {label}",
                    assigned_website_ids=[site.id],
                    backlink_posts_per_day=1,
                    backlink_posts_per_week=5,
                    random_posts_per_day=0,
                )
            )
            fb_2 = medium_service.create_medium(
                MediumCreate(
                    platform_id=fb_mplat.id,
                    account_name=f"FB Alt {label}",
                    assigned_website_ids=[site.id],
                    backlink_posts_per_day=1,
                    backlink_posts_per_week=5,
                    random_posts_per_day=0,
                )
            )
            man_1 = medium_service.create_medium(
                MediumCreate(
                    platform_id=man_mplat.id,
                    account_name=f"Quora {label}",
                    assigned_website_ids=[site.id],
                    backlink_posts_per_day=1,
                    random_posts_per_day=0,
                )
            )
            medium_ids.extend([wp_1.id, wp_2.id, tg_1.id, fb_1.id, fb_2.id, man_1.id])

            prof_1 = SocialProfile(
                website_id=site.id,
                platform_id=fb_plat.id,
                medium_id=fb_1.id,
                profile_name=f"FB Page 1 {label}",
                publishing_method="manual",
                is_active=True,
                generation_enabled=True,
            )
            prof_2 = SocialProfile(
                website_id=site.id,
                platform_id=fb_plat.id,
                medium_id=fb_2.id,
                profile_name=f"FB Page 2 {label}",
                publishing_method="manual",
                is_active=True,
                generation_enabled=True,
            )
            db.add_all([prof_1, prof_2])
            db.commit()

            service = EditorialService(
                settings=settings,
                website_repo=SQLAlchemyWebsiteRepository(db),
                content_repo=SQLAlchemyContentRepository(db),
                keyword_repo=SQLAlchemyKeywordApprovalRepository(db),
                editorial_repo=SQLAlchemyEditorialRepository(db),
                fetcher=fetcher,
                medium_service=medium_service,
            )

            # Use a full upcoming Monday-Sunday week
            base_mon, _ = calendar_period_window(
                datetime.now(MANILA).date() + timedelta(days=7), "weekly"
            )
            start = base_mon.replace(tzinfo=UTC)
            end = (base_mon + timedelta(days=7) - timedelta(seconds=1)).replace(tzinfo=UTC)

            week1 = service.generate_weekly_plan(
                starts_at=start, ends_at=end, website_id=site.id, user_id=user.id
            )
            assert week1["total_created"] > 0

            all_topics = list(
                db.scalars(select(EditorialTopic).where(EditorialTopic.website_id == site.id))
            )
            wp_topics = [t for t in all_topics if t.medium_id in {wp_1.id, wp_2.id}]
            tg_topics = [t for t in all_topics if t.medium_id == tg_1.id]
            fb_posts = list(
                db.scalars(select(SocialPost).where(SocialPost.website_id == site.id))
            )

            # Across BOTH WordPress mediums combined, each page used AT MOST ONCE (total 2)
            assert len(wp_topics) == 2
            assert {t.target_content_id for t in wp_topics} == {
                contents_by_slug["slots"].id,
                contents_by_slug["casino"].id,
            }

            # Telegraph is a DIFFERENT platform, so both pages are eligible ONCE on Telegraph too
            assert len(tg_topics) == 2
            assert {t.target_content_id for t in tg_topics} == {
                contents_by_slug["slots"].id,
                contents_by_slug["casino"].id,
            }

            # Across BOTH Facebook mediums combined, each page mentioned AT MOST ONCE (total 2)
            assert len(fb_posts) == 2
            assert {p.website_content_id for p in fb_posts} == {
                contents_by_slug["slots"].id,
                contents_by_slug["casino"].id,
            }

            # Week 2: none of those 2 pages are repeated on WordPress, Facebook, or Telegraph
            week2_start = start + timedelta(days=7)
            week2_end = end + timedelta(days=7)
            week2 = service.generate_weekly_plan(
                starts_at=week2_start, ends_at=week2_end, website_id=site.id, user_id=user.id
            )
            assert week2["editorial_backlink_created"] == 0
            assert week2["social_backlink_created"] == 0

            # Manual create_topic for slots page on WP Mirror is rejected by ConflictError
            with pytest.raises(ConflictError):
                service.create_topic(
                    site.id,
                    {
                        "title": "Duplicate WP Backlink Attempt",
                        "focus_keyphrase": "duplicate wp attempt",
                        "medium_id": wp_2.id,
                        "post_type": "backlink_post",
                        "target_content_id": contents_by_slug["slots"].id,
                        "target_publish_at": start + timedelta(days=3),
                        "status": "planned",
                    },
                    user_id=user.id,
                )

            # AutomationIntegrationRepository.social_candidate skips pages already on Facebook
            auto_repo = AutomationIntegrationRepository(db)
            assert (
                auto_repo.social_candidate(site.id, [prof_2.id], require_published_at=False)
                is None
            )

            # Drag-and-drop rescheduling on Editorial Topic, Social Post, and Manual Task
            # Pick a WP topic on wp_1 and move it to the empty Sunday of week1
            topic_to_move = next(t for t in wp_topics if t.medium_id == wp_1.id)
            sunday_date = (base_mon + timedelta(days=6)).astimezone(MANILA).date()
            old_day = topic_to_move.target_publish_at.replace(tzinfo=UTC).astimezone(MANILA).date()
            assert old_day != sunday_date

            # Moving via service updates both EditorialTopic and MediumReservation
            moved_ed = service.reschedule_weekly_plan_item(
                source_kind="editorial_topic",
                source_id=topic_to_move.id,
                target_date=sunday_date,
                display_timezone="Asia/Manila",
                user_id=user.id,
            )
            db.expire_all()
            refreshed_topic = db.get(EditorialTopic, topic_to_move.id)
            refreshed_res = db.get(MediumReservation, refreshed_topic.reservation_id)
            moved_day = (
                refreshed_topic.target_publish_at.replace(tzinfo=UTC)
                .astimezone(MANILA)
                .date()
            )
            assert moved_day == sunday_date
            assert refreshed_res.scheduled_at == refreshed_topic.target_publish_at
            assert moved_ed["source_id"] == topic_to_move.id

            # Moving onto another Telegraph post's already-occupied day hits daily cap ConflictError
            assert len(tg_topics) >= 2
            tg_occ_day = (
                tg_topics[0].target_publish_at.replace(tzinfo=UTC).astimezone(MANILA).date()
            )
            with pytest.raises(ConflictError):
                service.reschedule_weekly_plan_item(
                    source_kind="editorial_topic",
                    source_id=tg_topics[1].id,
                    target_date=tg_occ_day,
                )

            # Schedule one FB social post with PublishingSchedule + PublishingJob & move via API
            soc_to_move = fb_posts[0]
            sched = PublishingSchedule(
                website_id=site.id,
                social_profile_id=soc_to_move.social_profile_id,
                social_post_id=soc_to_move.id,
                platform_key="facebook",
                scheduled_at=soc_to_move.scheduled_for,
                status="scheduled",
            )
            db.add(sched)
            db.flush()
            pub_job = PublishingJob(
                job_uuid=str(uuid4()),
                website_id=site.id,
                social_post_id=soc_to_move.id,
                publishing_schedule_id=sched.id,
                platform_key="facebook",
                publishing_method="manual",
                status="queued",
                scheduled_at=soc_to_move.scheduled_for,
                available_at=soc_to_move.scheduled_for,
                idempotency_key=f"pj-{label}",
                publish_dedupe_key=f"pdk-{label}",
            )
            db.add(pub_job)
            db.commit()

            # Seed one manual task and test rescheduling via HTTP endpoint with auth + CSRF
            manual_res_day = base_mon + timedelta(days=1)
            man_created = medium_service.create_manual_task(
                man_1.id,
                ManualTaskCreate(
                    website_id=site.id,
                    post_type="backlink_post",
                    scheduled_at=(manual_res_day + timedelta(hours=3)).replace(tzinfo=UTC),
                    idempotency_key=f"man-{label}",
                    caption="Quora check",
                    target_url=slots_url,
                ),
            )
            db.commit()

            app: FastAPI = create_app(settings_override=settings)
            app.dependency_overrides[get_db_session] = lambda: db
            app.dependency_overrides[get_editorial_service] = lambda: service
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
            fake_admin = AuthenticatedSession(
                user=user,
                session=AdminSession(
                    user_id=user.id,
                    token_hash=f"tok-{label}",
                    csrf_token=f"csrf-{label}",
                    expires_at=utc_now_naive() + timedelta(days=1),
                ),
            )
            target_soc_day = (base_mon + timedelta(days=5)).astimezone(MANILA).date()
            target_man_day = (base_mon + timedelta(days=4)).astimezone(MANILA).date()

            # Unauthenticated request is rejected (401)
            with TestClient(app) as anon_client:
                anon_resp = anon_client.post(
                    "/api/v1/editorial/weekly-plans/reschedule",
                    json={
                        "source_kind": "social_post",
                        "source_id": soc_to_move.id,
                        "target_date": target_soc_day.isoformat(),
                    },
                )
                assert anon_resp.status_code == 401

            # Authenticated request without CSRF is rejected (403)
            app.dependency_overrides[require_admin] = lambda: fake_admin
            with TestClient(app) as noc_client:
                noc_resp = noc_client.post(
                    "/api/v1/editorial/weekly-plans/reschedule",
                    json={
                        "source_kind": "social_post",
                        "source_id": soc_to_move.id,
                        "target_date": target_soc_day.isoformat(),
                    },
                )
                assert noc_resp.status_code == 403

            app.dependency_overrides[require_csrf] = lambda: fake_admin

            with TestClient(app) as api_client:
                resp_soc = api_client.post(
                    "/api/v1/editorial/weekly-plans/reschedule",
                    json={
                        "source_kind": "social_post",
                        "source_id": soc_to_move.id,
                        "target_date": target_soc_day.isoformat(),
                        "display_timezone": "Asia/Manila",
                    },
                )
                assert resp_soc.status_code == 200, resp_soc.text

                resp_man = api_client.post(
                    "/api/v1/editorial/weekly-plans/reschedule",
                    json={
                        "source_kind": "manual_task",
                        "source_id": man_created.id,
                        "target_date": target_man_day.isoformat(),
                        "display_timezone": "Asia/Manila",
                    },
                )
                assert resp_man.status_code == 200, resp_man.text

            db.expire_all()
            ref_post = db.get(SocialPost, soc_to_move.id)
            ref_sched = db.get(PublishingSchedule, sched.id)
            ref_job = db.get(PublishingJob, pub_job.id)
            ref_soc_day = ref_post.scheduled_for.replace(tzinfo=UTC).astimezone(MANILA).date()
            assert ref_soc_day == target_soc_day
            assert ref_sched.scheduled_at == ref_post.scheduled_for
            assert ref_sched.rescheduled_count == 1
            assert ref_job.scheduled_at == ref_post.scheduled_for

            # Published item cannot be dragged/rescheduled; past date rejected
            topic_to_move.status = "published"
            db.commit()
            with pytest.raises(ConflictError):
                service.reschedule_weekly_plan_item(
                    source_kind="editorial_topic",
                    source_id=topic_to_move.id,
                    target_date=sunday_date - timedelta(days=1),
                )
            past_date = (datetime.now(MANILA).date() - timedelta(days=2))
            with pytest.raises(ValidationAppError):
                service.reschedule_weekly_plan_item(
                    source_kind="social_post",
                    source_id=soc_to_move.id,
                    target_date=past_date,
                )
    finally:
        fetcher.close()
        _cleanup(
            engine,
            website_id=website_id,
            medium_ids=medium_ids,
            user_ids=user_ids,
            provider_id=ai_provider_id,
        )
        engine.dispose()
