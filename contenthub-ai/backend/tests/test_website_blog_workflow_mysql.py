import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from app.cli import _build_ai_generation_service
from app.core.exceptions import ConflictError
from app.core.security import encrypt_secret
from app.models.base import utc_now_naive
from app.models.blog_generation import WebsiteBlogCategory
from app.models.editorial import ArticlePublishingProfile
from app.models.website import Website
from app.models.website_content import WebsiteContent
from app.repositories.blog_generation_repo import SQLAlchemyBlogGenerationRepository
from app.repositories.content_repo import SQLAlchemyContentRepository
from app.repositories.editorial_repo import SQLAlchemyEditorialRepository
from app.repositories.keyword_approval_repo import SQLAlchemyKeywordApprovalRepository
from app.repositories.website_repo import SQLAlchemyWebsiteRepository
from app.schemas.blog_generation import BlogGenerationSettings
from app.services.editorial.article_publishing_service import (
    ArticlePublisherHttpClient,
    ArticlePublishingService,
)
from app.services.editorial.blog_article import render_blog_body
from app.services.editorial.blog_keyword_research import LocalAiKeywordCandidate
from app.services.editorial.editorial_service import EditorialService
from app.services.editorial.website_blog_publication import WebsiteBlogPublication
from app.services.editorial.weekly_blog_service import MANILA, WeeklyBlogService, monday_for
from app.services.scanner.security import SafeHttpFetcher
from app.services.scanner.url_normalizer import hash_url, normalize_url
from tests.test_blog_generation_workflow import LINKS, MARKDOWN
from tests.test_phase6_mysql import phase6_mysql  # noqa: F401


@pytest.mark.mysql
def test_website_blog_reservation_approval_and_scheduled_publication(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch,
) -> None:
    config, sessions = request.getfixturevalue("phase6_mysql")
    config = config.model_copy(update={"app_encryption_key": Fernet.generate_key().decode()})
    domain = f"blog-{uuid4().hex[:8]}.example.test"
    published_url = f"https://{domain}/blog/test-topic"
    requests: list[httpx.Request] = []
    indexing: list[tuple[int, int]] = []

    def inspect_published(website_id: int, content_id: int) -> None:
        indexing.append((website_id, content_id))

    def mock_cms(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url.path.endswith("/wp-json/wp/v2/posts")
        data = json.loads(request.content)
        assert data["status"] == "publish"
        assert "<h1" not in data["content"]
        return httpx.Response(
            201, json={
                "id": 146, "status": "publish", "link": published_url,
            },
        )

    with sessions() as db:
        site = Website(
            name="Scheduled blogs", brand_name="Scheduled blogs", domain=domain,
            target_keywords=["Already Used Target"],
        )
        other = Website(
            name="Other scheduled blogs", brand_name="Other scheduled blogs",
            domain=f"other-{domain}", planned_keyword_bank=["Test topic"],
        )
        db.add_all((site, other))
        db.flush()
        site_cat = WebsiteBlogCategory(
            website_id=site.id, name="Game Guides", normalized_name="game guides",
            source="manual", approval_status="approved", is_enabled=True,
        )
        other_cat = WebsiteBlogCategory(
            website_id=other.id, name="Game Guides", normalized_name="game guides",
            source="manual", approval_status="approved", is_enabled=True,
        )
        db.add_all((site_cat, other_cat))
        db.flush()
        profile = ArticlePublishingProfile(
            website_id=site.id, name="Own website", platform="wordpress",
            destination_url=f"https://{domain}", enabled=True, connection_status="connected",
            last_verified_at=utc_now_naive(),
            encrypted_credentials=encrypt_secret(
                json.dumps({"username": "test", "application_password": "test"}),
                config.app_encryption_key,
            ),
        )
        db.add(profile)
        db.commit()

        repo = SQLAlchemyBlogGenerationRepository(db)
        website_repo = SQLAlchemyWebsiteRepository(db)
        editorial_repo = SQLAlchemyEditorialRepository(db)
        ai = _build_ai_generation_service(db, config)
        publishing = ArticlePublishingService(
            settings=config, website_repo=website_repo, editorial_repo=editorial_repo,
            http_client=ArticlePublisherHttpClient(
                settings=config, transport=httpx.MockTransport(mock_cms),
                resolver=lambda *_args: ["93.184.216.34"],
            ),
            website_blog_ai=lambda: ai,
            inspect_published_blog=inspect_published,
        )
        editorial = EditorialService(
            settings=config, website_repo=website_repo,
            keyword_repo=SQLAlchemyKeywordApprovalRepository(db),
            editorial_repo=editorial_repo, content_repo=SQLAlchemyContentRepository(db),
            fetcher=SafeHttpFetcher(settings=config), ai_generation_service=ai,
            article_publishing_service=publishing,
        )
        service = WeeklyBlogService(repo, editorial)
        service.save_settings(site.id, BlogGenerationSettings(publishing_profile_id=profile.id))
        db.commit()
        monday = monday_for(datetime.now(MANILA).date()) + timedelta(days=7)
        # Keep the integration test fully local with mocked LocalAI keyword research.
        monkeypatch.setattr(
            service,
            "_research_category_candidates",
            lambda **kwargs: (
                [
                    LocalAiKeywordCandidate(
                        category_id=kwargs["category"].id,
                        primary_keyword="Test topic",
                        supporting_keywords=["worked example"],
                        topic="Practice notes for test topic",
                        search_intent="informational",
                        seo_title="Test topic",
                        blog_title="Test topic",
                        relevance_reason="Fresh informational topic in Game Guides",
                    )
                ],
                None,
            ),
        )

        week = service.generate_week(site.id, monday)
        assert week.planned_article_count == 1
        assert week.articles[0].category_name == "Game Guides"
        assert service.generate_week(site.id, monday).articles[0].id == week.articles[0].id
        other_row = service.generate_week(other.id, monday).articles[0]
        assert other_row.primary_keyword == "Test topic"
        assert other.planned_keyword_bank == []
        assert week.articles[0].keyword_status == "reserved"
        article_id = week.articles[0].article_id
        assert article_id is not None

        managed = WebsiteBlogPublication(editorial)
        assert other_row.article_id is not None
        managed.cancel(other.id, other_row.article_id, user_id=None, reject=True)
        assert repo.article(other_row.article_id) is None
        assert other.planned_keyword_bank == ["Test topic"]
        with monkeypatch.context() as semantic_review:
            semantic_review.setattr(
                service, "_research_category_candidates", lambda **_kwargs: ([], None)
            )
            semantic_review.setattr(
                service, "_prepare_planned_candidates", lambda **_kwargs: []
            )
            shortage = service.generate_week(other.id, monday)
            assert shortage.planned_article_count == 0
            assert shortage.shortage_count == 1
        rejected_slot = repo.slot_for_article(site.id, article_id)
        assert rejected_slot is not None
        rejected_topic_id = rejected_slot.topic_id
        managed.cancel(site.id, article_id, user_id=None, reject=True)
        assert repo.article(article_id) is None
        assert repo.slot_for_article(site.id, article_id) is None
        assert repo.topic(rejected_topic_id) is None
        week = service.generate_week(site.id, monday)
        assert len(week.articles) == 1
        row = week.articles[0]
        assert row.article_id != article_id
        article = repo.article(row.article_id)
        assert article is not None
        eligible_links = []
        for link in LINKS:
            url = link.url.replace("example.test", domain)
            content = WebsiteContent(
                website_id=site.id, url=url, canonical_url=url,
                url_hash=hash_url(normalize_url(url)), title=link.title,
                content_type=link.content_type, content_hash=hash_url(link.url),
            )
            db.add(content)
            db.flush()
            eligible_links.append({**link.to_dict(), "url": url, "content_id": content.id})
        markdown = "# Test topic\n\n" + MARKDOWN.replace(
            "scenario catalog before",
            "[scenario catalog](https://example.test/games/scenarios) before",
        ).replace(
            "A test keyword appears in the worked example.",
            "A test keyword appears in the [worked example](https://example.test/blog/example).",
        )
        markdown = markdown.replace("example.test", domain)
        article.blog_generation_json = {
            "links": eligible_links,
            "ending_section": "conclusion", "references": [], "link_policy_version": 3,
        }
        article.body_markdown = markdown
        article.body_html = render_blog_body(markdown, website_blog=True)
        article.meta_description = "Examples and practice notes for the test topic."
        db.commit()

        article = managed.approve(site.id, article.id, user_id=None)
        assert article.status == "scheduled"
        slot = repo.slot_for_article(site.id, article.id)
        assert slot and slot.approved_revision_id
        first_job = repo.publication_job(slot.publication_job_id)
        assert first_job and first_job.available_at > utc_now_naive()
        assert publishing.run_due_website_blog_jobs(site.id) == []
        assert requests == []
        with pytest.raises(ConflictError, match="Automation Engine"):
            publishing.execute_job(first_job.id)

        article = editorial.save_article(site.id, article.id, {
            "title": article.title, "seo_title": article.seo_title,
            "meta_description": "An updated summary with practice notes for the test topic.",
            "slug": article.slug, "focus_keyphrase": article.focus_keyphrase,
            "body_html": article.body_html, "body_markdown": article.body_markdown,
        }, user_id=None)
        assert article.status == "draft"
        assert first_job.status == "cancelled"
        assert slot.approved_revision_id is None

        article = managed.approve(site.id, article.id, user_id=None)
        assert article.status == "scheduled"
        now = slot.scheduled_at + timedelta(minutes=1)
        assert now.tzinfo is None and now.replace(tzinfo=UTC) > datetime.now(UTC)
        monkeypatch.setattr(
            "app.services.editorial.article_publishing_service.utc_now_naive", lambda: now,
        )
        monkeypatch.setattr("app.repositories.editorial_repo.utc_now_naive", lambda: now)

        jobs = publishing.run_due_website_blog_jobs(site.id)
        assert [job.status for job in jobs] == ["completed"], [job.error_message for job in jobs]
        assert publishing.run_due_website_blog_jobs(site.id) == []
        assert len(requests) == 1
        assert article.status == "published"
        assert slot.reservation_status == "used"
        content = db.scalar(select(WebsiteContent).where(
            WebsiteContent.website_id == site.id,
            WebsiteContent.url == published_url,
        ))
        assert content and content.content_type == "blog_post"
        assert indexing == [(site.id, content.id)]
        assert repo.publication(article.id).api_verified
        verified_week = service.get_week(site.id, monday)
        assert verified_week.published_article_count == 1
        assert verified_week.articles[-1].google_index_status == "uninspected"
