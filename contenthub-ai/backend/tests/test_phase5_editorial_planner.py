from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from app.core.dependencies import get_editorial_service
from app.services.editorial.editorial_service import EditorialService


class PlannerRepository:
    def __init__(self) -> None:
        self.settings: dict[int, SimpleNamespace] = {}
        self.topics: list[SimpleNamespace] = []
        self.plans: list[SimpleNamespace] = []

    def get_settings(self, website_id: int) -> SimpleNamespace | None:
        return self.settings.get(website_id)

    def save_settings(
        self, website_id: int, settings: dict[str, Any], updated_by: int | None
    ) -> SimpleNamespace:
        saved = SimpleNamespace(
            settings_json=settings, updated_at=datetime.now(UTC), updated_by=updated_by
        )
        self.settings[website_id] = saved
        return saved

    def list_opportunities(self, _website_id: int, *, limit: int) -> list:
        return []

    def list_articles(self, _website_id: int, *, limit: int) -> list:
        return []

    def list_topics(self, website_id: int, **_kwargs: Any) -> list[SimpleNamespace]:
        return [topic for topic in self.topics if topic.website_id == website_id]

    def get_topic(
        self, website_id: int, topic_id: int, *, for_update: bool = False
    ) -> SimpleNamespace | None:
        return next((item for item in self.list_topics(website_id) if item.id == topic_id), None)

    def get_topic_by_hash(self, website_id: int, topic_hash: str) -> SimpleNamespace | None:
        return next(
            (item for item in self.list_topics(website_id) if item.topic_hash == topic_hash),
            None,
        )

    def create_topic(self, data: dict[str, Any]) -> SimpleNamespace:
        record = SimpleNamespace(
            **{"plan_id": None, "opportunity_id": None, **data},
            id=len(self.topics) + 1,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )
        self.topics.append(record)
        return record

    def update_topic(self, topic: SimpleNamespace, data: dict[str, Any]) -> SimpleNamespace:
        for key, value in data.items():
            setattr(topic, key, value)
        return topic

    def delete_topic(
        self, topic: SimpleNamespace, *, article: SimpleNamespace | None = None
    ) -> None:
        self.topics = [item for item in self.topics if item.id != topic.id]

    def create_plan_with_topics(
        self, data: dict[str, Any], topics: list[dict[str, Any]]
    ) -> tuple[SimpleNamespace, list[SimpleNamespace]]:
        plan = SimpleNamespace(
            **data,
            id=len(self.plans) + 1,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )
        self.plans.append(plan)
        return plan, [self.create_topic({**topic, "plan_id": plan.id}) for topic in topics]


def _fixture(app: Any) -> PlannerRepository:
    websites = {
        site_id: SimpleNamespace(
            primary_language="en",
            target_country="Philippines",
            target_audience=None,
            tone=None,
            writing_guidelines=None,
            restricted_keywords=[],
            keyword_bank=[],
        )
        for site_id in (7, 8)
    }
    page = SimpleNamespace(
        id=2,
        url="https://example.test/start",
        title="Hiking basics",
        is_excluded=False,
        status="optimized",
    )
    approved = SimpleNamespace(focus_keyphrase="Hiking basics")
    repo = PlannerRepository()
    service = EditorialService(
        settings=SimpleNamespace(app_timezone="Asia/Manila"),
        website_repo=SimpleNamespace(get_by_id=websites.get),
        content_repo=SimpleNamespace(
            list_active_titles_and_urls=lambda site: [(page.title, page.url)] if site == 7 else []
        ),
        keyword_repo=SimpleNamespace(
            list_approved_keyword_entries=lambda website_id, **_kw: (
                ([(page, approved, None)], 1) if website_id == 7 else ([], 0)
            )
        ),
        editorial_repo=repo,
        fetcher=SimpleNamespace(),
    )
    app.dependency_overrides[get_editorial_service] = lambda: service
    return repo


def test_approved_blog_generation_creates_workspace_and_queues_article() -> None:
    generation = SimpleNamespace(
        _article_has_body=lambda _article: False,
        enqueue_article_generation=Mock(),
    )
    service = EditorialService.__new__(EditorialService)
    service.ai_generation_service = generation
    article = SimpleNamespace(id=42)
    service.create_article = Mock(return_value=article)
    topic = SimpleNamespace(id=11, website_id=7)

    service._trigger_approved_blog_generation(topic, user_id=3)

    service.create_article.assert_called_once_with(7, 11, user_id=3)
    generation.enqueue_article_generation.assert_called_once_with(
        7,
        42,
        provider_id=None,
        user_id=3,
        ip_address=None,
        dispatch=True,
        trigger_type="editorial_approval",
        allow_localai_fallback=True,
    )


def test_manual_topic_persists_details_and_has_direct_approval_with_csrf(
    app: Any, auth_client: tuple[Any, str]
) -> None:
    _fixture(app)
    client, csrf = auth_client
    headers = {"X-CSRF-Token": csrf}
    url = "/api/v1/editorial/websites/7/topics"
    created = client.post(
        url,
        headers=headers,
        json={
            "title": "Hiking basics",
            "focus_keyphrase": "Hiking basics",
            "secondary_keywords": ["walking poles", "trail map"],
            "target_publish_at": "2026-12-14T09:00:00+08:00",
        },
    )
    assert created.status_code == 200, created.text
    topic = created.json()
    assert topic["status"] == "idea"
    assert topic["secondary_keywords_json"] == ["walking poles", "trail map"]
    assert topic["target_publish_at"] == "2026-12-14T01:00:00Z"

    approval_route = f"{url}/{topic['id']}"
    brief_route = f"{approval_route}/brief"
    assert client.post(brief_route, headers=headers).status_code == 409
    assert client.patch(approval_route, json={"status": "approved"}).status_code == 403
    assert (
        client.patch(
            approval_route.replace("/7/", "/8/"), headers=headers, json={"status": "approved"}
        ).status_code
        == 404
    )
    approved = client.patch(approval_route, headers=headers, json={"status": "approved"})
    assert approved.status_code == 200, approved.text
    assert client.get(url).json()["items"][0]["status"] == "approved"
    assert client.post(brief_route).status_code == 403
    brief = client.post(brief_route, headers=headers)
    assert brief.status_code == 200, brief.text
    saved_brief = brief.json()["brief_json"]
    assert saved_brief["focus_keyphrase"] == "Hiking basics"
    assert saved_brief["secondary_keywords"] == ["walking poles", "trail map"]
    assert saved_brief["target_country"] == "Philippines"
    assert len(saved_brief["outline"]) == 4
    assert client.get(url).json()["items"][0]["brief_json"] == saved_brief

    # An expanded angle should not be rejected solely because all the earlier words reappear.
    expanded = client.post(
        url,
        headers=headers,
        json={
            "title": "Hiking basics for older adults",
            "focus_keyphrase": "Hiking basics for older adults",
        },
    )
    assert expanded.status_code == 200, expanded.text
    updated = client.patch(
        f"{url}/{expanded.json()['id']}",
        headers=headers,
        json={"secondary_keywords": ["adaptive trails"], "target_publish_at": None},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["secondary_keywords_json"] == ["adaptive trails"]
    duplicate = client.post(
        url, headers=headers, json={"title": "HIKING BASICS!", "focus_keyphrase": "hiking basics"}
    )
    assert duplicate.status_code == 409


def test_editorial_preferences_saved_per_site_with_actionable_time_validation(
    app: Any, auth_client: tuple[Any, str]
) -> None:
    _fixture(app)
    client, csrf = auth_client
    headers = {"X-CSRF-Token": csrf}
    url = "/api/v1/editorial/websites/7/settings"
    update = {
        "primary_language": "es",
        "writing_tone": "Clear",
        "target_audience": "Beginners",
        "target_country": "Spain",
        "default_article_length": 1600,
        "articles_per_week": 3,
        "articles_per_month": 12,
        "editorial_guidelines": "Check all facts.",
        "internal_linking_requirements": "Use natural anchors.",
        "seo_preferences": {"title_min": 45, "title_max": 65},
        "publication_days": [1, 4],
        "publication_times": ["09:30"],
        "default_author": "Editorial team",
    }
    saved = client.put(url, headers=headers, json=update)
    assert saved.status_code == 200, saved.text
    fetched = client.get(url).json()
    assert all(fetched[name] == value for name, value in update.items())
    separate = client.get(url.replace("/7/", "/8/")).json()
    assert separate["primary_language"] == "en"
    assert separate["target_country"] == "Philippines"
    assert separate["seo_preferences"] == {}
    invalid = client.put(url, headers=headers, json={**update, "publication_times": ["25:30"]})
    assert invalid.status_code == 422
    assert "HH:MM" in invalid.json()["detail"]
    invalid_seo = client.put(
        url, headers=headers, json={**update, "seo_preferences": {"title_max": "bad"}}
    )
    assert invalid_seo.status_code == 422
    assert "whole numbers" in invalid_seo.json()["detail"]
    assert client.get(url).json()["publication_times"] == ["09:30"]


@pytest.mark.parametrize(
    ("period", "ends_at"),
    [
        ("weekly", "2026-12-13T18:00:00+08:00"),
        ("monthly", "2026-12-31T18:00:00+08:00"),
        ("custom", "2026-12-07T18:00:00+08:00"),
    ],
)
def test_plan_works_offline_and_avoids_duplicate_existing_content(
    app: Any, auth_client: tuple[Any, str], period: str, ends_at: str
) -> None:
    repo = _fixture(app)
    client, csrf = auth_client
    headers = {"X-CSRF-Token": csrf}
    url = "/api/v1/editorial/websites/7/plans"
    settings = client.put(
        url.replace("plans", "settings"),
        headers=headers,
        json={
            "default_article_length": 1400,
            "publication_days": [6],
            "publication_times": ["09:00"],
        },
    )
    assert settings.status_code == 200, settings.text
    window = {
        "plan_type": period,
        "starts_at": "2026-12-07T08:00:00+08:00",
        "ends_at": ends_at,
    }
    invalid = client.post(url, headers=headers, json={**window, "ends_at": "2026-12-07T18:00:00"})
    assert invalid.status_code == 422

    created = client.post(url, headers=headers, json=window)
    assert created.status_code == 200, created.text
    assert created.json()["plan_type"] == period
    [topic] = repo.topics
    assert topic.plan_id == created.json()["id"]
    assert topic.status == "idea"
    assert topic.article_type == "content_update"
    assert topic.target_url == "https://example.test/start"
    assert topic.title == "Update Hiking basics"
    assert topic.brief_json["evidence"]["source"] == "approved_keyword_mapping"
    assert topic.estimated_word_count == 1400
    assert repo.plans[0].starts_at <= topic.target_publish_at <= repo.plans[0].ends_at

    duplicate_plan = client.post(url, headers=headers, json=window)
    assert duplicate_plan.status_code == 422
    assert len(repo.plans) == len(repo.topics) == 1


def test_random_candidates_require_content_sources_and_ignore_website_context() -> None:
    empty_repo = SimpleNamespace(
        medium_sources=lambda _site_id, _medium_id: [],
        available_source_items=lambda _source_ids, _medium_id, _cutoff: [],
        list_banned_words=lambda enabled_only=True: [],
    )
    site = SimpleNamespace(
        id=1,
        name="SecretCasinoBrand",
        brand_name="SecretCasinoBrand",
        domain="secret-brand.example.test",
        target_keywords=["slots bonus", "sportsbook odds"],
    )
    medium = SimpleNamespace(
        id=10,
        account_name="Curious Pad",
        platform_name="Curious Pad",
        category="editorial",
        ai_instructions="Write neutral analytical essays.",
    )
    no_source_service = EditorialService(
        settings=SimpleNamespace(app_timezone="Asia/Manila"),
        website_repo=SimpleNamespace(),
        content_repo=SimpleNamespace(),
        keyword_repo=SimpleNamespace(),
        editorial_repo=empty_repo,
        fetcher=SimpleNamespace(),
    )
    assert (
        no_source_service._gather_random_candidates(
            site.id, site, medium, 3, {}, week_tag="2026-W50"
        )
        == []
    )

    source = SimpleNamespace(
        id=44,
        name="Tech Systems Journal",
        source_type="rss_feed",
        source_url="https://journal.example.org/feed.xml",
        instructions="Discuss distributed database patterns and incident postmortems.",
        usage_modes=["use_reference"],
        is_active=True,
        archived_at=None,
    )
    metadata_only_repo = SimpleNamespace(
        medium_sources=lambda _site_id, _medium_id: [source],
        available_source_items=lambda _source_ids, _medium_id, _cutoff: [],
        list_banned_words=lambda enabled_only=True: [],
    )
    source_service = EditorialService(
        settings=SimpleNamespace(app_timezone="Asia/Manila"),
        website_repo=SimpleNamespace(),
        content_repo=SimpleNamespace(),
        keyword_repo=SimpleNamespace(),
        editorial_repo=metadata_only_repo,
        fetcher=SimpleNamespace(),
    )
    candidates = source_service._gather_random_candidates(
        site.id, site, medium, 2, {}, week_tag="2026-W50"
    )
    assert len(candidates) == 2
    for cand in candidates:
        assert cand["content_source_id"] == 44
        assert cand["source_item_id"] is None
        assert source.name in cand["title"] or source.name in cand["caption"]
        combined = f"{cand['title']} {cand['caption']}".lower()
        assert "secretcasinobrand" not in combined
        assert "secret-brand.example.test" not in combined
        assert "slots bonus" not in combined
