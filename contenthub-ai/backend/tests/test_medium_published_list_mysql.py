"""Isolated MySQL tests for Mediums published articles & posts list view."""

from __future__ import annotations

import hashlib
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.dependencies import get_db_session, require_admin
from app.core.exceptions import AppError
from app.database import create_mysql_engine
from app.models.base import utc_now_naive
from app.models.editorial import (
    ArticlePublicationRecord,
    ArticlePublishingProfile,
    EditorialArticle,
    EditorialTopic,
)
from app.models.medium import (
    Medium,
    MediumManualTask,
    MediumPlatform,
    MediumReservation,
    WebsiteMediumAssignment,
)
from app.models.platform import Platform
from app.models.publishing import PublicationRecord
from app.models.social_post import SocialPost
from app.models.social_profile import SocialProfile
from app.models.website import Website
from app.routers.mediums import router as mediums_router
from app.schemas.medium import MediumCreate
from app.services.mediums import MediumService
from tests.test_mysql_live import _get_isolated_test_url


def _build_client(db: Session) -> TestClient:
    app = FastAPI()

    @app.exception_handler(AppError)
    async def _handle_app_error(_request: object, exc: AppError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    app.include_router(mediums_router, prefix="/api/v1")
    app.dependency_overrides[get_db_session] = lambda: db
    app.dependency_overrides[require_admin] = lambda: SimpleNamespace(
        user=SimpleNamespace(id=1, username="admin", role="admin"),
        session=SimpleNamespace(id=1, csrf_token="test-csrf"),
    )
    return TestClient(app)


@pytest.mark.mysql
def test_mediums_published_list_aggregates_editorial_social_and_manual_items() -> None:
    settings, url = _get_isolated_test_url()
    engine = create_mysql_engine(settings=settings, url_override=url)
    label = uuid4().hex[:8]
    now = utc_now_naive().replace(microsecond=0)

    website_id: int | None = None
    medium_ids: list[int] = []
    article_ids: list[int] = []
    topic_ids: list[int] = []
    profile_ids: list[int] = []
    social_profile_id: int | None = None
    social_post_ids: list[int] = []
    pub_record_ids: list[int] = []
    reservation_ids: list[int] = []
    manual_task_ids: list[int] = []

    with Session(engine, expire_on_commit=False) as db:
        try:
            site = Website(
                name=f"PubListSite-{label}",
                brand_name=f"PubList-{label}",
                domain=f"publist-{label}.example.test",
                status="active",
            )
            db.add(site)
            db.flush()
            website_id = site.id

            telegraph_plat = db.scalar(
                select(MediumPlatform).where(
                    MediumPlatform.category == "editorial",
                    MediumPlatform.key == "telegraph",
                )
            )
            facebook_plat = db.scalar(
                select(MediumPlatform).where(
                    MediumPlatform.category == "social",
                    MediumPlatform.key == "facebook",
                )
            )
            manual_plat = db.scalar(
                select(MediumPlatform).where(MediumPlatform.category == "manual")
            )
            native_fb = db.scalar(select(Platform).where(Platform.platform_key == "facebook"))
            assert telegraph_plat is not None
            assert facebook_plat is not None
            assert manual_plat is not None
            assert native_fb is not None

            svc = MediumService(db)
            ed_medium = svc.create_medium(
                MediumCreate(
                    account_name=f"Telegraph Pub {label}",
                    platform_id=telegraph_plat.id,
                    backlink_post_count=1,
                    backlink_post_frequency="daily",
                    random_post_count=1,
                    random_post_frequency="daily",
                )
            )
            soc_medium = svc.create_medium(
                MediumCreate(
                    account_name=f"Facebook Pub {label}",
                    platform_id=facebook_plat.id,
                    backlink_post_count=2,
                    backlink_post_frequency="daily",
                    random_post_count=2,
                    random_post_frequency="daily",
                )
            )
            man_medium = svc.create_medium(
                MediumCreate(
                    account_name=f"Manual Pub {label}",
                    platform_id=manual_plat.id,
                    backlink_post_count=1,
                    backlink_post_frequency="daily",
                )
            )
            medium_ids = [ed_medium.id, soc_medium.id, man_medium.id]

            # --- 1. Editorial articles (1 backlink w/ duplicate pub record, 1 random, 1 draft) ---
            cms_profile = ArticlePublishingProfile(
                website_id=site.id,
                platform="telegraph",
                medium_id=ed_medium.id,
                name=f"Telegraph Profile {label}",
                enabled=True,
                connection_status="connected",
            )
            db.add(cms_profile)
            db.flush()
            profile_ids.append(cms_profile.id)

            def _make_article(
                title: str,
                post_type: str,
                target_url: str | None,
                body_html: str,
                status: str = "published",
            ) -> EditorialArticle:
                th = hashlib.sha256(f"{title}-{label}-{uuid4().hex}".encode()).hexdigest()[:64]
                topic = EditorialTopic(
                    website_id=site.id,
                    title=title,
                    medium_id=ed_medium.id,
                    post_type=post_type,
                    topic_hash=th,
                    focus_keyphrase="slots guide" if post_type == "backlink_post" else "news",
                    target_platform="telegraph",
                    target_url=target_url,
                    status=status,
                )
                db.add(topic)
                db.flush()
                topic_ids.append(topic.id)
                art = EditorialArticle(
                    website_id=site.id,
                    topic_id=topic.id,
                    title=title,
                    slug=f"slug-{uuid4().hex[:8]}",
                    focus_keyphrase=topic.focus_keyphrase,
                    body_html=body_html,
                    status=status,
                )
                db.add(art)
                db.flush()
                article_ids.append(art.id)
                return art

            backlink_art = _make_article(
                f"Slots Strategy Guide {label}",
                "backlink_post",
                f"https://{site.domain}/slots",
                "<h2>Slots Strategy</h2><p>Learn how RTP and volatility shape your session.</p>",
            )
            random_art = _make_article(
                f"Weekend PBA Matchup Recap {label}",
                "random_post",
                f"https://{site.domain}/should-not-leak",
                "<h2>PBA Recap</h2><p>Ginebra edged TNT in an overtime thriller.</p>",
            )
            draft_art = _make_article(
                f"Unpublished Draft Article {label}",
                "backlink_post",
                f"https://{site.domain}/draft",
                "<p>Draft only</p>",
                status="draft",
            )

            # Older + newer pub record for same (article_id, medium_id) -> must dedupe to newest!
            db.add_all(
                [
                    ArticlePublicationRecord(
                        article_id=backlink_art.id,
                        medium_id=ed_medium.id,
                        profile_id=cms_profile.id,
                        idempotency_key=f"pub-old-{label}",
                        platform="telegraph",
                        published_url=f"https://telegra.ph/old-{label}",
                        status="published",
                        api_verified=True,
                        administrator_reported=False,
                        published_at=now - timedelta(hours=6),
                    ),
                    ArticlePublicationRecord(
                        article_id=backlink_art.id,
                        medium_id=ed_medium.id,
                        profile_id=cms_profile.id,
                        idempotency_key=f"pub-new-{label}",
                        platform="telegraph",
                        published_url=f"https://telegra.ph/slots-guide-{label}",
                        status="published",
                        api_verified=True,
                        administrator_reported=False,
                        published_at=now - timedelta(hours=1),
                    ),
                    ArticlePublicationRecord(
                        article_id=random_art.id,
                        medium_id=ed_medium.id,
                        profile_id=None,
                        idempotency_key=f"pub-rand-{label}",
                        platform="manual",
                        published_url=f"https://telegra.ph/pba-recap-{label}",
                        status="published",
                        api_verified=False,
                        administrator_reported=True,
                        published_at=now - timedelta(hours=2),
                    ),
                    ArticlePublicationRecord(
                        article_id=draft_art.id,
                        medium_id=ed_medium.id,
                        profile_id=cms_profile.id,
                        idempotency_key=f"pub-draft-{label}",
                        platform="telegraph",
                        published_url=None,
                        status="draft_created",
                        api_verified=True,
                        administrator_reported=False,
                        published_at=None,
                    ),
                ]
            )

            # --- 2. Social posts (1 API-verified backlink, 1 manual random, 1 draft) ---
            sprof = SocialProfile(
                website_id=site.id,
                platform_id=native_fb.id,
                medium_id=soc_medium.id,
                profile_name=f"FB Page {label}",
                is_active=True,
            )
            db.add(sprof)
            db.flush()
            social_profile_id = sprof.id

            soc_backlink = SocialPost(
                website_id=site.id,
                social_profile_id=sprof.id,
                platform_id=native_fb.id,
                title=f"Check Our Homepage Promo {label}",
                caption="Visit our homepage for the latest gaming guide.",
                assembled_content="Visit our homepage for the latest gaming guide.",
                source_url=f"https://{site.domain}/",
                target_url_with_utm=f"https://{site.domain}/?utm_source=facebook",
                status="approved",
                publishing_status="published",
                verification_status="verified",
                published_at=now - timedelta(minutes=30),
                published_url=f"https://facebook.com/posts/backlink-{label}",
            )
            soc_random = SocialPost(
                website_id=site.id,
                social_profile_id=sprof.id,
                platform_id=native_fb.id,
                title=None,
                caption=f"Arkham Horror digital edition drops soon {label}\nWho is playing co-op?",
                assembled_content=(
                    f"Arkham Horror digital edition drops soon {label}\nWho is playing co-op?"
                ),
                source_url=None,
                target_url_with_utm=None,
                website_content_id=None,
                status="approved",
                publishing_status="manually_published",
                verification_status="self_reported",
                published_at=now - timedelta(hours=3),
                published_url=f"https://facebook.com/posts/random-{label}",
            )
            soc_draft = SocialPost(
                website_id=site.id,
                social_profile_id=sprof.id,
                platform_id=native_fb.id,
                title=f"Draft Social Post {label}",
                caption="Still a draft",
                assembled_content="Still a draft",
                status="pending_review",
                publishing_status="unscheduled",
            )
            db.add_all([soc_backlink, soc_random, soc_draft])
            db.flush()
            social_post_ids = [soc_backlink.id, soc_random.id, soc_draft.id]

            rec = PublicationRecord(
                website_id=site.id,
                website_name_snapshot=site.name,
                social_profile_id=sprof.id,
                profile_name_snapshot=sprof.profile_name,
                platform_id=native_fb.id,
                platform_key="facebook",
                platform_display_name="Facebook",
                social_post_id=soc_backlink.id,
                publishing_method="api",
                verification_status="verified",
                outcome="published",
                idempotency_key=f"soc-pub-{label}",
                published_at=now - timedelta(minutes=30),
                published_url=f"https://facebook.com/posts/backlink-{label}",
                caption_snapshot=soc_backlink.assembled_content,
                source_url=soc_backlink.target_url_with_utm,
            )
            db.add(rec)
            db.flush()
            pub_record_ids.append(rec.id)

            # --- 3. Manual tasks (1 completed backlink, 1 pending) ---
            res_done = MediumReservation(
                medium_id=man_medium.id,
                website_id=site.id,
                post_type="backlink_post",
                scheduled_at=now - timedelta(hours=5),
                status="published",
                idempotency_key=f"man-done-{label}",
                published_at=now - timedelta(hours=4),
                published_url=f"https://forum.example.test/threads/{label}",
            )
            res_pending = MediumReservation(
                medium_id=man_medium.id,
                website_id=site.id,
                post_type="random_post",
                scheduled_at=now + timedelta(hours=2),
                status="reserved",
                idempotency_key=f"man-pend-{label}",
            )
            db.add_all([res_done, res_pending])
            db.flush()
            reservation_ids = [res_done.id, res_pending.id]

            task_done = MediumManualTask(
                reservation_id=res_done.id,
                caption=f"Community Forum Highlight {label}\nCheck out the full walkthrough.",
                target_url=f"https://{site.domain}/guide",
                media_urls=[],
                instructions="Post in gaming thread",
                completed_at=now - timedelta(hours=4),
            )
            task_pending = MediumManualTask(
                reservation_id=res_pending.id,
                caption=f"Pending Manual Task {label}",
                target_url=None,
                media_urls=[],
                instructions="",
            )
            db.add_all([task_done, task_pending])
            db.flush()
            manual_task_ids = [task_done.id, task_pending.id]
            db.commit()

            client = _build_client(db)

            # Verify published_count on GET /api/v1/mediums
            mediums_resp = client.get("/api/v1/mediums", params={"search": label})
            assert mediums_resp.status_code == 200
            counts_by_id = {
                item["id"]: item["published_count"] for item in mediums_resp.json()["items"]
            }
            assert counts_by_id == {
                ed_medium.id: 2,
                soc_medium.id: 2,
                man_medium.id: 1,
            }

            # Verify GET /api/v1/mediums/published returns all 5 items sorted newest-first
            pub_resp = client.get("/api/v1/mediums/published", params={"search": label})
            assert pub_resp.status_code == 200
            payload = pub_resp.json()
            assert payload["total"] == 5
            assert payload["total_pages"] == 1
            items = payload["items"]
            assert [i["source_kind"] for i in items] == [
                "social_post",
                "article",
                "article",
                "social_post",
                "manual_task",
            ]

            # Deduped article picked the newest URL
            bl_article_item = next(i for i in items if i["article_id"] == backlink_art.id)
            assert bl_article_item["published_url"] == f"https://telegra.ph/slots-guide-{label}"
            assert bl_article_item["api_verified"] is True
            assert bl_article_item["website_id"] == site.id
            assert bl_article_item["website_name"] == site.name
            assert bl_article_item["target_url"] == f"https://{site.domain}/slots"
            assert bl_article_item["editor_path"] == (
                f"/articles?id={backlink_art.id}&website_id={site.id}"
            )
            assert "Learn how RTP" in bl_article_item["excerpt"]

            # Random editorial article and random social post are strictly decoupled from websites
            rand_article_item = next(i for i in items if i["article_id"] == random_art.id)
            assert rand_article_item["post_type"] == "random_post"
            assert rand_article_item["website_id"] is None
            assert rand_article_item["website_name"] is None
            assert rand_article_item["target_url"] is None
            assert rand_article_item["administrator_reported"] is True

            rand_social_item = next(i for i in items if i["social_post_id"] == soc_random.id)
            assert rand_social_item["post_type"] == "random_post"
            assert rand_social_item["website_id"] is None
            assert rand_social_item["website_name"] is None
            assert rand_social_item["target_url"] is None
            assert rand_social_item["administrator_reported"] is True
            assert rand_social_item["title"].startswith("Arkham Horror digital edition")

            # Backlink social post carries API verification + target URL + deep link
            bl_social_item = next(i for i in items if i["social_post_id"] == soc_backlink.id)
            assert bl_social_item["post_type"] == "backlink_post"
            assert bl_social_item["api_verified"] is True
            assert bl_social_item["website_id"] == site.id
            assert bl_social_item["editor_path"] == f"/social-media?post_id={soc_backlink.id}"

            # Completed manual task appears; pending manual task does not
            man_item = next(i for i in items if i["manual_task_id"] == task_done.id)
            assert man_item["published_url"] == f"https://forum.example.test/threads/{label}"
            assert man_item["administrator_reported"] is True
            assert man_item["website_id"] == site.id

            # Verify per-medium endpoint + 404 on unknown medium
            ed_only = client.get(f"/api/v1/mediums/{ed_medium.id}/published")
            assert ed_only.status_code == 200
            assert ed_only.json()["total"] == 2
            assert all(i["medium_id"] == ed_medium.id for i in ed_only.json()["items"])

            missing = client.get("/api/v1/mediums/999999999/published")
            assert missing.status_code == 404

            # Verify filters: website_id excludes random posts; post_type=random_post returns 2
            site_only = client.get(
                "/api/v1/mediums/published",
                params={"search": label, "website_id": site.id},
            )
            assert site_only.status_code == 200
            assert site_only.json()["total"] == 3
            assert all(i["post_type"] == "backlink_post" for i in site_only.json()["items"])

            random_only = client.get(
                "/api/v1/mediums/published",
                params={"search": label, "post_type": "random_post"},
            )
            assert random_only.status_code == 200
            assert random_only.json()["total"] == 2

            # Verify pagination
            page2 = client.get(
                "/api/v1/mediums/published",
                params={"search": label, "page": 2, "page_size": 2},
            )
            assert page2.status_code == 200
            p2 = page2.json()
            assert p2["total"] == 5
            assert p2["total_pages"] == 3
            assert len(p2["items"]) == 2
        finally:
            db.rollback()
            if manual_task_ids:
                db.execute(delete(MediumManualTask).where(MediumManualTask.id.in_(manual_task_ids)))
            if reservation_ids:
                db.execute(
                    delete(MediumReservation).where(MediumReservation.id.in_(reservation_ids))
                )
            if pub_record_ids:
                db.execute(
                    delete(PublicationRecord).where(PublicationRecord.id.in_(pub_record_ids))
                )
            if social_post_ids:
                db.execute(delete(SocialPost).where(SocialPost.id.in_(social_post_ids)))
            if social_profile_id is not None:
                db.execute(delete(SocialProfile).where(SocialProfile.id == social_profile_id))
            if article_ids:
                db.execute(
                    delete(ArticlePublicationRecord).where(
                        ArticlePublicationRecord.article_id.in_(article_ids)
                    )
                )
                db.execute(delete(EditorialArticle).where(EditorialArticle.id.in_(article_ids)))
            if topic_ids:
                db.execute(delete(EditorialTopic).where(EditorialTopic.id.in_(topic_ids)))
            if profile_ids:
                db.execute(
                    delete(ArticlePublishingProfile).where(
                        ArticlePublishingProfile.id.in_(profile_ids)
                    )
                )
            if medium_ids:
                db.execute(
                    delete(WebsiteMediumAssignment).where(
                        WebsiteMediumAssignment.medium_id.in_(medium_ids)
                    )
                )
                db.execute(delete(Medium).where(Medium.id.in_(medium_ids)))
            if website_id is not None:
                db.execute(delete(Website).where(Website.id == website_id))
            db.commit()
    engine.dispose()
