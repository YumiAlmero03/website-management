from types import SimpleNamespace

from app.services.seo.analysis import (
    build_keyword_opportunities,
    classify_search_intent,
    detect_keyword_competition,
    normalize_keyword,
)


def test_keyword_normalization_and_intent_are_deterministic() -> None:
    assert normalize_keyword("  HOW-To: Café! ") == "how to café"
    assert classify_search_intent("best running shoes") == "commercial"
    assert classify_search_intent("unusual phrase") == "unknown"


def test_opportunities_aggregate_metrics_and_exclude_approved_keywords() -> None:
    rows = [
        SimpleNamespace(
            query="Best trail shoes",
            clicks=1,
            impressions=60,
            average_position=12,
            page_url="https://example.test/trail",
        ),
        SimpleNamespace(
            query=" BEST TRAIL SHOES ",
            clicks=0,
            impressions=40,
            average_position=10,
            page_url="https://example.test/trail",
        ),
        SimpleNamespace(
            query="Approved query",
            clicks=1,
            impressions=50,
            average_position=12,
            page_url="https://example.test/approved",
        ),
    ]

    opportunities = build_keyword_opportunities(rows, {"approved query"}, minimum_impressions=20)

    assert {item["keyword"] for item in opportunities} == {
        "Best trail shoes",
        "Approved query",
    }
    result = next(item for item in opportunities if item["keyword"] == "Best trail shoes")
    assert result["evidence"]["clicks"] == 1
    assert result["evidence"]["impressions"] == 100
    assert result["evidence"]["average_position"] == 11.2
    assert result["target_url"] == "https://example.test/trail"
    assert {"low_ctr", "near_page_one", "unmapped_query"} <= set(result["opportunity_types"])
    approved_result = next(item for item in opportunities if item["keyword"] == "Approved query")
    assert "unmapped_query" not in approved_result["opportunity_types"]


def test_content_opportunities_use_only_existing_site_evidence() -> None:
    from app.services.seo.analysis import build_content_opportunities

    approved = SimpleNamespace(
        id=1,
        is_excluded=False,
        url="https://example.test/trail",
        extraction_status="extracted",
        meta_description="",
        title="Trail Guide",
    )
    unmapped = SimpleNamespace(
        id=2,
        is_excluded=False,
        url="https://example.test/bear",
        extraction_status="extracted",
        meta_description="",
        title="Bear Safety",
    )
    mapping = SimpleNamespace(focus_keyphrase="trail guide", secondary_keywords_json=["camp kit"])
    results = build_content_opportunities(
        ["camp kit", "camping stove"], [(approved, mapping, None)], [approved, unmapped]
    )
    assert {(item["keyword"], item["opportunity_type"]) for item in results} == {
        ("trail guide", "improve_existing_page"),
        ("Bear Safety", "review_keyword_mapping"),
        ("camping stove", "unassigned_keyword"),
    }
    assert all("impressions" not in item["evidence"] for item in results)


def test_cannibalization_matches_the_same_primary_keyword_on_distinct_pages() -> None:
    guide = "https://example.test/guide"
    offer = "https://example.test/offer"
    results = detect_keyword_competition(
        [
            {
                "url": guide,
                "title": "A Guide to Casino Slots",
                "focus_keyphrase": "Casino slot games",
            },
            {
                "url": offer,
                "title": "Casino Slots to Play",
                "focus_keyphrase": "  CASINO   SLOT GAMES  ",
            },
        ],
        [],
    )
    assert len(results) == 1
    overlap = results[0]
    assert overlap["keyword"] == "Casino slot games"
    assert overlap["similarity"] == 100
    assert overlap["recommended_target_url"] is None
    assert overlap["search_console_evidence"] == []
    assert {item["url"] for item in overlap["competing_urls"]} == {guide, offer}
    assert {item["mapping_role"] for item in overlap["competing_urls"]} == {"primary"}
    assert overlap["status"] == "possible_competition"


def test_cannibalization_ignores_similar_phrases_secondary_terms_and_query_overlap() -> None:
    guide = "https://example.test/guide"
    offer = "https://example.test/offer"
    sport = "https://example.test/sports"
    results = detect_keyword_competition(
        [
            {"url": guide, "focus_keyphrase": "Casino slot games"},
            {"url": guide, "focus_keyphrase": "casino SLOT games"},
            {"url": offer, "focus_keyphrase": "Casino slots games"},
            {"url": f"{offer}/terms", "focus_keyphrase": "Casino slot games!"},
            {"url": f"{offer}/online", "focus_keyphrase": "Online slot games"},
            {
                "url": sport,
                "focus_keyphrase": "Sports betting games at SG77 online casino",
                "secondary_keywords": ["online slot games", "casino slot games"],
            },
        ],
        [
            SimpleNamespace(query="casino slot games", page_url=guide, impressions=9, clicks=2),
            SimpleNamespace(query="CASINO SLOT GAMES", page_url=sport, impressions=8, clicks=0),
        ],
    )

    assert results == []


def test_search_console_evidence_applies_only_to_exact_duplicate_primary_groups() -> None:
    guide = "https://example.test/guide"
    offer = "https://example.test/offer"
    other = "https://example.test/other"
    results = detect_keyword_competition(
        [
            {"url": guide, "focus_keyphrase": "Casino slot games"},
            {"url": offer, "focus_keyphrase": "Casino slot games"},
        ],
        [
            SimpleNamespace(query="casino slot games", page_url=guide, impressions=9, clicks=2),
            SimpleNamespace(query="CASINO SLOT GAMES", page_url=guide, impressions=2, clicks=1),
            SimpleNamespace(query="casino slot games", page_url=offer, impressions=8, clicks=0),
            SimpleNamespace(query="casino slot games", page_url=other, impressions=50, clicks=9),
            SimpleNamespace(query="online slot games", page_url=offer, impressions=40, clicks=8),
        ],
    )

    assert len(results) == 1
    assert results[0]["recommended_target_url"] == guide
    assert results[0]["search_console_evidence"] == [
        {"url": guide, "query": "Casino slot games", "impressions": 11, "clicks": 3},
        {"url": offer, "query": "Casino slot games", "impressions": 8, "clicks": 0},
    ]
