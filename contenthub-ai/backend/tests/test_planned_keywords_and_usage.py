from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.dependencies import get_editorial_service, require_admin
from app.core.exceptions import ConflictError
from app.routers import editorial as editorial_router
from app.services.editorial.editorial_service import EditorialService
from app.services.website_service import WebsiteService


class _MemoryWebsiteRepo:
    def __init__(self, site: SimpleNamespace) -> None:
        self.site = site

    def get_by_id(self, website_id: int) -> SimpleNamespace | None:
        return self.site if website_id == self.site.id else None

    def update(self, website_id: int, updates: dict[str, Any]) -> SimpleNamespace | None:
        assert isinstance(website_id, int), "website_repo.update expects website_id: int"
        if website_id != self.site.id:
            return None
        for k, v in updates.items():
            setattr(self.site, k, v)
        return self.site


def _make_website_service(
    site: SimpleNamespace,
    *,
    content_keyword_sources: list[tuple[str | None, list[str] | None, list[str] | None]] = (),
) -> WebsiteService:
    return WebsiteService(
        settings=SimpleNamespace(trusted_internal_host_set=set()),  # type: ignore[arg-type]
        website_repo=_MemoryWebsiteRepo(site),  # type: ignore[arg-type]
        category_repo=SimpleNamespace(get_by_id=lambda _cid: None),  # type: ignore[arg-type]
        source_config_repo=SimpleNamespace(),  # type: ignore[arg-type]
        content_repo=SimpleNamespace(),  # type: ignore[arg-type]
        keyword_approval_repo=SimpleNamespace(
            list_content_keyword_sources=lambda _wid: list(content_keyword_sources)
        ),  # type: ignore[arg-type]
        media_repo=SimpleNamespace(),  # type: ignore[arg-type]
        activity_repo=SimpleNamespace(create=lambda **_kw: None),  # type: ignore[arg-type]
        fetcher=SimpleNamespace(resolver=None),  # type: ignore[arg-type]
    )


def test_planned_keywords_blocks_current_keyword_bank_duplicates_and_allows_add_remove() -> None:
    site = SimpleNamespace(
        id=1,
        name="Jade SportsBet PH",
        keyword_bank=["Live Sports Betting PH"],
        planned_keyword_bank=[],
    )
    service = _make_website_service(
        site,
        content_keyword_sources=[
            ("NBA Odds Philippines", ["Basketball Betting Guide"], ["pba odds today"]),
        ],
    )

    # All colliding with Current Keyword Bank (case & punctuation normalized) -> ConflictError
    with pytest.raises(ConflictError, match="already exists in the current Keyword Bank"):
        service.add_planned_keywords(
            1,
            ["live sports betting ph", "nba-odds-philippines"],
            user_id=1,
            ip_address="127.0.0.1",
        )
    assert site.planned_keyword_bank == []

    # Mixed batch: valid new ones are added while current-bank collisions are reported & skipped
    res = service.add_planned_keywords(
        1,
        ["UFC Betting Strategy PH", "PBA Odds Today", "Boxing Parlay Tips"],
        user_id=1,
        ip_address="127.0.0.1",
    )
    assert res.added == ["UFC Betting Strategy PH", "Boxing Parlay Tips"]
    assert res.existing_in_keyword_bank == ["PBA Odds Today"]
    assert res.already_planned == []
    assert res.planned_keywords == ["UFC Betting Strategy PH", "Boxing Parlay Tips"]

    # Re-adding an already planned keyword reports already_planned without duplicating
    dup_res = service.add_planned_keywords(
        1,
        ["ufc betting strategy ph"],
        user_id=1,
        ip_address="127.0.0.1",
    )
    assert dup_res.added == []
    assert dup_res.already_planned == ["ufc betting strategy ph"]
    assert len(site.planned_keyword_bank) == 2

    # Remove planned keyword
    after_remove = service.remove_planned_keyword(
        1, "ufc betting strategy ph", user_id=1, ip_address="127.0.0.1"
    )
    assert after_remove.planned_keywords == ["Boxing Parlay Tips"]


def test_editorial_generate_plan_prioritizes_and_consumes_planned_keywords() -> None:
    site = SimpleNamespace(
        id=7,
        name="Jade SportsBet PH",
        primary_language="en",
        target_country="Philippines",
        target_audience=None,
        tone=None,
        writing_guidelines=None,
        restricted_keywords=[],
        keyword_bank=["Fallback Bank Keyword"],
        planned_keyword_bank=[
            "Planned Keyword One",
            "Planned Keyword Two",
            "Planned Keyword Three",
        ],
    )
    created_topics: list[SimpleNamespace] = []

    class _Repo:
        def get_settings(self, _wid: int) -> None:
            return None

        def list_topics(self, _wid: int, **_kw: Any) -> list[Any]:
            return []

        def list_articles(self, _wid: int, **_kw: Any) -> list[Any]:
            return []

        def list_opportunities(self, _wid: int, **_kw: Any) -> list[Any]:
            return [
                SimpleNamespace(
                    id=10,
                    keyword="Opportunity Keyword",
                    score=90.0,
                    status="accepted",
                    target_url=None,
                    evidence_json={"source": "gsc"},
                )
            ]

        def create_plan_with_topics(
            self, plan_data: dict[str, Any], topics_data: list[dict[str, Any]]
        ) -> tuple[SimpleNamespace, list[SimpleNamespace]]:
            plan = SimpleNamespace(id=1, **plan_data)
            for idx, item in enumerate(topics_data, start=1):
                created_topics.append(SimpleNamespace(id=idx, **item))
            return plan, list(created_topics)

    service = EditorialService(
        settings=SimpleNamespace(app_timezone="Asia/Manila"),  # type: ignore[arg-type]
        website_repo=_MemoryWebsiteRepo(site),  # type: ignore[arg-type]
        content_repo=SimpleNamespace(list_active_titles_and_urls=lambda _wid: []),  # type: ignore[arg-type]
        keyword_repo=SimpleNamespace(
            list_approved_keyword_entries=lambda **_kw: ([], 0)
        ),  # type: ignore[arg-type]
        editorial_repo=_Repo(),  # type: ignore[arg-type]
        fetcher=SimpleNamespace(),  # type: ignore[arg-type]
    )

    now = datetime.now(UTC)
    service.generate_plan(
        7,
        plan_type="weekly",
        starts_at=now,
        ends_at=now + timedelta(days=7),
        article_count=2,
        user_id=1,
    )

    # First 2 topics came strictly from planned_keyword_bank, NOT opportunities or keyword_bank
    assert [t.focus_keyphrase for t in created_topics] == [
        "Planned Keyword One",
        "Planned Keyword Two",
    ]
    assert all(
        t.brief_json["evidence"]["source"] == "website_planned_keyword_bank"
        for t in created_topics
    )
    # Consumed planned keywords were removed while untouched #3 remains queued
    assert site.planned_keyword_bank == ["Planned Keyword Three"]


def test_weekly_blog_inventory_blocks_existing_target_and_bank_keywords() -> None:
    from app.services.ai.banned_word_matching import BannedWordMatcher
    from app.services.editorial.blog_keyword_research import (
        LocalAiKeywordCandidate,
        WebsiteKeywordInventory,
        evaluate_candidate_deterministic,
    )

    inventory = WebsiteKeywordInventory(website_id=1)
    inventory.register_blocked("Target Keyword Alpha", "Website target keyword")
    inventory.register_blocked("Bank Keyword Beta", "Website keyword bank")

    reused_target = LocalAiKeywordCandidate(
        category_id=1,
        primary_keyword="Target Keyword Alpha",
        supporting_keywords=["fresh support phrase"],
        topic="Guide to Target Keyword Alpha",
        search_intent="informational",
        seo_title="Target Keyword Alpha: Guide",
        blog_title="Complete Target Keyword Alpha Guide",
        relevance_reason="Testing strict unused policy",
    )
    reused_bank = reused_target.model_copy(
        update={
            "primary_keyword": "Bank Keyword Beta",
            "seo_title": "Bank Keyword Beta Overview",
            "blog_title": "Understanding Bank Keyword Beta",
        }
    )
    fresh_candidate = reused_target.model_copy(
        update={
            "primary_keyword": "Planned Blog Keyword One",
            "seo_title": "Planned Blog Keyword One Explained",
            "blog_title": "How Planned Blog Keyword One Works",
        }
    )

    banned = BannedWordMatcher([])
    assert evaluate_candidate_deterministic(
        reused_target, category_name="Casino", inventory=inventory, banned=banned,
    ).accepted is False
    assert evaluate_candidate_deterministic(
        reused_bank, category_name="Casino", inventory=inventory, banned=banned,
    ).accepted is False
    assert evaluate_candidate_deterministic(
        fresh_candidate, category_name="Casino", inventory=inventory, banned=banned,
    ).accepted is True


def test_article_keyword_usage_checker_detects_matches_and_excludes_self() -> None:
    site = SimpleNamespace(
        id=7,
        name="Jade SportsBet PH",
        keyword_bank=["Existing Bank Keyword"],
        planned_keyword_bank=["Queued Planned Keyword"],
    )
    articles = [
        SimpleNamespace(
            id=11,
            website_id=7,
            title="Current Article",
            focus_keyphrase="Unique Article Keyword",
            status="draft",
        ),
        SimpleNamespace(
            id=12,
            website_id=7,
            title="Published Guide",
            focus_keyphrase="Already Used Article Keyword",
            status="published",
        ),
    ]
    topics = [
        SimpleNamespace(
            id=21,
            website_id=7,
            title="Current Topic",
            focus_keyphrase="Unique Article Keyword",
            status="approved",
        ),
        SimpleNamespace(
            id=22,
            website_id=7,
            title="Planned Topic",
            focus_keyphrase="Topic Only Keyword",
            status="idea",
        ),
    ]

    service = EditorialService(
        settings=SimpleNamespace(app_timezone="Asia/Manila"),  # type: ignore[arg-type]
        website_repo=_MemoryWebsiteRepo(site),  # type: ignore[arg-type]
        content_repo=SimpleNamespace(),  # type: ignore[arg-type]
        keyword_repo=SimpleNamespace(
            list_content_keyword_sources=lambda _wid: [
                ("Live Page Keyword", ["Secondary Page Kw"], [])
            ]
        ),  # type: ignore[arg-type]
        editorial_repo=SimpleNamespace(
            list_articles=lambda _wid, **_kw: articles,
            list_topics=lambda _wid, **_kw: topics,
        ),  # type: ignore[arg-type]
        fetcher=SimpleNamespace(),  # type: ignore[arg-type]
    )

    # 1. Self-exclusion: checking current article's own keyword does not flag itself
    self_check = service.check_keyword_usage(
        7, "unique article keyword", exclude_article_id=11, exclude_topic_id=21
    )
    assert self_check["already_used"] is False
    assert self_check["matches"] == []

    # 2. Detects keyword used in another article
    other_art = service.check_keyword_usage(
        7, "already used article keyword", exclude_article_id=11, exclude_topic_id=21
    )
    assert other_art["already_used"] is True
    assert other_art["matches"][0]["source"] == "editorial_article"
    assert other_art["matches"][0]["id"] == 12

    # 3. Detects keyword in Current Keyword Bank & Website Content
    bank_check = service.check_keyword_usage(7, "existing-bank-keyword")
    assert bank_check["already_used"] is True
    assert bank_check["matches"][0]["source"] == "keyword_bank"

    content_check = service.check_keyword_usage(7, "secondary page kw")
    assert content_check["already_used"] is True
    assert content_check["matches"][0]["source"] == "website_content"

    # 4. Planned keyword is NOT marked already_used, but flags in_planned_bank=True
    planned_check = service.check_keyword_usage(7, "queued planned keyword")
    assert planned_check["already_used"] is False
    assert planned_check["in_planned_bank"] is True

    # 5. FastAPI endpoint check
    app = FastAPI()
    app.include_router(editorial_router.router, prefix="/api/v1")
    app.dependency_overrides[require_admin] = lambda: SimpleNamespace(user=SimpleNamespace(id=1))
    app.dependency_overrides[get_editorial_service] = lambda: service
    client = TestClient(app)

    resp = client.get(
        "/api/v1/editorial/websites/7/keyword-usage",
        params={"keyword": "Topic Only Keyword"},
    )
    assert resp.status_code == 200
    assert resp.json()["already_used"] is True
    assert resp.json()["matches"][0]["source"] == "editorial_topic"
