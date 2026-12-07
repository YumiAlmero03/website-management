"""End-to-end isolated MySQL tests for Telegraph auto-publishing."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import sessionmaker

from app.core.security import encrypt_secret
from app.models.ai_generation_job import AiGenerationJob
from app.models.ai_generation_log import AiGenerationLog
from app.models.ai_provider import AiProvider
from app.models.content_source import ContentSource, ContentSourceItem
from app.models.editorial import (
    ArticlePublicationJob,
    ArticlePublicationRecord,
    ArticlePublishingProfile,
    EditorialArticle,
    EditorialPlan,
    EditorialTopic,
)
from app.models.medium import Medium, MediumPlatform, MediumReservation
from app.models.user import User
from app.models.website import Website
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
from app.services.ai.localai import LocalAiProvider
from app.services.ai.provider import ProviderGenerationResult
from app.services.automation_handlers import HandlerRegistry
from app.services.editorial.article_publishing_service import (
    ArticlePublisherHttpClient,
    ArticlePublishingService,
)
from app.services.editorial.editorial_service import EditorialService
from app.services.mediums import MediumService
from app.services.monitoring.health_service import HealthService
from app.services.scanner.security import SafeHttpFetcher
from app.services.settings_service import SettingsService
from tests.test_phase6_1_editorial_mysql import _get_isolated_test_url


@pytest.mark.mysql
def test_telegraph_medium_auto_publish_pipeline_end_to_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, test_url = _get_isolated_test_url()
    engine = create_engine(test_url, pool_pre_ping=True)
    sessions = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    suffix = uuid4().hex[:8]
    website_id: int | None = None
    source_id: int | None = None
    medium_id: int | None = None
    profile_id: int | None = None
    ai_provider_id: int | None = None
    telegraph_calls: list[str] = []

    def telegraph_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.telegra.ph"
        telegraph_calls.append(request.url.path)
        form = parse_qs(request.content.decode())
        if request.url.path == "/createAccount":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": {
                        "short_name": form.get("short_name", ["Test"])[0],
                        "access_token": f"tg-token-{suffix}",
                    },
                },
            )
        if request.url.path == "/getAccountInfo":
            assert form.get("access_token") == [f"tg-token-{suffix}"]
            return httpx.Response(
                200,
                json={"ok": True, "result": {"short_name": "Telegraph QA"}},
            )
        if request.url.path == "/createPage":
            assert form.get("access_token") == [f"tg-token-{suffix}"]
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": {
                        "path": f"Auto-Telegraph-{suffix}",
                        "url": f"https://telegra.ph/Auto-Telegraph-{suffix}",
                    },
                },
            )
        return httpx.Response(404, json={"ok": False})

    monkeypatch.setattr(
        LocalAiProvider,
        "generate_article",
        lambda self, **_kw: ProviderGenerationResult(
            raw_text=(
                '{"title": "Telegraph Automated Article", '
                '"seo_title": "Telegraph Auto SEO", '
                '"meta_description": "Automated publishing to Telegraph.", '
                '"body_html": "<h3>Telegraph Insights</h3><p>'
                + ("Telegraph publishing automation content. " * 45)
                + '</p>"}'
            ),
            model_name="localai-test",
            latency_ms=12,
            measured_input_tokens=40,
            measured_output_tokens=180,
            total_measured_tokens=220,
            raw_usage_available=True,
        ),
    )

    try:
        with sessions() as db:
            site = Website(
                name=f"Telegraph Site {suffix}",
                domain=f"tg-{suffix}.example.test",
                status="active",
                initial_scan_completed=True,
                primary_language="en",
            )
            source = ContentSource(
                name=f"Telegraph Source {suffix}",
                source_type="manual_reference",
                usage_modes=["use_reference"],
            )
            db.add_all([site, source])
            db.flush()
            website_id = site.id
            source_id = source.id
            db.add(
                ContentSourceItem(
                    source_id=source.id,
                    source_url=f"https://example.test/tg-ref/{suffix}",
                    original_id=f"tg-ref-{suffix}",
                    identity_hash=f"tg-ident-{suffix}",
                    title=f"Telegraph Reference {suffix}",
                    extracted_text="Verified reference context for Telegraph auto publishing.",
                    published_at=datetime.now(UTC).replace(tzinfo=None),
                    content_hash=f"tg-hash-{suffix}",
                    retrieval_method="manual",
                )
            )
            db.flush()

            local_provider = AiProvider(
                name=f"LocalAI {suffix}",
                provider_type="localai",
                is_default=False,
                is_active=True,
                generation_enabled=True,
                selected_model="localai-test",
                base_url="http://127.0.0.1:8081/v1",
                encrypted_api_key=encrypt_secret("unused", settings.app_encryption_key),
                last_test_status="connected",
            )
            db.add(local_provider)
            db.flush()
            ai_provider_id = local_provider.id

            platform = db.scalar(
                select(MediumPlatform).where(
                    MediumPlatform.category == "editorial",
                    MediumPlatform.key == "telegraph",
                )
            )
            assert platform is not None
            db.commit()

            medium_service = MediumService(db)
            medium = medium_service.create_medium(
                MediumCreate(
                    account_name=f"Telegraph Hub {suffix}",
                    platform_id=platform.id,
                    is_active=True,
                    random_post_count=2,
                    random_post_frequency="daily",
                )
            )
            medium_id = medium.id

            http_client = ArticlePublisherHttpClient(
                settings=settings,
                transport=httpx.MockTransport(telegraph_handler),
            )
            editorial_repo = SQLAlchemyEditorialRepository(db)
            website_repo = SQLAlchemyWebsiteRepository(db)
            pub_service = ArticlePublishingService(
                settings=settings,
                website_repo=website_repo,
                editorial_repo=editorial_repo,
                http_client=http_client,
                dispatcher=lambda _job_id: None,
                medium_service=medium_service,
            )

            created_profile = pub_service.create_telegraph_medium_account(medium.id)
            profile_id = created_profile.id
            assert created_profile.connection_status == "connected"
            assert created_profile.has_credentials is True
            pub_service.configure_telegraph_medium(
                medium.id,
                {"author_name": "Telegraph Bot", "auto_publish_enabled": True},
            )
            medium_state = medium_service.get_medium(medium.id)
            assert medium_state.telegraph is not None
            assert medium_state.telegraph.auto_publish_enabled is True
            assert medium_state.telegraph.enabled is True

            activity_repo = SQLAlchemyActivityLogRepository(db)
            ai_service = AiGenerationService(
                settings=settings,
                ai_repo=SQLAlchemyAiRepository(db),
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

            admin_user = db.scalar(select(User).limit(1))
            user_id = admin_user.id if admin_user else None

            fetcher = SafeHttpFetcher(settings=settings)
            try:
                ed_service = EditorialService(
                    settings=settings,
                    website_repo=website_repo,
                    content_repo=SQLAlchemyContentRepository(db),
                    keyword_repo=SQLAlchemyKeywordApprovalRepository(db),
                    editorial_repo=editorial_repo,
                    fetcher=fetcher,
                    medium_service=medium_service,
                    ai_repo=SQLAlchemyAiRepository(db),
                    ai_generation_service=ai_service,
                    article_publishing_service=pub_service,
                )
                future_time = datetime.now(UTC) + timedelta(minutes=10)
                topic = ed_service.create_topic(
                    site.id,
                    {
                        "title": f"Auto Publish Guide {suffix}",
                        "focus_keyphrase": f"telegraph guide {suffix}",
                        "medium_id": medium.id,
                        "post_type": "random_post",
                        "content_source_id": source.id,
                        "target_publish_at": future_time,
                    },
                    user_id=user_id,
                )
                assert topic.status == "idea"

                # Approving topic triggers article creation + queued AI draft
                ed_service.update_topic(site.id, topic.id, {"status": "approved"}, user_id=user_id)
                article = editorial_repo.get_article_for_topic(site.id, topic.id)
                assert article is not None
                ai_job = db.scalar(
                    select(AiGenerationJob).where(AiGenerationJob.website_id == site.id)
                )
                assert ai_job is not None

                # Execute AI generation (picks LocalAI because no Gemini key is configured)
                completed_ai = ai_service.execute_job(ai_job.id)
                assert completed_ai.status == "completed", (
                    f"{completed_ai.error_code}: {completed_ai.error_message}"
                )
                refreshed_article = editorial_repo.get_article(site.id, article.id)
                assert refreshed_article is not None
                assert refreshed_article.status == "approved"
                assert "Telegraph Insights" in refreshed_article.body_html

                # Future publication slot should stay deferred until its target_publish_at arrives
                assert pub_service.run_due_jobs(platform="telegraph") == []

                pub_job = db.scalar(
                    select(ArticlePublicationJob).where(
                        ArticlePublicationJob.article_id == article.id,
                        ArticlePublicationJob.profile_id == created_profile.id,
                    )
                )
                assert pub_job is not None
                assert pub_job.status == "queued"

                past_due = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=1)
                pub_job.available_at = past_due
                if topic.reservation_id is not None:
                    reservation = db.get(MediumReservation, topic.reservation_id)
                    if reservation is not None:
                        reservation.scheduled_at = past_due
                db.commit()

                pub_results = pub_service.run_due_jobs(platform="telegraph")
                assert len(pub_results) == 1
                assert pub_results[0].status == "completed"
                assert "/createPage" in telegraph_calls

                final_article = editorial_repo.get_article(site.id, article.id)
                final_topic = editorial_repo.get_topic(site.id, topic.id)
                records = editorial_repo.list_publication_records(article.id)
                assert final_article is not None and final_article.status == "published"
                assert final_topic is not None and final_topic.status == "published"
                assert records and records[0].published_url == f"https://telegra.ph/Auto-Telegraph-{suffix}"

                reg = HandlerRegistry(settings, db)
                assert reg.readiness("article_generate", site.id)["ready"] is True
                assert reg.readiness("article_publish", site.id)["ready"] is True
            finally:
                fetcher.close()
    finally:
        with sessions() as db:
            if website_id is not None:
                art_ids = list(
                    db.scalars(
                        select(EditorialArticle.id).where(EditorialArticle.website_id == website_id)
                    )
                )
                if art_ids:
                    db.execute(
                        delete(ArticlePublicationRecord).where(
                            ArticlePublicationRecord.article_id.in_(art_ids)
                        )
                    )
                    db.execute(
                        delete(ArticlePublicationJob).where(
                            ArticlePublicationJob.article_id.in_(art_ids)
                        )
                    )
                for model in (EditorialArticle, EditorialTopic, EditorialPlan):
                    db.execute(delete(model).where(model.website_id == website_id))
                db.execute(
                    delete(AiGenerationLog).where(AiGenerationLog.website_id == website_id)
                )
                db.execute(
                    delete(AiGenerationJob).where(AiGenerationJob.website_id == website_id)
                )
            if profile_id is not None:
                db.execute(
                    delete(ArticlePublishingProfile).where(
                        ArticlePublishingProfile.id == profile_id
                    )
                )
            if medium_id is not None:
                db.execute(
                    delete(MediumReservation).where(MediumReservation.medium_id == medium_id)
                )
                db.execute(delete(Medium).where(Medium.id == medium_id))
            if ai_provider_id is not None:
                db.execute(delete(AiProvider).where(AiProvider.id == ai_provider_id))
            if source_id is not None:
                db.execute(
                    delete(ContentSourceItem).where(ContentSourceItem.source_id == source_id)
                )
                db.execute(delete(ContentSource).where(ContentSource.id == source_id))
            if website_id is not None:
                db.execute(delete(Website).where(Website.id == website_id))
            db.commit()
    engine.dispose()
