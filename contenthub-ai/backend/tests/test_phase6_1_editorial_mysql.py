from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.database import create_mysql_engine
from app.models.base import utc_now_naive
from app.models.content_source import ContentSource, ContentSourceItem, ContentSourceWebsite
from app.models.editorial import EditorialArticle, EditorialPlan, EditorialTopic
from app.models.medium import Medium, MediumPlatform, MediumReservation
from app.models.website import Website
from app.repositories.content_repo import SQLAlchemyContentRepository
from app.repositories.editorial_repo import SQLAlchemyEditorialRepository
from app.repositories.keyword_approval_repo import SQLAlchemyKeywordApprovalRepository
from app.repositories.website_repo import SQLAlchemyWebsiteRepository
from app.schemas.medium import MediumCreate
from app.services.automation_handlers import HandlerRegistry
from app.services.editorial.editorial_service import EditorialService
from app.services.mediums import MediumService
from app.services.scanner.security import SafeHttpFetcher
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
        db.add(ContentSourceWebsite(website_id=site.id, source_id=source.id))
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
