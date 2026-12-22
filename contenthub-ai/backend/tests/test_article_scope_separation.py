from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Session

from app.core.dependencies import (
    get_article_publishing_service,
    get_editorial_service,
    require_admin,
)
from app.core.exceptions import ConflictError
from app.repositories.editorial_repo import SQLAlchemyEditorialRepository
from app.routers import editorial as editorial_router
from app.services.editorial.article_publishing_service import ArticlePublishingService
from app.services.editorial.editorial_service import EditorialService


def _now() -> datetime:
    return datetime(2026, 12, 15, 10, 0, tzinfo=UTC)


def _topic(
    topic_id: int,
    *,
    website_id: int = 1,
    title: str,
    focus_keyphrase: str,
    medium_id: int | None = None,
    status: str = "approved",
    reservation_id: int | None = None,
    website_blog: bool = False,
) -> SimpleNamespace:
    ts = _now()
    return SimpleNamespace(
        id=topic_id,
        website_id=website_id,
        plan_id=None,
        opportunity_id=None,
        medium_id=medium_id,
        post_type="backlink_post" if medium_id else None,
        content_source_id=None,
        source_item_id=None,
        target_content_id=None,
        reservation_id=reservation_id,
        title=title,
        focus_keyphrase=focus_keyphrase,
        secondary_keywords_json=[],
        search_intent="informational",
        content_category=None,
        article_type="article",
        brief_json={"website_blog": True} if website_blog else None,
        target_publish_at=None,
        priority="normal",
        target_platform="wordpress_com" if medium_id else "wordpress",
        target_url=None,
        estimated_word_count=1200,
        author_name=None,
        status=status,
        created_at=ts,
        updated_at=ts,
    )


def _article(
    article_id: int,
    topic: SimpleNamespace,
    *,
    title: str | None = None,
    status: str = "approved",
) -> SimpleNamespace:
    ts = _now()
    return SimpleNamespace(
        id=article_id,
        website_id=topic.website_id,
        topic_id=topic.id,
        topic=topic,
        medium_id=topic.medium_id,
        article_scope="medium" if topic.medium_id is not None else "website",
        featured_media_id=None,
        title=title or topic.title,
        slug=f"article-{article_id}",
        focus_keyphrase=topic.focus_keyphrase,
        secondary_keywords_json=[],
        seo_title=title or topic.title,
        meta_description="Meta description",
        body_html="<p>Article body content.</p>",
        body_markdown="Article body content.",
        status=status,
        created_at=ts,
        updated_at=ts,
        blog_planner=topic.medium_id is None,
        website_blog=None,
        generation_issues=[],
        generation_missing_information=[],
        generation_ending_section="conclusion",
        banned_word_violations=[],
    )


def _profile(
    profile_id: int,
    *,
    website_id: int = 1,
    medium_id: int | None = None,
    platform: str = "wordpress",
    name: str,
) -> SimpleNamespace:
    ts = _now()
    return SimpleNamespace(
        id=profile_id,
        website_id=website_id,
        medium_id=medium_id,
        platform=platform,
        name=name,
        destination_url="https://example.com",
        api_url=None,
        account_id="12345" if platform == "wordpress_com" else None,
        encrypted_credentials="enc",
        settings_json={},
        enabled=True,
        auto_publish_enabled=False,
        connection_status="connected",
        last_verified_at=ts,
        created_at=ts,
        updated_at=ts,
    )


class _FakeWebsiteRepo:
    def __init__(self) -> None:
        self.site = SimpleNamespace(
            id=1,
            name="Jade SportsBet PH",
            keyword_bank=[],
            planned_keyword_bank=[],
            primary_language="en",
            target_country="PH",
            target_audience="Readers",
            tone="Friendly",
            writing_guidelines="",
            restricted_keywords=[],
        )

    def get_by_id(self, website_id: int) -> Any:
        return self.site if website_id == self.site.id else None


class _FakeEditorialRepo:
    def __init__(
        self,
        topics: list[SimpleNamespace],
        articles: list[SimpleNamespace],
        profiles: list[SimpleNamespace],
    ) -> None:
        self.topics = topics
        self.articles = articles
        self.profiles = profiles

    def list_topics(self, website_id: int, **kwargs: Any) -> list[SimpleNamespace]:
        status = kwargs.get("status")
        rows = [t for t in self.topics if t.website_id == website_id]
        if status:
            rows = [t for t in rows if t.status == status]
        return rows

    def get_topic(self, website_id: int, topic_id: int, **_kwargs: Any) -> SimpleNamespace | None:
        return next(
            (t for t in self.topics if t.website_id == website_id and t.id == topic_id), None
        )

    def list_articles(self, website_id: int, **_kwargs: Any) -> list[SimpleNamespace]:
        return [a for a in self.articles if a.website_id == website_id]

    def get_article(
        self, website_id: int, article_id: int, **_kwargs: Any
    ) -> SimpleNamespace | None:
        return next(
            (a for a in self.articles if a.website_id == website_id and a.id == article_id), None
        )

    def list_profiles(self, website_id: int) -> list[SimpleNamespace]:
        return [
            p for p in self.profiles if p.website_id == website_id or p.medium_id is not None
        ]

    def get_profile(self, website_id: int, profile_id: int) -> SimpleNamespace | None:
        return next((p for p in self.list_profiles(website_id) if p.id == profile_id), None)

    def topic_reference_is_current(self, _topic: Any) -> bool:
        return True

    def list_publication_records(self, _article_id: int) -> list[Any]:
        return []

    def has_active_publication_job(self, _article_id: int, _profile_id: int) -> bool:
        return False


class _FakeMediumService:
    def validate_assignment(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    def get_medium(self, medium_id: int) -> Any:
        return SimpleNamespace(id=medium_id, platform_key="wordpress_com", category="editorial")

    def validate_reservation_for_publication(self, *_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(id=1)


def _build_services() -> tuple[EditorialService, ArticlePublishingService]:
    website_topic = _topic(10, title="Website Betting Rules", focus_keyphrase="betting rules")
    medium_topic_a = _topic(
        20,
        title="Telegraph Guide to Sports Odds",
        focus_keyphrase="sports odds ph",
        medium_id=2,
        reservation_id=100,
    )
    medium_topic_b = _topic(
        21,
        title="WordPress.com Parlay Walkthrough",
        focus_keyphrase="parlay walkthrough",
        medium_id=3,
        reservation_id=101,
    )
    website_article = _article(100, website_topic)
    medium_article_a = _article(200, medium_topic_a)
    medium_article_b = _article(201, medium_topic_b)

    website_profile = _profile(1, medium_id=None, platform="wordpress", name="Main Website WP")
    medium_profile_a = _profile(2, medium_id=2, platform="telegraph", name="Raze Telegraph")
    medium_profile_b = _profile(3, medium_id=3, platform="wordpress_com", name="Curiouspad WP.com")

    website_repo = _FakeWebsiteRepo()
    editorial_repo = _FakeEditorialRepo(
        topics=[website_topic, medium_topic_a, medium_topic_b],
        articles=[website_article, medium_article_a, medium_article_b],
        profiles=[website_profile, medium_profile_a, medium_profile_b],
    )
    settings = SimpleNamespace(app_encryption_key="test-key")
    editorial_service = EditorialService(
        settings=settings,  # type: ignore[arg-type]
        website_repo=website_repo,  # type: ignore[arg-type]
        content_repo=SimpleNamespace(),  # type: ignore[arg-type]
        keyword_repo=SimpleNamespace(),  # type: ignore[arg-type]
        editorial_repo=editorial_repo,  # type: ignore[arg-type]
        fetcher=SimpleNamespace(),  # type: ignore[arg-type]
    )
    publishing_service = ArticlePublishingService(
        settings=settings,  # type: ignore[arg-type]
        website_repo=website_repo,  # type: ignore[arg-type]
        editorial_repo=editorial_repo,  # type: ignore[arg-type]
        medium_service=_FakeMediumService(),  # type: ignore[arg-type]
    )
    return editorial_service, publishing_service


def test_endpoints_separate_website_blogs_from_medium_blogs() -> None:
    editorial_service, publishing_service = _build_services()

    app = FastAPI()
    app.include_router(editorial_router.router, prefix="/api/v1")
    app.dependency_overrides[require_admin] = lambda: SimpleNamespace(
        user=SimpleNamespace(id=1, role="admin")
    )
    app.dependency_overrides[get_editorial_service] = lambda: editorial_service
    app.dependency_overrides[get_article_publishing_service] = lambda: publishing_service
    client = TestClient(app)

    # Website blogs scope only returns website-owned articles/topics/profiles
    site_articles = client.get("/api/v1/editorial/websites/1/articles?scope=website").json()
    assert [item["id"] for item in site_articles["items"]] == [100]
    assert site_articles["items"][0]["article_scope"] == "website"
    assert site_articles["items"][0]["medium_id"] is None

    site_topics = client.get("/api/v1/editorial/websites/1/topics?scope=website").json()
    assert [item["id"] for item in site_topics["items"]] == [10]
    assert site_topics["items"][0]["article_scope"] == "website"

    site_profiles = client.get(
        "/api/v1/editorial/websites/1/publishing-profiles?scope=website"
    ).json()
    assert [p["id"] for p in site_profiles] == [1]

    # Medium blogs scope only returns external medium articles/topics/profiles
    med_articles = client.get("/api/v1/editorial/websites/1/articles?scope=medium").json()
    assert [item["id"] for item in med_articles["items"]] == [200, 201]
    assert all(item["article_scope"] == "medium" for item in med_articles["items"])

    # Medium filter narrows to a single editorial medium
    filtered = client.get(
        "/api/v1/editorial/websites/1/articles?scope=medium&medium_id=3"
    ).json()
    assert [item["id"] for item in filtered["items"]] == [201]
    assert filtered["items"][0]["medium_id"] == 3

    med_topics = client.get("/api/v1/editorial/websites/1/topics?scope=medium").json()
    assert [item["id"] for item in med_topics["items"]] == [20, 21]
    assert all(item["article_scope"] == "medium" for item in med_topics["items"])

    # Opening an article by URL must work even if the topic is on another page.
    editorial_service.get_article(1, 200).topic.target_publish_at = _now().replace(tzinfo=None)
    article = client.get("/api/v1/editorial/websites/1/articles/200").json()
    assert article["topic_target_publish_at"] == "2026-12-15T10:00:00Z"

    med_profiles = client.get(
        "/api/v1/editorial/websites/1/publishing-profiles?scope=medium"
    ).json()
    assert [p["id"] for p in med_profiles] == [2, 3]


def test_blog_topic_queue_is_admin_only_and_uses_scoped_summary_queries(
    app: FastAPI, auth_client: tuple[TestClient, str],
) -> None:
    service, _ = _build_services()
    db = Mock(spec=Session)
    service.editorial_repo = SQLAlchemyEditorialRepository(db)
    app.dependency_overrides[get_editorial_service] = lambda: service
    path = "/api/v1/editorial/blog-topics"
    assert TestClient(app).get(path, params={"scope": "website"}).status_code == 401
    client, _ = auth_client
    assert client.get(path, params={"scope": "other"}).status_code == 422

    db.scalar.return_value = 102
    db.execute.return_value.mappings.return_value = [
        {
            "id": site_id, "website_id": site_id, "website_name": f"Site {site_id}",
            "medium_id": None, "title": "Example", "status": status,
            "target_publish_at": datetime(2026, 12, 24, 10),
            "article_id": article_id, "article_title": None,
            "article_status": "needs_review" if article_id else None,
            "focus_keyphrase": "Example", "weekly_blog": False,
        }
        for site_id, status, article_id in [(1, "planned", None), (2, "approved", 12)]
    ]
    response = client.get(path, params={"scope": "website", "page": 2, "page_size": 100})
    assert response.status_code == 200, response.text
    data = response.json()
    assert [row["website_id"] for row in data["items"]] == [1, 2]
    assert data["items"][0]["target_publish_at"].endswith("Z")
    assert data["meta"] == {"page": 2, "page_size": 100, "total_pages": 2, "total_items": 102}

    def last_query() -> str:
        return str(db.execute.call_args.args[0].compile(
            dialect=mysql.dialect(), compile_kwargs={"literal_binds": True},
        ))

    sql = last_query()
    assert "editorial_topics.medium_id IS NULL" in sql
    assert "LEFT OUTER JOIN editorial_articles" in sql
    assert "editorial_topics.status = 'approved'" in sql
    assert "editorial_articles.id IS NULL OR editorial_articles.status IN" in sql
    assert "'planned'" in sql and "'pending_review'" in sql and "'needs_review'" in sql
    assert "'published'" not in sql and "'archived'" not in sql
    assert "body_html" not in sql and "body_markdown" not in sql
    assert "LIMIT 100, 100" in sql

    db.execute.return_value.mappings.return_value = []
    db.scalar.return_value = 0
    assert client.get(path, params={"scope": "medium", "medium_id": 8}).status_code == 200
    assert "editorial_topics.medium_id IS NOT NULL" in last_query()
    assert "editorial_topics.medium_id = 8" in last_query()
    assert client.get(path, params={"scope": "medium", "view": "articles"}).status_code == 200
    assert "editorial_articles.id IS NOT NULL" in last_query()
    assert "editorial_articles.status IN" not in last_query()


def test_keyword_usage_respects_website_vs_medium_scope() -> None:
    editorial_service, _ = _build_services()

    # Medium keyword does not collide in website blog scope
    web_check = editorial_service.check_keyword_usage(1, "sports odds ph", scope="website")
    assert web_check["already_used"] is False

    # Medium keyword IS detected in medium blog scope with clear labels
    med_check = editorial_service.check_keyword_usage(1, "sports odds ph", scope="medium")
    assert med_check["already_used"] is True
    assert {m["label"] for m in med_check["matches"]} == {"Medium Blog", "Medium Topic"}

    # Website keyword does not collide in medium blog scope, but DOES in website scope
    med_check_web_kw = editorial_service.check_keyword_usage(1, "betting rules", scope="medium")
    assert med_check_web_kw["already_used"] is False

    web_check_web_kw = editorial_service.check_keyword_usage(1, "betting rules", scope="website")
    assert web_check_web_kw["already_used"] is True
    assert {m["label"] for m in web_check_web_kw["matches"]} == {
        "Website Blog",
        "Website Topic",
    }


def test_publishing_service_blocks_cross_scope_publication() -> None:
    _, publishing_service = _build_services()

    # Website blog article (#100) cannot be published to a Medium profile (#2 Telegraph / #3 WP.com)
    with pytest.raises(ConflictError, match="Website blog articles cannot be published"):
        publishing_service.enqueue_publication(
            1, 100, 2, requested_status="publish", dispatch=False
        )

    # Medium blog article (#200, medium_id=2) cannot be published to a Website CMS profile (#1)
    with pytest.raises(ConflictError, match="Medium blog articles cannot be published"):
        publishing_service.enqueue_publication(
            1, 200, 1, requested_status="publish", dispatch=False
        )

    # Medium blog article (#200, medium_id=2) cannot be published to a different medium (#3)
    with pytest.raises(ConflictError, match="assigned editorial medium"):
        publishing_service.enqueue_publication(
            1, 200, 3, requested_status="publish", dispatch=False
        )
