"""Unit & API tests for Blog Generation category-based LocalAI keyword research."""

from __future__ import annotations

import json
import random
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.dependencies import (
    get_app_settings,
    get_db_session,
    get_editorial_service,
    require_admin,
    require_csrf,
)
from app.core.exceptions import ConflictError, NotFoundError
from app.models.blog_generation import WebsiteBlogCategory, WebsiteBlogSlot, WebsiteBlogWeek
from app.models.editorial import EditorialArticle, EditorialTopic
from app.models.website import Website
from app.routers import blog_generation as blog_generation_router
from app.schemas.blog_generation import (
    BlogCategoryCreateRequest,
    BlogCategoryResponse,
    BlogCategoryUpdateRequest,
    BlogGenerationSettings,
)
from app.services.ai.banned_word_matching import BannedWordMatcher
from app.services.editorial.blog_category_service import (
    BlogCategoryService,
    normalize_category_name,
)
from app.services.editorial.blog_keyword_research import (
    BlogKeywordResearchService,
    CandidateDecision,
    ExistingPageSnapshot,
    LocalAiKeywordCandidate,
    WebsiteKeywordInventory,
    evaluate_candidate_deterministic,
    normalize_keyword_identity,
    select_balanced_random_category,
)
from app.services.editorial.weekly_blog_service import (
    MANILA,
    WeeklyBlogService,
    keyword_identity,
    monday_for,
)


def _make_site(
    site_id: int = 1,
    *,
    name: str = "Jade SportsBet PH",
    domain: str = "jadesportsbet.online",
    status: str = "active",
    initial_scan_completed: bool = True,
    target_keywords: list[str] | None = None,
    keyword_bank: list[str] | None = None,
    planned_keyword_bank: list[str] | None = None,
    restricted_keywords: list[str] | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=site_id,
        name=name,
        brand_name=name,
        domain=domain,
        status=status,
        primary_language="en",
        brand_description="Online gaming, sports, and live casino hub.",
        target_audience="Adult gaming players in the Philippines",
        target_country="Philippines",
        initial_scan_completed=initial_scan_completed,
        target_keywords=list(target_keywords or []),
        keyword_bank=list(keyword_bank or []),
        planned_keyword_bank=list(planned_keyword_bank or []),
        restricted_keywords=list(restricted_keywords or []),
    )


def _make_category(
    cat_id: int,
    website_id: int,
    name: str,
    *,
    source: str = "manual",
    approval_status: str = "approved",
    is_enabled: bool = True,
    description: str | None = None,
    evidence_json: dict[str, Any] | None = None,
) -> WebsiteBlogCategory:
    return WebsiteBlogCategory(
        id=cat_id,
        website_id=website_id,
        name=name,
        normalized_name=normalize_category_name(name),
        description=description,
        source=source,
        approval_status=approval_status,
        is_enabled=is_enabled,
        evidence_json=evidence_json,
    )


def _make_candidate(
    category_id: int,
    primary_keyword: str,
    *,
    seo_title: str | None = None,
    blog_title: str | None = None,
    topic: str | None = None,
    supporting_keywords: list[str] | None = None,
    search_intent: str = "informational",
    relevance_reason: str = "Relevant subtopic for players.",
    research_required: bool = False,
    reference_urls: list[str] | None = None,
) -> LocalAiKeywordCandidate:
    seo = seo_title if seo_title is not None else f"{primary_keyword}: Guide"
    blog = blog_title if blog_title is not None else f"Complete Guide to {primary_keyword}"
    return LocalAiKeywordCandidate(
        category_id=category_id,
        primary_keyword=primary_keyword,
        supporting_keywords=list(supporting_keywords or ["game basics", "player rules"]),
        topic=topic or f"Informational overview of {primary_keyword}",
        search_intent=search_intent,
        seo_title=seo,
        blog_title=blog,
        relevance_reason=relevance_reason,
        research_required=research_required,
        reference_urls=list(reference_urls or []),
    )


class _FakeCategorySession:
    """In-memory session supporting BlogCategoryService CRUD & discovery without SQLite."""

    def __init__(
        self,
        websites: dict[int, Any],
        *,
        categories: list[WebsiteBlogCategory] | None = None,
        contents: list[Any] | None = None,
        sources: list[Any] | None = None,
        scan_urls: list[tuple[str, str | None]] | None = None,
    ) -> None:
        self.websites = websites
        self.categories: list[WebsiteBlogCategory] = list(categories or [])
        self.contents = list(contents or [])
        self.sources = list(sources or [])
        self.scan_urls = list(scan_urls or [])
        self._next_id = max((c.id or 0 for c in self.categories), default=0) + 1
        self.commits = 0

    def get(self, model: Any, pk: int, **_kwargs: Any) -> Any:
        if model is Website:
            return self.websites.get(pk)
        if model is WebsiteBlogCategory:
            return next((c for c in self.categories if c.id == pk), None)
        return None

    def add(self, obj: Any) -> None:
        if isinstance(obj, WebsiteBlogCategory):
            if getattr(obj, "id", None) is None:
                obj.id = self._next_id
                self._next_id += 1
            self.categories.append(obj)

    def delete(self, obj: Any) -> None:
        if obj in self.categories:
            self.categories.remove(obj)

    def flush(self) -> None:
        pass

    def commit(self) -> None:
        self.commits += 1

    def refresh(self, _obj: Any) -> None:
        pass

    def _filter_categories(self, statement: Any) -> list[WebsiteBlogCategory]:
        text = str(statement)
        params = statement.compile().params
        wid = next((v for k, v in params.items() if "website_id" in k), None)
        cid = next((v for k, v in params.items() if k.startswith("id_")), None)
        norm = next((v for k, v in params.items() if "normalized_name" in k), None)
        rows = list(self.categories)
        if wid is not None:
            rows = [c for c in rows if c.website_id == wid]
        if cid is not None and "id != " in text:
            rows = [c for c in rows if c.id != cid]
        elif cid is not None:
            rows = [c for c in rows if c.id == cid]
        if norm is not None:
            rows = [c for c in rows if c.normalized_name == norm]
        if "approval_status =" in text:
            status_val = next((v for k, v in params.items() if "approval_status" in k), None)
            if status_val is not None:
                rows = [c for c in rows if c.approval_status == status_val]
        if "is_enabled IS true" in text or "is_enabled = true" in text:
            rows = [c for c in rows if c.is_enabled]
        rows.sort(key=lambda c: c.name.casefold())
        return rows

    def scalars(self, statement: Any) -> Any:
        text = str(statement)
        if "website_blog_categories" in text:
            items = self._filter_categories(statement)
        elif "website_contents" in text:
            params = statement.compile().params
            wid = next((v for k, v in params.items() if "website_id" in k), None)
            items = [c for c in self.contents if wid is None or c.website_id == wid]
        elif "website_discovery_sources" in text:
            params = statement.compile().params
            wid = next((v for k, v in params.items() if "website_id" in k), None)
            items = [s for s in self.sources if wid is None or s.website_id == wid]
        else:
            items = []

        class _Result:
            def __init__(self, data: list[Any]) -> None:
                self._data = data

            def all(self) -> list[Any]:
                return list(self._data)

            def __iter__(self):
                return iter(self._data)

        return _Result(items)

    def scalar(self, statement: Any) -> Any:
        text = str(statement)
        if "website_blog_categories" in text:
            rows = self._filter_categories(statement)
            return rows[0] if rows else None
        return None

    def execute(self, statement: Any) -> Any:
        text = str(statement)
        rows = list(self.scan_urls) if "scan_discovered_urls" in text else []

        class _Exec:
            def __init__(self, data: list[Any]) -> None:
                self._data = data

            def all(self) -> list[Any]:
                return list(self._data)

        return _Exec(rows)


def _settings(*, localai_enabled: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        localai_enabled=localai_enabled,
        localai_base_url="http://localai.test/v1",
        localai_api_key="test-key",
        localai_model="test-localai-model",
        localai_timeout_seconds=30,
        app_encryption_key="dummy-key",
        app_timezone="Asia/Manila",
        ai_job_stale_timeout_minutes=15,
    )


# ---------------------------------------------------------------------------
# 1. Website-specific Category Management & Duplicate Prevention
# ---------------------------------------------------------------------------
def test_website_specific_category_crud_and_duplicate_prevention() -> None:
    site_a = _make_site(1, name="Site A", domain="site-a.test")
    site_b = _make_site(2, name="Site B", domain="site-b.test")
    db = _FakeCategorySession({1: site_a, 2: site_b})
    svc = BlogCategoryService(db, _settings())  # type: ignore[arg-type]

    casino_a = svc.create_category(
        1, BlogCategoryCreateRequest(name="Casino", description="Table games"),
    )
    assert casino_a.website_id == 1
    assert casino_a.source == "manual"
    assert casino_a.approval_status == "approved"
    assert casino_a.is_enabled is True

    # Duplicate on same website (case/whitespace/punctuation normalized) is rejected
    with pytest.raises(ConflictError):
        svc.create_category(1, BlogCategoryCreateRequest(name="  casino!  "))

    # Same category name on Site B is allowed (website-specific, not global!)
    casino_b = svc.create_category(2, BlogCategoryCreateRequest(name="Casino"))
    assert casino_b.website_id == 2
    assert casino_b.id != casino_a.id

    # Cross-website isolation on update/delete
    with pytest.raises(NotFoundError):
        svc.update_category(2, casino_a.id, BlogCategoryUpdateRequest(name="Hijacked"))
    with pytest.raises(NotFoundError):
        svc.delete_category(2, casino_a.id)

    # Edit, disable, enable, remove
    updated = svc.update_category(
        1, casino_a.id, BlogCategoryUpdateRequest(name="Live Casino", is_enabled=False),
    )
    assert updated.name == "Live Casino"
    assert updated.is_enabled is False
    assert svc.list_active_approved(1) == []

    svc.update_category(1, casino_a.id, BlogCategoryUpdateRequest(is_enabled=True))
    assert len(svc.list_active_approved(1)) == 1

    svc.delete_category(1, casino_a.id)
    assert svc.list_categories(1) == []
    # Site B unaffected
    assert len(svc.list_categories(2)) == 1


# ---------------------------------------------------------------------------
# 2. Website Scanner Category Discovery, LocalAI Normalization & Preservation
# ---------------------------------------------------------------------------
def test_scanner_category_discovery_preserves_manual_and_respects_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = _make_site(1)
    manual_cat = _make_category(
        10, 1, "Casino", source="manual", approval_status="approved", is_enabled=True,
    )
    disabled_cat = _make_category(
        11, 1, "Sports", source="manual", approval_status="approved", is_enabled=False,
    )
    rejected_cat = _make_category(
        12, 1, "Fishing Games", source="website_scan", approval_status="rejected", is_enabled=False,
    )

    contents = [
        SimpleNamespace(
            website_id=1,
            url="https://jadesportsbet.online/",
            canonical_url="https://jadesportsbet.online/",
            content_type="homepage",
            title="Home",
            h1_text="Jade SportsBet",
            categories=[],
            structured_data_json={
                "navigation_links": [
                    {"label": "Slots", "url": "https://jadesportsbet.online/slots"},
                    {"label": "About Us", "url": "https://jadesportsbet.online/about"},
                    {"label": "Fishing Games", "url": "https://jadesportsbet.online/fishing-games"},
                ],
                "jsonld_objects": [
                    {
                        "@type": "BreadcrumbList",
                        "itemListElement": [
                            {"position": 1, "name": "Home"},
                            {"position": 2, "name": "Live Casino"},
                            {"position": 3, "name": "Baccarat"},
                        ],
                    }
                ],
            },
        ),
        SimpleNamespace(
            website_id=1,
            url="https://jadesportsbet.online/category/game-guides/",
            canonical_url="https://jadesportsbet.online/category/game-guides/",
            content_type="category",
            title="Game Guides - Jade",
            h1_text="Game Guides",
            categories=["Game Guides"],
            structured_data_json={
                "jsonld_objects": [{"@type": "Article", "articleSection": "Slots"}]
            },
        ),
    ]
    sources = [
        SimpleNamespace(
            website_id=1,
            source_type="sitemap_xml",
            endpoint_url="https://jadesportsbet.online/slots-sitemap.xml",
        )
    ]

    db = _FakeCategorySession(
        {1: site},
        categories=[manual_cat, disabled_cat, rejected_cat],
        contents=contents,
        sources=sources,
    )
    svc = BlogCategoryService(db, _settings())  # type: ignore[arg-type]

    # Mock LocalAI classification (zero Gemini!)
    localai_calls: list[dict[str, Any]] = []

    def fake_localai(self_provider: Any, **kwargs: Any) -> SimpleNamespace:
        localai_calls.append(kwargs)
        return SimpleNamespace(
            raw_text=json.dumps(
                {
                    "categories": [
                        {
                            "name": "Slots",
                            "description": "Online slot machines and mechanics",
                            "relevant": True,
                            "source_candidates": ["Slots"],
                            "reason": "Main gaming vertical",
                        },
                        {
                            "name": "Live Casino",
                            "description": "Live dealer casino tables",
                            "relevant": True,
                            "source_candidates": ["Live Casino"],
                            "reason": "Core breadcrumb section",
                        },
                        {
                            "name": "Game Guides",
                            "description": "Informational rules and tutorials",
                            "relevant": True,
                            "source_candidates": ["Game Guides"],
                            "reason": "Blog category archive",
                        },
                        # Attempt to re-suggest manual, disabled, and rejected categories
                        {
                            "name": "Casino",
                            "description": "Should not overwrite manual",
                            "relevant": True,
                            "source_candidates": ["Casino"],
                            "reason": "Duplicate of manual",
                        },
                        {
                            "name": "Sports",
                            "description": "Should not re-enable disabled",
                            "relevant": True,
                            "source_candidates": ["Sports"],
                            "reason": "Duplicate of disabled",
                        },
                        {
                            "name": "Fishing Games",
                            "description": "Should not reintroduce rejected",
                            "relevant": True,
                            "source_candidates": ["Fishing Games"],
                            "reason": "Previously rejected",
                        },
                    ]
                }
            )
        )

    monkeypatch.setattr(
        "app.services.editorial.blog_category_service.LocalAiProvider.evaluate_blog_context",
        fake_localai,
    )

    result = svc.discover_and_save_categories(1)
    assert result.used_localai is True
    assert len(localai_calls) == 1
    assert result.discovered_count == 3
    assert result.skipped_existing_count == 3

    by_norm = {c.normalized_name: c for c in db.categories}
    # Manual category preserved untouched
    assert by_norm["casino"].source == "manual"
    assert by_norm["casino"].approval_status == "approved"
    assert by_norm["casino"].is_enabled is True
    # Disabled manual category stays disabled
    assert by_norm["sports"].is_enabled is False
    # Rejected scan category stays rejected (never reintroduced!)
    assert by_norm["fishing games"].approval_status == "rejected"
    assert by_norm["fishing games"].is_enabled is False
    # Newly discovered categories are saved as suggested pending approval
    for discovered_key in ("slots", "live casino", "game guides"):
        row = by_norm[discovered_key]
        assert row.source == "website_scan"
        assert row.approval_status == "suggested"
        assert row.is_enabled is False

    # Re-running discovery creates zero duplicates
    rerun = svc.discover_and_save_categories(1)
    assert rerun.discovered_count == 0


# ---------------------------------------------------------------------------
# 3. Balanced Random Category Selection & Failover
# ---------------------------------------------------------------------------
def test_random_category_selection_distributes_evenly_and_fails_over() -> None:
    cats = [
        _make_category(1, 1, "Casino"),
        _make_category(2, 1, "Slots"),
        _make_category(3, 1, "Sports"),
    ]
    usage = {1: 0, 2: 0, 3: 0}
    rng = random.Random(42)
    picked_first_round: list[int] = []
    for _ in range(3):
        chosen = select_balanced_random_category(
            cats, usage_counts=usage, exhausted_ids=set(), rng=rng,
        )
        assert chosen is not None
        picked_first_round.append(chosen.id)
        usage[chosen.id] += 1

    # All 3 distinct categories picked before repeating any category
    assert set(picked_first_round) == {1, 2, 3}

    # If categories 1 & 2 are exhausted, selection fails over cleanly to 3
    chosen_after_exhaust = select_balanced_random_category(
        cats, usage_counts=usage, exhausted_ids={1, 2}, rng=rng,
    )
    assert chosen_after_exhaust is not None
    assert chosen_after_exhaust.id == 3

    # If all exhausted -> returns None (prevents infinite loops)
    assert select_balanced_random_category(
        cats, usage_counts=usage, exhausted_ids={1, 2, 3}, rng=rng,
    ) is None


# ---------------------------------------------------------------------------
# 4. Strict Unused Keyword Validation, Content Verification & Title Rules
# ---------------------------------------------------------------------------
def test_strict_unused_keyword_and_content_verification_rules() -> None:
    banned = BannedWordMatcher(["guaranteed win"])
    inv = WebsiteKeywordInventory(website_id=1)
    inv.register_blocked("live baccarat philippines", "Homepage focus keyphrase")
    inv.register_blocked("online slot machines", "Game page primary keyword")
    inv.register_blocked("baccarat payout table", "Existing page secondary keyword")
    inv.register_blocked("poker hand rankings", "Published blog keyword")
    inv.register_blocked("sports parlay guide", "Reserved blog slot")
    inv.existing_article_titles.append(("How to Read Sports Betting Odds", "draft"))
    inv.existing_pages.append(
        ExistingPageSnapshot(
            content_id=100,
            content_type="game_page",
            url="https://jadesportsbet.online/games/roulette-wheel-layout",
            slug_identity="roulette wheel layout",
            title="Roulette Wheel Layout and Numbers",
            title_identity="roulette wheel layout and numbers",
            h1_text="Roulette Wheel Layout Guide",
            h1_identity="roulette wheel layout guide",
            meta_description="Explore European and American roulette wheel numbers.",
            summary="This guide mentions casino chips, bankroll sizing, and wheel layout.",
            focus_keyphrase="roulette wheel layout",
            secondary_keywords=("american roulette numbers",),
        )
    )

    # 1) Category echo rejected
    d_echo = evaluate_candidate_deterministic(
        _make_candidate(1, "Casino", seo_title="Casino Guide", blog_title="Casino Guide"),
        category_name="Casino", inventory=inv, banned=banned,
    )
    assert not d_echo.accepted
    assert "category" in d_echo.reason.lower()

    # 2) Existing primary keyword rejected even with different search intent & Unicode/case diff
    d_primary = evaluate_candidate_deterministic(
        _make_candidate(
            1,
            "LIVE  Baccarat   Philippines!",
            search_intent="commercial",
            seo_title="LIVE  Baccarat   Philippines! Rules",
            blog_title="LIVE  Baccarat   Philippines! Explained",
        ),
        category_name="Casino", inventory=inv, banned=banned,
    )
    assert not d_primary.accepted
    assert "already used" in d_primary.reason.lower()

    # 3) Existing secondary keyword rejected as new primary keyword
    d_secondary = evaluate_candidate_deterministic(
        _make_candidate(1, "Baccarat Payout Table"),
        category_name="Casino", inventory=inv, banned=banned,
    )
    assert not d_secondary.accepted

    # 4) Singular/plural minor variation rejected
    d_stem = evaluate_candidate_deterministic(
        _make_candidate(1, "online slot machine"),
        category_name="Slots", inventory=inv, banned=banned,
    )
    assert not d_stem.accepted
    assert "variation" in d_stem.reason.lower()

    # 5) RapidFuzz near-duplicate rejected
    d_fuzzy = evaluate_candidate_deterministic(
        _make_candidate(1, "poker hand ranking"),
        category_name="Casino", inventory=inv, banned=banned,
    )
    assert not d_fuzzy.accepted

    # 6) Reserved slot keyword rejected
    d_reserved = evaluate_candidate_deterministic(
        _make_candidate(1, "sports parlay guide"),
        category_name="Sports", inventory=inv, banned=banned,
    )
    assert not d_reserved.accepted

    # 7) Existing URL slug match rejected
    d_slug = evaluate_candidate_deterministic(
        _make_candidate(1, "roulette wheel layouts"),
        category_name="Casino", inventory=inv, banned=banned,
    )
    assert not d_slug.accepted

    # 8) Existing draft article title overlap rejected
    d_title = evaluate_candidate_deterministic(
        _make_candidate(
            1,
            "reading sports betting odds",
            blog_title="How to Read Sports Betting Odds Easily",
            topic="How to Read Sports Betting Odds",
        ),
        category_name="Sports", inventory=inv, banned=banned,
    )
    assert not d_title.accepted

    # 9) Banned word rejected
    d_banned = evaluate_candidate_deterministic(
        _make_candidate(1, "baccarat guaranteed win system"),
        category_name="Casino", inventory=inv, banned=banned,
    )
    assert not d_banned.accepted
    assert "banned" in d_banned.reason.lower()

    # 10) Title validation rules enforced (SEO title must start with keyword & <= 60 chars)
    d_bad_seo = evaluate_candidate_deterministic(
        _make_candidate(
            1,
            "blackjack basic strategy chart",
            seo_title="Learn blackjack basic strategy chart today",
            blog_title="How to Use a blackjack basic strategy chart",
        ),
        category_name="Casino", inventory=inv, banned=banned,
    )
    assert not d_bad_seo.accepted
    assert "title validation" in d_bad_seo.reason.lower()

    d_long_seo = evaluate_candidate_deterministic(
        _make_candidate(
            1,
            "blackjack basic strategy chart",
            seo_title="blackjack basic strategy chart for every casino table player worldwide",
            blog_title="Complete blackjack basic strategy chart",
        ),
        category_name="Casino", inventory=inv, banned=banned,
    )
    assert not d_long_seo.accepted

    # 11) Genuinely distinct topic whose words only appear incidentally in summary is ACCEPTED
    #     (even if supporting_keywords contain an existing phrase!)
    d_fresh = evaluate_candidate_deterministic(
        _make_candidate(
            1,
            "casino bankroll sizing",
            supporting_keywords=["baccarat payout table", "session budgeting"],
            seo_title="casino bankroll sizing for beginners",
            blog_title="Smart casino bankroll sizing for Responsible Play",
        ),
        category_name="Casino", inventory=inv, banned=banned,
    )
    assert d_fresh.accepted is True


# ---------------------------------------------------------------------------
# 5. LocalAI-Exclusive Research (ZERO Gemini) + Authorized Reference URLs Only
# ---------------------------------------------------------------------------
def test_localai_keyword_research_uses_zero_gemini_and_sanitizes_urls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = _make_site(1)
    category = _make_category(5, 1, "Casino")
    inv = WebsiteKeywordInventory(website_id=1)
    inv.register_blocked("baccarat rules", "Published blog")

    # Ensure Gemini provider is NEVER touched
    def forbid_gemini(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("Gemini must NEVER be called during keyword research!")

    monkeypatch.setattr(
        "app.services.ai.gemini.GeminiSdkProvider.generate", forbid_gemini, raising=False,
    )
    monkeypatch.setattr(
        "app.services.ai.gemini.GeminiSdkProvider.generate_structured",
        forbid_gemini,
        raising=False,
    )

    authorized_url = "https://trusted.source.test/baccarat-glossary"
    hallucinated_url = "https://invented.example.com/fake-stats"

    def fake_localai(self_provider: Any, **kwargs: Any) -> SimpleNamespace:
        body = json.loads(kwargs["user_prompt"])
        assert body["selected_category"]["name"] == "Casino"
        assert "baccarat rules" in body["existing_keywords_do_not_reuse"]
        return SimpleNamespace(
            raw_text=json.dumps(
                {
                    "candidates": [
                        {
                            "category_id": 999,
                            "primary_keyword": "baccarat shoe terminology",
                            "supporting_keywords": ["punto banco terms"],
                            "topic": "Common terms used around the baccarat shoe",
                            "search_intent": "informational",
                            "seo_title": "baccarat shoe terminology explained",
                            "blog_title": "Essential baccarat shoe terminology for Beginners",
                            "relevance_reason": "Distinct Casino informational topic",
                            "research_required": False,
                            "reference_urls": [authorized_url, hallucinated_url],
                        }
                    ]
                }
            )
        )

    monkeypatch.setattr(
        "app.services.editorial.blog_keyword_research.LocalAiProvider.evaluate_blog_context",
        fake_localai,
    )

    class _MinimalDb:
        def scalar(self, *_args: Any, **_kwargs: Any) -> None:
            return None

    svc = BlogKeywordResearchService(_MinimalDb(), _settings())  # type: ignore[arg-type]
    monkeypatch.setattr(
        svc,
        "_gather_python_context",
        lambda *_a, **_kw: {
            "knowledge_summary": "Licensed gaming brand",
            "gsc_queries": [{"query": "baccarat terms", "clicks": 5, "impressions": 100}],
            "research_references": [
                {"title": "Glossary", "url": authorized_url, "summary": "Verified glossary"}
            ],
            "relevant_summaries": [],
        },
    )

    candidates, err = svc.research_for_category(
        site=site,  # type: ignore[arg-type]
        category=category,
        inventory=inv,
        banned=BannedWordMatcher([]),
        language="en",
    )
    assert err is None
    assert len(candidates) == 1
    assert candidates[0].category_id == 5
    assert candidates[0].reference_urls == [authorized_url]
    assert candidates[0]._research_provider == "localai"
    assert "_research_provider" not in candidates[0].model_dump()


# ---------------------------------------------------------------------------
# 6. Weekly Planning, Concurrency Re-check, Per-Site Uniqueness & Shortages
# ---------------------------------------------------------------------------
class _InMemoryWeeklyRepo:
    def __init__(self, sites: dict[int, SimpleNamespace]) -> None:
        self.sites = sites
        self.db = SimpleNamespace(
            add=self._add,
            flush=lambda: None,
            commit=lambda: None,
            rollback=lambda: None,
        )
        self.settings_rows: dict[int, BlogGenerationSettings] = {}
        self.weeks: dict[tuple[int, date], WebsiteBlogWeek] = {}
        self.slots_list: list[WebsiteBlogSlot] = []
        self.topics: dict[int, EditorialTopic] = {}
        self.articles: dict[int, EditorialArticle] = {}
        self._next_id = 1
        self.lock_calls = 0

    def _add(self, obj: Any) -> None:
        if getattr(obj, "id", None) is None:
            obj.id = self._next_id
            self._next_id += 1
        if isinstance(obj, EditorialTopic):
            self.topics[obj.id] = obj
        elif isinstance(obj, WebsiteBlogSlot):
            self.slots_list.append(obj)

    def website(self, website_id: int, *, lock: bool = False) -> Any:
        if lock:
            self.lock_calls += 1
        return self.sites.get(website_id)

    def settings(self, website_id: int) -> Any:
        return self.settings_rows.get(website_id)

    def week(self, website_id: int, monday: date) -> WebsiteBlogWeek | None:
        return self.weeks.get((website_id, monday))

    def create_week(
        self, website_id: int, monday: date, _start: datetime, _end: datetime, _user_id: int | None,
    ) -> WebsiteBlogWeek:
        wk = WebsiteBlogWeek(
            id=self._next_id,
            website_id=website_id,
            week_start=monday,
            editorial_plan_id=self._next_id + 1000,
        )
        self._next_id += 1
        self.weeks[(website_id, monday)] = wk
        return wk

    def slots(self, week_id: int) -> list[WebsiteBlogSlot]:
        return [s for s in self.slots_list if s.week_id == week_id]

    def active_slots(self, website_id: int) -> list[WebsiteBlogSlot]:
        return [
            s for s in self.slots_list
            if s.website_id == website_id and s.active_slot_key is not None
        ]

    def existing_topics(self, _website_id: int) -> list[tuple]:
        return []

    def visible_publication_times(self, *_args: Any) -> list[datetime]:
        return []

    def article(self, article_id: int | None) -> Any:
        return self.articles.get(article_id) if article_id is not None else None

    def topic(self, topic_id: int) -> Any:
        return self.topics.get(topic_id)

    def ai_job(self, *_args: Any) -> None:
        return None

    def publication(self, *_args: Any) -> None:
        return None

    def publication_job(self, *_args: Any) -> None:
        return None

    def content(self, *_args: Any) -> None:
        return None

    def latest_preparation_shortage(self, *_args: Any) -> None:
        return None

    def latest_preparation_summary(self, *_args: Any) -> None:
        return None


def _make_weekly_service(
    sites: dict[int, SimpleNamespace],
    categories_by_site: dict[int, list[WebsiteBlogCategory]],
    inventory_factory: Any,
    research_fn: Any,
    semantic_fn: Any | None = None,
) -> tuple[WeeklyBlogService, _InMemoryWeeklyRepo]:
    repo = _InMemoryWeeklyRepo(sites)

    def save_article(_existing: Any, data: dict[str, Any], **_kw: Any) -> SimpleNamespace:
        aid = repo._next_id
        repo._next_id += 1
        merged = {
            "id": aid,
            "body_markdown": "",
            "generation_issues": [],
            "banned_word_violations": [],
            **data,
        }
        art = SimpleNamespace(**merged)
        repo.articles[aid] = art  # type: ignore[assignment]
        return art

    editorial = SimpleNamespace(
        settings=_settings(),
        editorial_repo=SimpleNamespace(
            list_banned_words=lambda: [],
            save_article=save_article,
        ),
        _slug=lambda title: normalize_keyword_identity(title).replace(" ", "-"),
    )
    svc = WeeklyBlogService(repo, editorial)  # type: ignore[arg-type]
    svc._active_categories = lambda wid: [  # type: ignore[method-assign]
        c for c in categories_by_site.get(wid, [])
        if c.approval_status == "approved" and c.is_enabled
    ]
    svc._all_categories = lambda wid: list(categories_by_site.get(wid, []))  # type: ignore[method-assign]
    svc._build_inventory = inventory_factory  # type: ignore[method-assign]
    svc._research_category_candidates = research_fn  # type: ignore[method-assign]
    if semantic_fn is not None:
        svc._verify_semantic_uniqueness = semantic_fn  # type: ignore[method-assign]
    return svc, repo


def test_weekly_plan_distributes_categories_rejects_used_and_isolates_websites() -> None:
    site_a = _make_site(1, name="Site A", domain="site-a.test", initial_scan_completed=False)
    site_b = _make_site(2, name="Site B", domain="site-b.test", initial_scan_completed=True)
    cats = {
        1: [_make_category(10, 1, "Casino"), _make_category(11, 1, "Slots")],
        2: [_make_category(20, 2, "Casino")],
    }
    monday = monday_for(datetime.now(MANILA).date()) + timedelta(days=7)

    def inv_factory(site: Any, active: list[WebsiteBlogSlot]) -> WebsiteKeywordInventory:
        inv = WebsiteKeywordInventory(website_id=site.id)
        if site.id == 1:
            inv.register_blocked("live baccarat", "Site A homepage keyword")
            inv.inventory_incomplete = True
            inv.inventory_warning = "Website content inventory is incomplete. Refresh scan."
        for s in active:
            if s.active_keyword_hash is not None or s.reservation_status == "used":
                inv.register_blocked(s.keyword, "Reserved slot")
        return inv

    def research_fn(**kwargs: Any) -> tuple[list[LocalAiKeywordCandidate], str | None]:
        cat = kwargs["category"]
        if cat.website_id == 1 and cat.name == "Casino":
            return (
                [
                    _make_candidate(cat.id, "live baccarat"),  # Already used -> must reject!
                    _make_candidate(cat.id, "baccarat roadmaps"),
                ],
                None,
            )
        if cat.website_id == 1 and cat.name == "Slots":
            return ([_make_candidate(cat.id, "slot volatility explained")], None)
        # Site B CAN use "live baccarat" because uniqueness is strictly per website!
        return ([_make_candidate(cat.id, "live baccarat")], None)

    svc, repo = _make_weekly_service({1: site_a, 2: site_b}, cats, inv_factory, research_fn)
    repo.settings_rows[1] = BlogGenerationSettings(
        posts=2, frequency="weekly", publication_time=time(9),
    )
    repo.settings_rows[2] = BlogGenerationSettings(
        posts=1, frequency="weekly", publication_time=time(9),
    )

    week_a = svc.generate_week(1, monday)
    assert repo.lock_calls >= 1
    assert week_a.planned_article_count == 2
    assert week_a.shortage_count == 0
    assert week_a.inventory_warning is not None
    assert {row.category_name for row in week_a.articles} == {"Casino", "Slots"}
    assert {row.primary_keyword for row in week_a.articles} == {
        "baccarat roadmaps",
        "slot volatility explained",
    }
    assert any(r["primary_keyword"] == "live baccarat" for r in week_a.rejected_candidates)
    assert all(row.selection_reason for row in week_a.articles)

    # Category filter returns only matching category rows
    filtered = svc.get_week(1, monday, category_id=10)
    assert len(filtered.articles) == 1
    assert filtered.articles[0].category_name == "Casino"

    # Website-specific uniqueness: Site B accepts "live baccarat"
    week_b = svc.generate_week(2, monday)
    assert week_b.planned_article_count == 1
    assert week_b.articles[0].primary_keyword == "live baccarat"


def test_weekly_plan_reports_shortage_without_reusing_existing_keywords() -> None:
    site = _make_site(1, target_keywords=["used target keyword"])
    cats = {1: [_make_category(10, 1, "Casino")]}
    monday = monday_for(datetime.now(MANILA).date()) + timedelta(days=7)

    def inv_factory(s: Any, _active: list[WebsiteBlogSlot]) -> WebsiteKeywordInventory:
        inv = WebsiteKeywordInventory(website_id=s.id)
        inv.register_blocked("used target keyword", "Website target keyword")
        return inv

    # LocalAI only proposes the already-used keyword -> MUST reject and report shortage!
    def research_fn(**kwargs: Any) -> tuple[list[LocalAiKeywordCandidate], str | None]:
        return ([_make_candidate(kwargs["category"].id, "used target keyword")], None)

    svc, repo = _make_weekly_service({1: site}, cats, inv_factory, research_fn)
    repo.settings_rows[1] = BlogGenerationSettings(
        posts=2, frequency="weekly", publication_time=time(9),
    )

    week = svc.generate_week(1, monday)
    assert week.planned_article_count == 0
    assert week.shortage_count == 2
    assert len(week.shortage_reasons) >= 1
    assert len(week.rejected_candidates) >= 1


def test_weekly_plan_concurrent_lock_recheck_blocks_duplicate_reservation() -> None:
    site = _make_site(1)
    cats = {1: [_make_category(10, 1, "Casino")]}
    monday = monday_for(datetime.now(MANILA).date()) + timedelta(days=7)
    build_count = 0

    def inv_factory(s: Any, _active: list[WebsiteBlogSlot]) -> WebsiteKeywordInventory:
        nonlocal build_count
        build_count += 1
        inv = WebsiteKeywordInventory(website_id=s.id)
        # Simulate another concurrent job reserving "craps pass line odds" while lock was waited on
        if build_count >= 2:
            inv.register_blocked("craps pass line odds", "Concurrent job reservation")
        return inv

    def research_fn(**kwargs: Any) -> tuple[list[LocalAiKeywordCandidate], str | None]:
        return ([_make_candidate(kwargs["category"].id, "craps pass line odds")], None)

    svc, repo = _make_weekly_service({1: site}, cats, inv_factory, research_fn)
    repo.settings_rows[1] = BlogGenerationSettings(
        posts=1, frequency="weekly", publication_time=time(9),
    )

    week = svc.generate_week(1, monday)
    assert week.planned_article_count == 0
    assert week.shortage_count == 1
    assert any("Concurrent reservation" in r["reason"] for r in week.rejected_candidates)


def test_weekly_plan_semantic_duplicate_verification_rejects_borderline_duplicate() -> None:
    site = _make_site(1)
    cats = {1: [_make_category(10, 1, "Casino")]}
    monday = monday_for(datetime.now(MANILA).date()) + timedelta(days=7)

    def inv_factory(s: Any, _active: list[WebsiteBlogSlot]) -> WebsiteKeywordInventory:
        inv = WebsiteKeywordInventory(website_id=s.id)
        inv.existing_pages.append(
            ExistingPageSnapshot(
                content_id=50,
                content_type="blog_post",
                url="https://jadesportsbet.online/blog/baccarat-banker-bet-odds",
                slug_identity="baccarat banker bet odds",
                title="Understanding Baccarat Banker Bet House Edge",
                title_identity="understanding baccarat banker bet house edge",
                h1_text="Baccarat Banker Bet House Edge",
                h1_identity="baccarat banker bet house edge",
                meta_description="Compare banker and player house edge in baccarat.",
                summary="Detailed banker bet probability breakdown.",
                focus_keyphrase="baccarat banker house edge",
                secondary_keywords=(),
            )
        )
        return inv

    def research_fn(**kwargs: Any) -> tuple[list[LocalAiKeywordCandidate], str | None]:
        cat = kwargs["category"]
        return (
            [
                _make_candidate(
                    cat.id,
                    "baccarat banker bet advantage",
                    topic="Baccarat banker bet house edge comparison",
                ),
                _make_candidate(
                    cat.id,
                    "dragon tiger scoring rules",
                    topic="How card values work in Dragon Tiger",
                ),
            ],
            None,
        )

    semantic_calls: list[str] = []

    def fake_semantic(**kwargs: Any) -> CandidateDecision:
        kw = kwargs["candidate"].primary_keyword
        semantic_calls.append(kw)
        return CandidateDecision(
            accepted=False,
            reason="LocalAI verified duplicate topic with existing banker bet house edge post.",
            matched_source="Understanding Baccarat Banker Bet House Edge",
            verified_by_localai=True,
        )

    svc, repo = _make_weekly_service(
        {1: site}, cats, inv_factory, research_fn, semantic_fn=fake_semantic,
    )
    repo.settings_rows[1] = BlogGenerationSettings(
        posts=1, frequency="weekly", publication_time=time(9),
    )

    week = svc.generate_week(1, monday)
    assert semantic_calls == ["baccarat banker bet advantage"]
    assert week.planned_article_count == 1
    assert week.articles[0].primary_keyword == "dragon tiger scoring rules"
    assert any(
        r["primary_keyword"] == "baccarat banker bet advantage"
        for r in week.rejected_candidates
    )


def test_reservation_retained_on_failure_released_on_cancel_blocked_when_used() -> None:
    """Verify Section 7 keyword lifecycle semantics."""
    # Active/failed slot (active_keyword_hash present) -> blocked
    inv_failed = WebsiteKeywordInventory(website_id=1)
    failed_slot = SimpleNamespace(
        keyword="keno number frequency",
        active_keyword_hash="abc123",
        actual_published_at=None,
        reservation_status="needs_review",
    )
    if failed_slot.active_keyword_hash is not None or failed_slot.reservation_status == "used":
        inv_failed.register_blocked(failed_slot.keyword, "Reserved blog slot")
    assert keyword_identity("keno number frequency") in inv_failed.blocked_keywords

    # Cancelled slot (active_keyword_hash=None, reservation_status="unused") -> released
    inv_cancelled = WebsiteKeywordInventory(website_id=1)
    cancelled_slot = SimpleNamespace(
        keyword="keno number frequency",
        active_keyword_hash=None,
        actual_published_at=None,
        reservation_status="unused",
    )
    if (
        cancelled_slot.active_keyword_hash is not None
        or cancelled_slot.actual_published_at is not None
        or cancelled_slot.reservation_status == "used"
    ):
        inv_cancelled.register_blocked(cancelled_slot.keyword, "Reserved blog slot")
    assert keyword_identity("keno number frequency") not in inv_cancelled.blocked_keywords

    # Published/used slot -> permanently blocked
    inv_used = WebsiteKeywordInventory(website_id=1)
    used_slot = SimpleNamespace(
        keyword="keno number frequency",
        active_keyword_hash="abc123",
        actual_published_at=datetime(2026, 12, 15, 1, 0),
        reservation_status="used",
    )
    if (
        used_slot.active_keyword_hash is not None
        or used_slot.actual_published_at is not None
        or used_slot.reservation_status == "used"
    ):
        inv_used.register_blocked(used_slot.keyword, "Published blog slot")
    assert keyword_identity("keno number frequency") in inv_used.blocked_keywords


# ---------------------------------------------------------------------------
# 7. FastAPI Endpoints Smoke Test for Blog Categories
# ---------------------------------------------------------------------------
def test_blog_category_api_endpoints_crud_and_validation() -> None:
    site = _make_site(1)
    db = _FakeCategorySession({1: site})
    app = FastAPI()
    app.include_router(blog_generation_router.router, prefix="/api/v1")
    app.dependency_overrides[require_admin] = lambda: SimpleNamespace(user=SimpleNamespace(id=1))
    app.dependency_overrides[require_csrf] = lambda: SimpleNamespace(user=SimpleNamespace(id=1))
    app.dependency_overrides[get_db_session] = lambda: db
    app.dependency_overrides[get_app_settings] = lambda: _settings()
    app.dependency_overrides[get_editorial_service] = lambda: SimpleNamespace(settings=_settings())
    client = TestClient(app)

    create_resp = client.post(
        "/api/v1/blog-generation/1/categories",
        json={"name": "Fishing Games", "description": "Arcade fishing titles"},
    )
    assert create_resp.status_code == 201
    created = BlogCategoryResponse.model_validate(create_resp.json())
    assert created.name == "Fishing Games"
    assert created.source == "manual"
    assert created.approval_status == "approved"

    list_resp = client.get("/api/v1/blog-generation/1/categories")
    assert list_resp.status_code == 200
    assert len(list_resp.json()) == 1

    patch_resp = client.patch(
        f"/api/v1/blog-generation/1/categories/{created.id}",
        json={"is_enabled": False},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["is_enabled"] is False

    del_resp = client.delete(f"/api/v1/blog-generation/1/categories/{created.id}")
    assert del_resp.status_code == 204
    assert client.get("/api/v1/blog-generation/1/categories").json() == []


# ---------------------------------------------------------------------------
# 8. Generate 10 Planned Keywords (LocalAI + Categories + Unused Enforcement)
# ---------------------------------------------------------------------------
def test_generate_10_planned_keywords_uses_localai_categories_and_blocks_used_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = _make_site(
        1,
        target_keywords=["existing target kw"],
        keyword_bank=["existing bank kw"],
        planned_keyword_bank=["already queued kw"],
    )
    cats = [
        _make_category(10, 1, "Casino"),
        _make_category(11, 1, "Slots"),
    ]

    # Gemini must NEVER be called
    def forbid_gemini(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("Gemini must NEVER be called for planned keyword generation!")

    monkeypatch.setattr(
        "app.services.ai.gemini.GeminiSdkProvider.generate", forbid_gemini, raising=False,
    )

    class _FakeDb:
        def __init__(self) -> None:
            self.activities: list[Any] = []

        def get(self, model: Any, pk: int, **_kw: Any) -> Any:
            return site if model is Website and pk == 1 else None

        def add(self, obj: Any) -> None:
            self.activities.append(obj)

        def flush(self) -> None:
            pass

        def commit(self) -> None:
            pass

        def rollback(self) -> None:
            pass

    db = _FakeDb()
    svc = BlogKeywordResearchService(db, _settings())  # type: ignore[arg-type]

    monkeypatch.setattr(
        "app.services.editorial.blog_keyword_research.BlogCategoryService.list_active_approved",
        lambda _self, _wid: cats,
    )
    monkeypatch.setattr(
        "app.services.editorial.blog_keyword_research.SQLAlchemyBannedWordRepository.list_active_phrases",
        lambda _self: ["guaranteed win"],
    )
    monkeypatch.setattr(
        "app.services.editorial.blog_keyword_research.SQLAlchemyActivityLogRepository.create",
        lambda _self, **_kw: None,
    )

    monkeypatch.setattr(
        "app.services.editorial.blog_keyword_research."
        "SQLAlchemyKeywordApprovalRepository.list_content_keyword_sources",
        lambda _self, _site_id: [("existing page kw", [], [])],
    )

    casino_pool = [
        _make_candidate(10, "existing page kw"),          # MUST BE REJECTED (used on another page!)
        _make_candidate(10, "already queued kw"),         # MUST BE REJECTED (already in planned!)
        _make_candidate(10, "baccarat guaranteed win"),   # MUST BE REJECTED (banned word!)
        _make_candidate(10, "baccarat third card rule"),
        _make_candidate(10, "live blackjack split pairs"),
        _make_candidate(10, "european roulette call bets"),
        _make_candidate(10, "sic bo triple payout odds"),
        _make_candidate(10, "dragon tiger tie bet house edge"),
    ]
    slots_pool = [
        _make_candidate(11, "existing target kw"),        # MUST BE REJECTED (target keyword!)
        _make_candidate(11, "slot hit frequency explained"),
        _make_candidate(11, "megaways reel mechanics guide"),
        _make_candidate(11, "cascading reels slot feature"),
        _make_candidate(11, "progressive jackpot seed value"),
        _make_candidate(11, "cluster pays slot grid rules"),
    ]

    def fake_research(**kwargs: Any) -> list[str]:
        cat = kwargs["category"]
        return [item.primary_keyword for item in (casino_pool if cat.id == 10 else slots_pool)]

    monkeypatch.setattr(svc, "_planned_keyword_batch", fake_research)
    monkeypatch.setattr(svc, "config_for", lambda _task: ("http://localai", "", "m", 60))

    result = svc.generate_planned_keywords(1, count=10, user_id=1)
    assert len(result.added) == 10
    assert result.rejected_count >= 4
    assert set(result.categories_used) == {"Casino", "Slots"}
    # Existing planned keyword preserved + 10 brand new unused keywords appended
    assert len(result.planned_keywords) == 11
    assert result.planned_keywords[0] == "already queued kw"
    assert site.planned_keyword_bank == result.planned_keywords
    for forbidden in ("existing page kw", "existing target kw", "baccarat guaranteed win"):
        assert forbidden not in result.added


def test_weekly_blog_plan_consumes_queued_planned_keywords_first() -> None:
    site = _make_site(
        1,
        planned_keyword_bank=["baccarat shoe cutting rules", "slot volatility rating"],
    )
    cats = {1: [_make_category(10, 1, "Casino"), _make_category(11, 1, "Slots")]}
    monday = monday_for(datetime.now(MANILA).date()) + timedelta(days=7)

    def inv_factory(s: Any, active: list[WebsiteBlogSlot]) -> WebsiteKeywordInventory:
        inv = WebsiteKeywordInventory(website_id=s.id)
        for slot in active:
            if slot.active_keyword_hash is not None or slot.reservation_status == "used":
                inv.register_blocked(slot.keyword, "Reserved slot")
        return inv

    category_research_calls = 0

    def research_fn(**_kwargs: Any) -> tuple[list[LocalAiKeywordCandidate], str | None]:
        nonlocal category_research_calls
        category_research_calls += 1
        return ([], None)

    svc, repo = _make_weekly_service({1: site}, cats, inv_factory, research_fn)
    prepared = [
        _make_candidate(10, "baccarat shoe cutting rules"),
        _make_candidate(11, "slot volatility rating"),
    ]
    prepared[0]._research_provider = "openrouter"
    prepared[1]._research_provider = "localai"
    svc._prepare_planned_candidates = lambda **_kw: prepared  # type: ignore[method-assign]
    repo.settings_rows[1] = BlogGenerationSettings(
        posts=2, frequency="weekly", publication_time=time(9),
    )

    week = svc.generate_week(1, monday)
    assert week.planned_article_count == 2
    assert week.shortage_count == 0
    # Consumed both queued planned keywords without even needing live category research
    assert category_research_calls == 0
    assert site.planned_keyword_bank == []
    assert {
        row.primary_keyword: row.research_audit["research_provider"] for row in week.articles
    } == {
        "baccarat shoe cutting rules": "openrouter",
        "slot volatility rating": "localai",
    }
    assert {row.primary_keyword for row in week.articles} == {
        "baccarat shoe cutting rules",
        "slot volatility rating",
    }
    assert {row.category_name for row in week.articles} == {"Casino", "Slots"}


def test_automation_planned_keywords_generate_registered() -> None:
    from app.services.automation import AI_KINDS, REPLAY_SAFE
    from app.services.automation_handlers import HANDLER_CATALOG

    assert "planned_keywords_generate" in HANDLER_CATALOG
    assert "planned_keywords_generate" in AI_KINDS
    assert "planned_keywords_generate" in REPLAY_SAFE
