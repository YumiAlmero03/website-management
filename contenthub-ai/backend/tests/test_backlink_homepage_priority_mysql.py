"""Tests verifying homepage-first priority for backlink planning and selection."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.database import create_mysql_engine
from app.models.base import utc_now_naive
from app.models.content_approval import ContentApproval
from app.models.content_keyword import ContentKeyword
from app.models.editorial import EditorialPlan, EditorialTopic
from app.models.medium import Medium, MediumPlatform, MediumReservation, WebsiteMediumAssignment
from app.models.platform import Platform
from app.models.social_post import SocialPost, SocialPostRevision
from app.models.social_profile import SocialProfile
from app.models.website import Website
from app.models.website_content import WebsiteContent
from app.repositories.ai_repo import SQLAlchemyAiRepository
from app.repositories.content_repo import SQLAlchemyContentRepository
from app.repositories.editorial_repo import SQLAlchemyEditorialRepository
from app.repositories.keyword_approval_repo import SQLAlchemyKeywordApprovalRepository
from app.repositories.website_repo import SQLAlchemyWebsiteRepository
from app.schemas.medium import MediumCreate
from app.services.editorial.editorial_service import EditorialService
from app.services.medium_scheduling import MANILA, calendar_period_window
from app.services.mediums import MediumService
from app.services.scanner.security import SafeHttpFetcher
from tests.test_mysql_live import _get_isolated_test_url


def test_is_homepage_content_identifies_type_and_root_urls() -> None:
    assert EditorialService._is_homepage_content(
        SimpleNamespace(content_type="homepage", url="https://sg77.example/home", canonical_url="")
    )
    assert EditorialService._is_homepage_content(
        SimpleNamespace(content_type="page", url="https://sg77.example/", canonical_url=None)
    )
    assert EditorialService._is_homepage_content(
        SimpleNamespace(content_type="article", url="https://sg77.example", canonical_url=None)
    )
    assert not EditorialService._is_homepage_content(
        SimpleNamespace(
            content_type="page",
            url="https://sg77.example/slots",
            canonical_url="https://sg77.example/slots",
        )
    )
    assert not EditorialService._is_homepage_content(
        SimpleNamespace(
            content_type="page",
            url="https://sg77.example/?page=2",
            canonical_url="https://sg77.example/?page=2",
        )
    )


@pytest.mark.mysql
def test_backlinks_prioritize_homepage_before_other_pages_across_editorial_and_social() -> None:
    settings, url = _get_isolated_test_url()
    engine = create_mysql_engine(settings=settings, url_override=url)
    label = uuid4().hex[:8]
    website_id: int | None = None
    medium_ids: list[int] = []

    with Session(engine, expire_on_commit=False) as db:
        fetcher = SafeHttpFetcher(settings=settings)
        try:
            now = utc_now_naive()
            site = Website(
                name=f"hp-prio-{label}",
                brand_name=f"HpBrand-{label}",
                domain=f"hp-{label}.example.test",
                status="active",
            )
            db.add(site)
            db.flush()
            website_id = site.id

            def _seed_page(
                path: str,
                content_type: str,
                title: str,
                focus_kw: str,
                updated_at: datetime,
            ) -> WebsiteContent:
                page_url = f"https://{site.domain}{path}"
                h = hashlib.sha256(page_url.encode("utf-8")).hexdigest()[:64]
                wc = WebsiteContent(
                    website_id=site.id,
                    url=page_url,
                    canonical_url=page_url,
                    url_hash=h,
                    title=title,
                    content_type=content_type,
                    word_count=200,
                    extracted_content=f"{title} details " * 20,
                    content_hash=h,
                    extraction_status="extracted",
                    is_excluded=False,
                )
                db.add(wc)
                db.flush()
                db.add(
                    ContentApproval(
                        website_id=site.id,
                        website_content_id=wc.id,
                        status="approved",
                        submitted_content_hash=h,
                        exclude_from_backlinks=False,
                    )
                )
                db.add(
                    ContentKeyword(
                        website_id=site.id,
                        website_content_id=wc.id,
                        focus_keyphrase=focus_kw,
                        secondary_keywords_json=[f"{focus_kw} guide"],
                        anchor_text_variations_json=[focus_kw],
                        approval_status="approved",
                        updated_at=updated_at,
                    )
                )
                db.flush()
                return wc

            # Seed homepage with an OLDER updated_at and inner pages with NEWER timestamps.
            # Without homepage-first priority, newer inner pages would be selected first!
            home = _seed_page(
                "/",
                "homepage",
                f"HpBrand-{label} Official Home",
                f"hpbrand official {label}",
                now - timedelta(days=10),
            )
            slots = _seed_page(
                "/slots",
                "page",
                f"Online Slots {label}",
                f"online slots {label}",
                now - timedelta(hours=2),
            )
            promos = _seed_page(
                "/promotions",
                "page",
                f"Welcome Promotions {label}",
                f"welcome promotions {label}",
                now - timedelta(minutes=10),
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
            fb_native = db.scalar(select(Platform).where(Platform.platform_key == "facebook"))
            assert wp_plat is not None and fb_plat is not None and fb_native is not None

            medium_service = MediumService(db)
            wp_med = medium_service.create_medium(
                MediumCreate(
                    platform_id=wp_plat.id,
                    account_name=f"WP Backlink {label}",
                    backlink_post_count=2,
                    backlink_post_frequency="weekly",
                    random_post_count=0,
                    random_post_frequency="weekly",
                )
            )
            fb_med = medium_service.create_medium(
                MediumCreate(
                    platform_id=fb_plat.id,
                    account_name=f"FB Backlink {label}",
                    backlink_post_count=2,
                    backlink_post_frequency="weekly",
                    random_post_count=0,
                    random_post_frequency="weekly",
                )
            )
            medium_ids.extend([wp_med.id, fb_med.id])
            db.add(
                SocialProfile(
                    website_id=site.id,
                    platform_id=fb_native.id,
                    medium_id=fb_med.id,
                    profile_name=f"FB Backlink {label}",
                    publishing_method="manual",
                    is_active=True,
                    generation_enabled=True,
                )
            )
            db.commit()

            kw_repo = SQLAlchemyKeywordApprovalRepository(db)
            rows, total = kw_repo.list_approved_keyword_entries(
                website_id=site.id,
                approved_only=True,
                exclude_backlink_excluded=True,
                page=1,
                page_size=10,
            )
            assert total == 3
            assert rows[0][0].id == home.id

            ed_service = EditorialService(
                settings=settings,
                website_repo=SQLAlchemyWebsiteRepository(db),
                content_repo=SQLAlchemyContentRepository(db),
                keyword_repo=kw_repo,
                editorial_repo=SQLAlchemyEditorialRepository(db),
                fetcher=fetcher,
                medium_service=medium_service,
                ai_repo=SQLAlchemyAiRepository(db),
            )

            # Before planning, topic suggestions for backlinks prioritize the homepage first.
            suggestions = ed_service.suggest_topics(
                site.id, post_type="backlink_post", medium_id=wp_med.id, count=3
            )
            assert suggestions["items"]
            assert suggestions["items"][0]["target_url"] == home.url

            base_mon, _ = calendar_period_window(
                datetime.now(MANILA).date() + timedelta(days=7), "weekly"
            )
            plan_res = ed_service.generate_weekly_plan(
                starts_at=base_mon.replace(tzinfo=UTC),
                ends_at=(base_mon + timedelta(days=7) - timedelta(seconds=1)).replace(tzinfo=UTC),
                website_id=site.id,
                user_id=None,
            )
            assert plan_res["editorial_backlink_created"] == 2
            assert plan_res["social_backlink_created"] == 2

            # Editorial WordPress backlinks: 1st scheduled slot is homepage, 2nd is an inner page.
            wp_topics = list(
                db.scalars(
                    select(EditorialTopic)
                    .where(
                        EditorialTopic.website_id == site.id,
                        EditorialTopic.medium_id == wp_med.id,
                        EditorialTopic.post_type == "backlink_post",
                    )
                    .order_by(EditorialTopic.target_publish_at.asc(), EditorialTopic.id.asc())
                )
            )
            assert len(wp_topics) == 2
            assert wp_topics[0].target_content_id == home.id
            assert wp_topics[1].target_content_id in {slots.id, promos.id}

            # Social Facebook backlinks: 1st scheduled slot is homepage, 2nd is an inner page.
            fb_posts = list(
                db.scalars(
                    select(SocialPost)
                    .where(SocialPost.website_id == site.id)
                    .order_by(SocialPost.scheduled_for.asc(), SocialPost.id.asc())
                )
            )
            assert len(fb_posts) == 2
            assert fb_posts[0].website_content_id == home.id
            assert fb_posts[1].website_content_id in {slots.id, promos.id}

            # After WordPress used homepage + newest inner page, next suggestion skips homepage
            # and offers the remaining unused inner page.
            remaining_sugg = ed_service.suggest_topics(
                site.id, post_type="backlink_post", medium_id=wp_med.id, count=3
            )
            assert all(item["target_url"] != home.url for item in remaining_sugg["items"])
        finally:
            fetcher.close()
            db.close()
            with engine.begin() as conn:
                if website_id is not None:
                    post_ids = list(
                        conn.scalars(
                            select(SocialPost.id).where(SocialPost.website_id == website_id)
                        )
                    )
                    if post_ids:
                        conn.execute(
                            delete(SocialPostRevision).where(
                                SocialPostRevision.social_post_id.in_(post_ids)
                            )
                        )
                        conn.execute(delete(SocialPost).where(SocialPost.id.in_(post_ids)))
                    conn.execute(
                        delete(SocialProfile).where(SocialProfile.website_id == website_id)
                    )
                    conn.execute(
                        delete(EditorialTopic).where(EditorialTopic.website_id == website_id)
                    )
                    conn.execute(
                        delete(EditorialPlan).where(EditorialPlan.website_id == website_id)
                    )
                    conn.execute(
                        delete(MediumReservation).where(
                            MediumReservation.website_id == website_id
                        )
                    )
                    conn.execute(
                        delete(WebsiteMediumAssignment).where(
                            WebsiteMediumAssignment.website_id == website_id
                        )
                    )
                    conn.execute(
                        delete(ContentKeyword).where(ContentKeyword.website_id == website_id)
                    )
                    conn.execute(
                        delete(ContentApproval).where(ContentApproval.website_id == website_id)
                    )
                    conn.execute(
                        delete(WebsiteContent).where(WebsiteContent.website_id == website_id)
                    )
                if medium_ids:
                    conn.execute(delete(Medium).where(Medium.id.in_(medium_ids)))
                if website_id is not None:
                    conn.execute(delete(Website).where(Website.id == website_id))
            engine.dispose()
