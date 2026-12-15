from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.exceptions import ConflictError
from app.services.editorial.editorial_service import (
    MAX_EDITORIAL_BACKLINKS_PER_WEBSITE_MEDIUM,
    EditorialService,
)
from app.services.editorial.random_post_copy import (
    build_medium_brand_keyphrase_and_title,
    resolve_medium_brand_keyphrase,
)


def _site(site_id: int = 1, name: str = "Jade SportsBet PH", domain: str = "jadesportsbet.online"):
    return SimpleNamespace(
        id=site_id,
        name=name,
        brand_name=name,
        domain=domain,
        status="active",
        primary_language="en",
        target_country="PH",
        target_audience="Sports readers",
        tone="Friendly",
        writing_guidelines="",
        restricted_keywords=[],
        keyword_bank=["sports betting ph"],
        planned_keyword_bank=["planned website keyword"],
    )


def _medium(medium_id: int, account_name: str, platform_key: str = "telegraph"):
    return SimpleNamespace(
        id=medium_id,
        account_name=account_name,
        platform_key=platform_key,
        platform_name="Telegraph" if platform_key == "telegraph" else "WordPress.com",
        category="editorial",
        is_active=True,
        is_archived=False,
        ai_instructions=None,
        notes=None,
        website_allocations=[],
    )


def _approved_page(
    content_id: int,
    *,
    website_id: int = 1,
    url: str,
    title: str,
    focus_keyphrase: str,
    content_type: str = "page",
):
    content = SimpleNamespace(
        id=content_id,
        website_id=website_id,
        url=url,
        canonical_url=url,
        title=title,
        content_type=content_type,
        content_hash=f"hash-{content_id}",
        is_excluded=False,
        meta_description="",
        optimized_context="",
        extracted_content="",
    )
    mapping = SimpleNamespace(
        website_content_id=content_id,
        focus_keyphrase=focus_keyphrase,
        secondary_keywords_json=[f"{focus_keyphrase} tip"],
        anchor_text_variations_json=[focus_keyphrase],
        approval_status="approved",
    )
    approval = SimpleNamespace(
        website_content_id=content_id,
        status="approved",
        submitted_content_hash=f"hash-{content_id}",
        exclude_from_backlinks=False,
    )
    return content, mapping, approval


class _MemoryWebsiteRepo:
    def __init__(self, sites: list[Any]) -> None:
        self.sites = {s.id: s for s in sites}

    def get_by_id(self, website_id: int) -> Any:
        return self.sites.get(website_id)


class _MemoryContentRepo:
    def __init__(self, entries: list[tuple[Any, Any, Any]]) -> None:
        self.by_id = {c.id: c for c, _, _ in entries}

    def get_by_id(self, content_id: int) -> Any:
        return self.by_id.get(content_id)


class _MemoryKeywordRepo:
    def __init__(self, entries: list[tuple[Any, Any, Any]]) -> None:
        self.entries = entries
        self.approvals = {c.id: a for c, _, a in entries}
        self.mappings = {c.id: m for c, m, _ in entries}

    def list_approved_keyword_entries(self, *, website_id: int, **_kwargs: Any):
        filtered = [e for e in self.entries if e[0].website_id == website_id]
        return filtered, len(filtered)

    def get_approval_by_content_id(self, content_id: int) -> Any:
        return self.approvals.get(content_id)

    def get_keyword_by_content_id(self, content_id: int) -> Any:
        return self.mappings.get(content_id)


class _MemoryEditorialRepo:
    def __init__(self, topics: list[Any] | None = None) -> None:
        self.topics: list[Any] = list(topics or [])
        self._next_id = max((getattr(t, "id", 0) for t in self.topics), default=0) + 1

    def get_settings(self, _website_id: int) -> Any:
        return None

    def list_topics(self, website_id: int, **_kwargs: Any) -> list[Any]:
        return [t for t in self.topics if t.website_id == website_id]

    def get_topic_by_hash(self, website_id: int, topic_hash: str) -> Any:
        return next(
            (
                t
                for t in self.topics
                if t.website_id == website_id and getattr(t, "topic_hash", None) == topic_hash
            ),
            None,
        )

    def create_topic(self, values: dict[str, Any]) -> Any:
        row = SimpleNamespace(id=self._next_id, **values)
        self._next_id += 1
        self.topics.append(row)
        return row

    def create_plan_with_topics(self, plan_data: dict[str, Any], topic_rows: list[dict[str, Any]]):
        plan = SimpleNamespace(id=1, **plan_data)
        created = []
        for row in topic_rows:
            created.append(self.create_topic(row))
        return plan, created

    def list_opportunities(self, _website_id: int, **_kwargs: Any) -> list[Any]:
        return []

    def medium_sources(self, _website_id: int, _medium_id: int, _source_id: int | None = None):
        return []


class _MemoryMediumService:
    def __init__(self, mediums: list[Any]) -> None:
        self.db = None
        self.repo = SimpleNamespace(reservations_for_window=lambda *_args, **_kw: [])
        self.by_id = {m.id: m for m in mediums}
        self._res_id = 100

    def validate_assignment(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    def get_medium(self, medium_id: int) -> Any:
        return self.by_id[medium_id]

    def reserve(self, *_args: Any, **_kwargs: Any) -> Any:
        self._res_id += 1
        return SimpleNamespace(id=self._res_id)


def _make_service(
    sites: list[Any],
    mediums: list[Any],
    entries: list[tuple[Any, Any, Any]],
    topics: list[Any] | None = None,
) -> tuple[EditorialService, _MemoryEditorialRepo]:
    ed_repo = _MemoryEditorialRepo(topics)
    svc = EditorialService(
        settings=SimpleNamespace(app_encryption_key="k"),  # type: ignore[arg-type]
        website_repo=_MemoryWebsiteRepo(sites),  # type: ignore[arg-type]
        content_repo=_MemoryContentRepo(entries),  # type: ignore[arg-type]
        keyword_repo=_MemoryKeywordRepo(entries),  # type: ignore[arg-type]
        editorial_repo=ed_repo,  # type: ignore[arg-type]
        fetcher=SimpleNamespace(),  # type: ignore[arg-type]
        medium_service=_MemoryMediumService(mediums),  # type: ignore[arg-type]
        ai_repo=SimpleNamespace(list_providers=lambda: []),  # type: ignore[arg-type]
    )
    return svc, ed_repo


def test_weekly_editorial_planner_caps_backlinks_at_three_per_website_medium() -> None:
    site1 = _site(1, "Jade SportsBet PH", "jadesportsbet.online")
    site2 = _site(2, "Metro Hoops PH", "metrohoops.ph")
    telegraph = _medium(2, "Raze Telegraph", "telegraph")
    wpcom = _medium(3, "Curiouspad", "wordpress_com")

    entries = [
        _approved_page(
            1,
            website_id=1,
            url="https://jadesportsbet.online/",
            title="Home",
            focus_keyphrase="Jade SportsBet PH",
            content_type="homepage",
        ),
        _approved_page(
            2,
            website_id=1,
            url="https://jadesportsbet.online/app",
            title="Mobile App",
            focus_keyphrase="Jade SportsBet app",
        ),
        _approved_page(
            3,
            website_id=1,
            url="https://jadesportsbet.online/promos",
            title="Promos",
            focus_keyphrase="Jade SportsBet promos",
        ),
        _approved_page(
            4,
            website_id=1,
            url="https://jadesportsbet.online/payments",
            title="Payments",
            focus_keyphrase="Jade SportsBet payments",
        ),
        _approved_page(
            5,
            website_id=1,
            url="https://jadesportsbet.online/support",
            title="Support",
            focus_keyphrase="Jade SportsBet support",
        ),
        _approved_page(
            6,
            website_id=2,
            url="https://metrohoops.ph/",
            title="Metro Hoops",
            focus_keyphrase="Metro Hoops PH",
            content_type="homepage",
        ),
        _approved_page(
            7,
            website_id=2,
            url="https://metrohoops.ph/news",
            title="News",
            focus_keyphrase="Metro Hoops News",
        ),
        _approved_page(
            8,
            website_id=2,
            url="https://metrohoops.ph/app",
            title="App",
            focus_keyphrase="Metro Hoops App",
        ),
        _approved_page(
            9,
            website_id=2,
            url="https://metrohoops.ph/schedule",
            title="Schedule",
            focus_keyphrase="Metro Hoops Schedule",
        ),
    ]

    svc, ed_repo = _make_service([site1, site2], [telegraph, wpcom], entries)
    start = datetime.now(UTC).replace(tzinfo=None) + timedelta(days=1)
    end = start + timedelta(days=6)
    slots = [(start + timedelta(days=i), 0) for i in range(6)]
    settings_map = {1: svc._settings_dict(1), 2: svc._settings_dict(2)}
    skipped: list[str] = []

    # 6 slots available for site1 on telegraph, but cap MUST stop at 3 (no 4th backlink!)
    created = svc._plan_weekly_editorial_medium(
        medium=telegraph,
        post_type="backlink_post",
        sites=[site1],
        slots=slots,
        start=start,
        end=end,
        begin=start,
        week_tag="2026-W51",
        settings_map=settings_map,
        approved_map={},
        user_id=1,
        skipped_reasons=skipped,
        occupied=set(),
    )
    assert created == MAX_EDITORIAL_BACKLINKS_PER_WEBSITE_MEDIUM == 3
    site1_telegraph = [t for t in ed_repo.topics if t.website_id == 1 and t.medium_id == 2]
    assert len(site1_telegraph) == 3

    # Running another week for site1 on telegraph must create 0 (never a 4th) and explain why
    skipped2: list[str] = []
    created_again = svc._plan_weekly_editorial_medium(
        medium=telegraph,
        post_type="backlink_post",
        sites=[site1],
        slots=[(start + timedelta(days=7 + i), 0) for i in range(4)],
        start=start + timedelta(days=7),
        end=start + timedelta(days=13),
        begin=start + timedelta(days=7),
        week_tag="2026-W52",
        settings_map=settings_map,
        approved_map={},
        user_id=1,
        skipped_reasons=skipped2,
        occupied=set(),
    )
    assert created_again == 0
    assert any("maximum of 3 backlinks" in reason for reason in skipped2)

    # Site1 on a DIFFERENT editorial medium (WordPress.com) still gets up to 3 backlinks
    created_wp = svc._plan_weekly_editorial_medium(
        medium=wpcom,
        post_type="backlink_post",
        sites=[site1],
        slots=[(start + timedelta(days=i), 1) for i in range(5)],
        start=start,
        end=end,
        begin=start,
        week_tag="2026-W51",
        settings_map=settings_map,
        approved_map={},
        user_id=1,
        skipped_reasons=[],
        occupied=set(),
    )
    assert created_wp == 3

    # Site2 on telegraph also still gets up to 3 backlinks (independent per website)
    created_site2 = svc._plan_weekly_editorial_medium(
        medium=telegraph,
        post_type="backlink_post",
        sites=[site2],
        slots=[(start + timedelta(days=i), 2) for i in range(5)],
        start=start,
        end=end,
        begin=start,
        week_tag="2026-W51",
        settings_map=settings_map,
        approved_map={},
        user_id=1,
        skipped_reasons=[],
        occupied=set(),
    )
    assert created_site2 == 3


def test_editorial_backlinks_use_brand_oriented_keyphrases_not_website_page_keywords() -> None:
    site = _site(1, "Jade SportsBet PH", "jadesportsbet.online")
    telegraph = _medium(2, "Raze Telegraph", "telegraph")
    entries = [
        _approved_page(
            1,
            website_id=1,
            url="https://jadesportsbet.online/",
            title="Jade SportsBet PH Official",
            focus_keyphrase="Jade SportsBet PH",
            content_type="homepage",
        ),
        _approved_page(
            2,
            website_id=1,
            url="https://jadesportsbet.online/about-us",
            title="About Us",
            focus_keyphrase="About Jade SportsBet PH",
        ),
        _approved_page(
            3,
            website_id=1,
            url="https://jadesportsbet.online/app",
            title="Download App",
            focus_keyphrase="Jade SportsBet app",
        ),
    ]
    svc, _ = _make_service([site], [telegraph], entries)
    candidates = svc._build_backlink_candidates(1, site, telegraph, limit=3)

    assert len(candidates) == 3
    keyphrases = [c["focus_keyphrase"] for c in candidates]
    # All 3 keyphrases must be distinct, brand-oriented, and NOT equal to the raw website page KWs
    assert len({k.lower() for k in keyphrases}) == 3
    page_kws = {"jade sportsbet ph", "about jade sportsbet ph", "jade sportsbet app"}
    assert all(k.lower() not in page_kws for k in keyphrases)
    assert all("jade sportsbet ph" in k.lower() for k in keyphrases)
    assert any("application" in k.lower() for k in keyphrases)
    assert any("what is new to" in k.lower() for k in keyphrases)
    # Anchor text and target URL remain intact for backlinking
    assert candidates[0]["target_url"] == "https://jadesportsbet.online/"
    assert candidates[0]["brief_json"]["approved_anchor_text"] == ["Jade SportsBet PH"]


def test_create_topic_enforces_three_backlink_cap_and_preserves_brand_keyphrase() -> None:
    site = _site(1, "Jade SportsBet PH", "jadesportsbet.online")
    telegraph = _medium(2, "Raze Telegraph", "telegraph")
    entries = [
        _approved_page(
            i,
            website_id=1,
            url=f"https://jadesportsbet.online/p{i}",
            title=f"Page {i}",
            focus_keyphrase=f"page keyword {i}",
        )
        for i in range(1, 5)
    ]
    existing_topics = [
        SimpleNamespace(
            id=i,
            website_id=1,
            medium_id=2,
            post_type="backlink_post",
            status="planned",
            title=f"Existing {i}",
            focus_keyphrase=f"Jade SportsBet PH topic {i}",
            target_content_id=i,
            target_url=f"https://jadesportsbet.online/p{i}",
            target_platform="telegraph",
            topic_hash=f"h-{i}",
        )
        for i in range(1, 4)
    ]

    # When 3 backlinks already exist on medium 2, creating a 4th raises ConflictError
    svc, _ = _make_service([site], [telegraph], entries, topics=existing_topics)
    future = datetime.now(UTC) + timedelta(days=2)
    with pytest.raises(ConflictError, match="Maximum 3 backlinks"):
        svc.create_topic(
            1,
            {
                "title": "Fourth backlink attempt",
                "focus_keyphrase": "what is new to Jade SportsBet PH",
                "medium_id": 2,
                "post_type": "backlink_post",
                "target_content_id": 4,
                "target_publish_at": future,
                "status": "planned",
            },
            user_id=1,
        )

    # When < 3 exist, custom brand keyphrase is preserved instead of overwritten by page keyword
    svc_open, _ = _make_service([site], [telegraph], entries, topics=existing_topics[:1])
    created = svc_open.create_topic(
        1,
        {
            "title": "What Is New to Jade SportsBet PH This Month",
            "focus_keyphrase": "what is new to Jade SportsBet PH",
            "medium_id": 2,
            "post_type": "backlink_post",
            "target_content_id": 2,
            "target_publish_at": future,
            "status": "planned",
        },
        user_id=1,
    )
    assert created.focus_keyphrase == "what is new to Jade SportsBet PH"
    assert created.target_url == "https://jadesportsbet.online/p2"


def test_brand_keyphrase_helper_guards_against_copying_website_keyword() -> None:
    site = _site(1, "Jade SportsBet PH")
    kp1, title1, sec1 = build_medium_brand_keyphrase_and_title(
        site, page_focus_keyphrase="Jade SportsBet PH"
    )
    assert kp1 == "Jade SportsBet PH application"
    assert "Jade SportsBet PH" in title1
    assert len(sec1) == 2

    # Rejects AI echoing the website page's raw focus keyphrase
    resolved = resolve_medium_brand_keyphrase(
        "Jade SportsBet PH",
        brand="Jade SportsBet PH",
        fallback_keyphrase="what is new to Jade SportsBet PH",
        page_focus_keyphrase="Jade SportsBet PH",
    )
    assert resolved == "what is new to Jade SportsBet PH"

    # Accepts valid distinct brand-oriented AI keyphrase
    accepted = resolve_medium_brand_keyphrase(
        "what is new to Jade SportsBet PH in 2026",
        brand="Jade SportsBet PH",
        fallback_keyphrase="Jade SportsBet PH application",
        page_focus_keyphrase="Jade SportsBet PH",
    )
    assert accepted == "what is new to Jade SportsBet PH in 2026"
