"""End-to-end MySQL tests for Content Approval backlink exclusion across Editorial & Social."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import sessionmaker

from app.config import BACKEND_ROOT
from app.core.exceptions import ValidationAppError
from app.models.activity_log import ActivityLog
from app.models.content_approval import ContentApproval, ContentApprovalHistory
from app.models.content_keyword import ContentKeyword, ContentKeywordRevision
from app.models.editorial import EditorialPlan, EditorialTopic
from app.models.medium import Medium, MediumPlatform, MediumReservation
from app.models.platform import Platform
from app.models.social_post import SocialPost, SocialPostRevision
from app.models.social_profile import SocialProfile
from app.models.user import User
from app.models.website import Website
from app.models.website_content import WebsiteContent
from app.repositories.activity_log_repo import SQLAlchemyActivityLogRepository
from app.repositories.ai_repo import SQLAlchemyAiRepository
from app.repositories.automation_integration_repo import AutomationIntegrationRepository
from app.repositories.category_repo import SQLAlchemyWebsiteCategoryRepository
from app.repositories.content_repo import SQLAlchemyContentRepository
from app.repositories.editorial_repo import SQLAlchemyEditorialRepository
from app.repositories.keyword_approval_repo import SQLAlchemyKeywordApprovalRepository
from app.repositories.media_repo import SQLAlchemyMediaRepository
from app.repositories.medium_repo import MediumRepository
from app.repositories.settings_repo import SQLAlchemySettingsRepository
from app.repositories.social_post_repo import SQLAlchemySocialPostRepository
from app.repositories.social_profile_repo import SQLAlchemySocialProfileRepository
from app.repositories.website_repo import SQLAlchemyWebsiteRepository
from app.schemas.ai import GenerateSocialRequest
from app.schemas.keyword_approval import ApproveContentRequest
from app.schemas.medium import MediumCreate
from app.services.ai.generation_service import AiGenerationService
from app.services.content_approval_service import ContentApprovalService
from app.services.editorial.editorial_service import EditorialService
from app.services.mediums import MediumService
from app.services.monitoring.health_service import HealthService
from app.services.scanner.security import SafeHttpFetcher
from app.services.settings_service import SettingsService
from tests.test_phase6_1_editorial_mysql import _get_isolated_test_url


@pytest.mark.mysql
def test_exclude_from_backlinks_blocks_editorial_and_social_generation() -> None:
    settings, test_url = _get_isolated_test_url()
    alembic_cfg = AlembicConfig(str(Path(BACKEND_ROOT) / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(Path(BACKEND_ROOT) / "migrations"))
    alembic_cfg.set_main_option("sqlalchemy.url", test_url)
    alembic_command.upgrade(alembic_cfg, "head")

    engine = create_engine(test_url, pool_pre_ping=True)
    sessions = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    suffix = uuid4().hex[:8]
    website_id: int | None = None
    medium_ids: list[int] = []
    profile_id: int | None = None

    try:
        with sessions() as db:
            site = Website(
                name=f"Exclude Site {suffix}",
                brand_name=f"Exclude Brand {suffix}",
                domain=f"excl-{suffix}.example.test",
                status="active",
                initial_scan_completed=True,
                auto_generate=True,
                auto_generate_require_published_at=False,
                primary_language="en",
            )
            db.add(site)
            db.flush()
            website_id = site.id

            now = datetime.now(UTC).replace(tzinfo=None)
            allowed_url = f"https://{site.domain}/allowed-guide"
            excluded_url = f"https://{site.domain}/excluded-guide"
            allowed_page = WebsiteContent(
                website_id=site.id,
                url=allowed_url,
                canonical_url=allowed_url,
                url_hash="allow-" + uuid4().hex[:54],
                content_hash="hallow-" + uuid4().hex[:53],
                title=f"Allowed Guide {suffix}",
                extracted_content="Detailed editorial guide with rich technical insights. " * 20,
                optimized_context="Allowed technical guide summary for social & editorial posts.",
                extraction_status="extracted",
                content_type="blog_post",
                published_at=now - timedelta(days=1),
            )
            excluded_page = WebsiteContent(
                website_id=site.id,
                url=excluded_url,
                canonical_url=excluded_url,
                url_hash="excl-" + uuid4().hex[:55],
                content_hash="hexcl-" + uuid4().hex[:54],
                title=f"Excluded Guide {suffix}",
                extracted_content="Page excluded from backlinks in Content Approval. " * 20,
                optimized_context="Excluded page summary that must stay out of backlink flows.",
                extraction_status="extracted",
                content_type="blog_post",
                published_at=now - timedelta(days=1),
            )
            db.add_all([allowed_page, excluded_page])
            db.flush()

            admin = db.scalar(select(User).limit(1))
            user_id = admin.id if admin else None
            activity_repo = SQLAlchemyActivityLogRepository(db)
            kw_repo = SQLAlchemyKeywordApprovalRepository(db)
            website_repo = SQLAlchemyWebsiteRepository(db)
            content_repo = SQLAlchemyContentRepository(db)
            ai_repo = SQLAlchemyAiRepository(db)
            settings_service = SettingsService(
                settings=settings,
                settings_repo=SQLAlchemySettingsRepository(db),
                activity_repo=activity_repo,
            )
            approval_svc = ContentApprovalService(
                settings=settings,
                keyword_approval_repo=kw_repo,
                content_repo=content_repo,
                website_repo=website_repo,
                media_repo=SQLAlchemyMediaRepository(db),
                activity_repo=activity_repo,
                ai_repo=ai_repo,
                provider_client=object(),
            )
            approval_svc.approve_content(
                allowed_page.id,
                ApproveContentRequest(
                    focus_keyphrase=f"allowed keyphrase {suffix}",
                    secondary_keywords=["seo guide"],
                    trigger_auto_generation=False,
                ),
                user_id=user_id,
                ip_address=None,
            )
            approval_svc.approve_content(
                excluded_page.id,
                ApproveContentRequest(
                    focus_keyphrase=f"excluded keyphrase {suffix}",
                    secondary_keywords=["do not link"],
                    trigger_auto_generation=False,
                ),
                user_id=user_id,
                ip_address=None,
            )

            # Toggle Exclude Backlink ON for excluded_page
            toggled = approval_svc.set_backlink_exclusion(
                excluded_page.id,
                exclude_from_backlinks=True,
                user_id=user_id,
                ip_address=None,
            )
            assert toggled.exclude_from_backlinks is True

            # Keyword Map without filter still displays flag; filtered hides excluded page
            all_map = approval_svc.list_keyword_map(website_id=site.id, approved_only=True)
            assert {item.content_id for item in all_map.items} == {
                allowed_page.id,
                excluded_page.id,
            }
            backlink_map = approval_svc.list_keyword_map(
                website_id=site.id,
                approved_only=True,
                exclude_backlink_excluded=True,
            )
            assert [item.content_id for item in backlink_map.items] == [allowed_page.id]

            # Internal links helper omits excluded page
            internal = approval_svc.reuse_service.find_relevant_internal_links(
                website_id=site.id,
                exclude_content_id=0,
                query_phrases=["excluded keyphrase", "do not link", "allowed keyphrase"],
            )
            assert [item["url"] for item in internal] == [allowed_url]

            # Create active Editorial & Social platforms/mediums and social profile
            fb_platform = db.scalar(select(Platform).where(Platform.platform_key == "facebook"))
            assert fb_platform is not None
            ed_platform = db.scalar(
                select(MediumPlatform).where(MediumPlatform.category == "editorial").limit(1)
            )
            soc_platform = db.scalar(
                select(MediumPlatform).where(
                    MediumPlatform.category == "social",
                    MediumPlatform.key == "facebook",
                )
            )
            assert ed_platform is not None and soc_platform is not None

            medium_service = MediumService(db)
            ed_medium = medium_service.create_medium(
                MediumCreate(
                    account_name=f"Editorial Excl {suffix}",
                    platform_id=ed_platform.id,
                    is_active=True,
                    backlink_post_count=1,
                    backlink_post_frequency="daily",
                )
            )
            medium_ids.append(ed_medium.id)
            soc_medium = medium_service.create_medium(
                MediumCreate(
                    account_name=f"Social Excl {suffix}",
                    platform_id=soc_platform.id,
                    is_active=True,
                    backlink_post_count=1,
                    backlink_post_frequency="daily",
                )
            )
            medium_ids.append(soc_medium.id)

            profile = SocialProfile(
                website_id=site.id,
                platform_id=fb_platform.id,
                medium_id=soc_medium.id,
                profile_name=f"FB Page {suffix}",
                is_active=True,
                generation_enabled=True,
                automatic_generation_enabled=True,
                publishing_method="manual",
                credential_status="not_required",
                publishing_eligibility_status="manual_only",
            )
            db.add(profile)
            db.commit()
            profile_id = profile.id

            # MediumRepository backlink approval lookup rejects excluded page
            med_repo = MediumRepository(db)
            assert med_repo.approval_matches(site.id, allowed_url) is True
            assert med_repo.approval_matches(site.id, excluded_url) is False

            # EditorialService rejects creating a backlink topic for excluded_page
            fetcher = SafeHttpFetcher(settings=settings)
            ed_repo = SQLAlchemyEditorialRepository(db)
            ed_service = EditorialService(
                settings=settings,
                website_repo=website_repo,
                content_repo=content_repo,
                keyword_repo=kw_repo,
                editorial_repo=ed_repo,
                fetcher=fetcher,
                medium_service=medium_service,
                ai_repo=ai_repo,
            )
            try:
                with pytest.raises(ValidationAppError, match="excluded from backlink"):
                    ed_service.create_topic(
                        site.id,
                        {
                            "title": f"Blocked Backlink Topic {suffix}",
                            "focus_keyphrase": f"excluded keyphrase {suffix}",
                            "medium_id": ed_medium.id,
                            "post_type": "backlink_post",
                            "target_content_id": excluded_page.id,
                            "target_publish_at": datetime.now(UTC) + timedelta(days=1),
                        },
                        user_id=user_id,
                    )

                # Weekly plan (Editorial + Social) only generates backlinks for allowed_page
                plan_start = datetime.now(UTC) + timedelta(hours=2)
                plan = ed_service.generate_weekly_plan(
                    starts_at=plan_start,
                    ends_at=plan_start + timedelta(days=2),
                    website_id=site.id,
                    user_id=user_id,
                )
                assert plan["editorial_backlink_created"] >= 1
                assert plan["social_backlink_created"] >= 1

                topics = list(
                    db.scalars(select(EditorialTopic).where(EditorialTopic.website_id == site.id))
                )
                assert topics and all(t.target_content_id == allowed_page.id for t in topics)

                social_posts = list(
                    db.scalars(select(SocialPost).where(SocialPost.website_id == site.id))
                )
                assert social_posts
                assert all(p.website_content_id == allowed_page.id for p in social_posts)
            finally:
                fetcher.close()

            # Social auto/manual AI draft generation also skips/blocks excluded_page
            integration_repo = AutomationIntegrationRepository(db)
            cand = integration_repo.social_candidate(
                site.id, [profile.id], require_published_at=False
            )
            assert cand is None or cand.id != excluded_page.id

            ai_svc = AiGenerationService(
                settings=settings,
                ai_repo=ai_repo,
                website_repo=website_repo,
                category_repo=SQLAlchemyWebsiteCategoryRepository(db),
                content_repo=content_repo,
                social_profile_repo=SQLAlchemySocialProfileRepository(db),
                social_post_repo=SQLAlchemySocialPostRepository(db),
                activity_repo=activity_repo,
                health_service=HealthService(settings=settings),
                settings_service=settings_service,
                provider_client=object(),
                dispatcher=lambda _id: None,
                keyword_approval_repo=kw_repo,
                editorial_repo=ed_repo,
            )
            assert ai_svc.enqueue_auto_scan_generation(website=site, content=excluded_page) is None
            with pytest.raises(ValidationAppError, match="excluded from backlink"):
                ai_svc.enqueue_social_generation(
                    excluded_page.id,
                    GenerateSocialRequest(),
                    user_id=user_id,
                    ip_address=None,
                    dispatch=False,
                )
    finally:
        with sessions() as db:
            if website_id is not None:
                db.execute(delete(ActivityLog).where(ActivityLog.message.contains(suffix)))
                post_ids = list(
                    db.scalars(select(SocialPost.id).where(SocialPost.website_id == website_id))
                )
                if post_ids:
                    db.execute(
                        delete(SocialPostRevision).where(
                            SocialPostRevision.social_post_id.in_(post_ids)
                        )
                    )
                db.execute(delete(SocialPost).where(SocialPost.website_id == website_id))
                db.execute(delete(EditorialTopic).where(EditorialTopic.website_id == website_id))
                db.execute(delete(EditorialPlan).where(EditorialPlan.website_id == website_id))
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
            if profile_id is not None:
                db.execute(delete(SocialProfile).where(SocialProfile.id == profile_id))
            if medium_ids:
                db.execute(
                    delete(MediumReservation).where(MediumReservation.medium_id.in_(medium_ids))
                )
                db.execute(delete(Medium).where(Medium.id.in_(medium_ids)))
            if website_id is not None:
                db.execute(delete(Website).where(Website.id == website_id))
            db.commit()
    engine.dispose()
