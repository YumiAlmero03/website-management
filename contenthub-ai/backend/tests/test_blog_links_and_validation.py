from __future__ import annotations

import json
from collections.abc import Iterator
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.models.website import Website
from app.repositories.blog_link_repo import BlogLinkRecord
from app.services.ai.localai import LocalAiProvider
from app.services.ai.provider import ProviderGenerationResult
from app.services.editorial.blog_links import BlogLink, BlogLinkReviewError, BlogLinkService
from app.services.editorial.blog_validation import validate_blog_article, validate_blog_titles


def _records() -> list[BlogLinkRecord]:
    def row(
        content_id: int, page_type: str, path: str, title: str, anchor: str | None = None
    ) -> BlogLinkRecord:
        url = f"https://www.climbing.test{path}"
        return BlogLinkRecord(
            content_id,
            url,
            url,
            page_type,
            title,
            title,
            ["lead climbing"],
            None,
            None,
            [anchor] if anchor else None,
        )

    return [
        row(1, "homepage", "/", "Climbing Lab"),
        row(2, "page", "/lessons/", "Lead climbing lessons", "guided climbing lessons"),
        row(3, "game_page", "/simulator/", "Lead climbing simulator"),
        row(4, "blog_post", "/belaying/", "Lead climbing belay practice"),
        row(5, "blog_post", "/rope-care/(indoor)", "Indoor rope care for lead climbing"),
        row(6, "blog_post", "/new/", "Lead climbing for beginners"),
        row(7, "blog_post", "/other-slug/", "Lead climbing: for beginners"),
        row(8, "page", "/", "Duplicate homepage"),
    ]


class _Links:
    def __init__(self) -> None:
        self.rows = _records()

    def candidates(self, website_id: int) -> Iterator[BlogLinkRecord]:
        assert website_id == 7
        return iter(self.rows)

    def has_homepage_record(self, website_id: int) -> bool:
        return True

    def verified_homepage_url(self, website_id: int) -> str | None:
        return None


class _AiRepo:
    def __init__(self) -> None:
        self.cache = {}
        self.hits = 0

    def list_providers(self) -> list[SimpleNamespace]:
        return [
            SimpleNamespace(
                id=8,
                provider_type="localai",
                is_active=True,
                generation_enabled=True,
                is_default=True,
                last_test_status="connected",
                encrypted_api_key=None,
                base_url="http://127.0.0.1:8081/v1",
                selected_model="localai",
                request_timeout_seconds=45,
                response_caching_enabled=True,
            )
        ]

    def get_cache_entry(self, key: str) -> SimpleNamespace | None:
        return self.cache.get(key)

    def upsert_cache_entry(self, data: dict) -> SimpleNamespace:
        row = SimpleNamespace(id=9, **data)
        self.cache[data["cache_key_hash"]] = row
        return row

    def record_cache_hit(self, cache_id: int) -> None:
        assert cache_id == 9
        self.hits += 1


class _LocalAI(LocalAiProvider):
    def __init__(self, selection: list[int]) -> None:
        self.selection = selection
        self.calls = 0
        self.prompt: dict = {}

    def evaluate_blog_context(self, **kwargs: str) -> ProviderGenerationResult:
        self.calls += 1
        self.prompt = json.loads(kwargs["user_prompt"])
        raw = json.dumps(
            {
                "selections": [
                    {
                        "content_id": item,
                        "anchor_text": "guided climbing lessons"
                        if item == 2
                        else "climbing practice",
                        "placement": "Practice section",
                        "relevance_reason": "Helps readers practice lead climbing techniques.",
                    }
                    for item in self.selection
                ]
            }
        )
        return ProviderGenerationResult(
            raw_text=raw,
            model_name="localai",
            latency_ms=1,
            measured_input_tokens=500,
            measured_output_tokens=150,
        )


def _selection_args() -> dict:
    return {
        "title": "Lead climbing for beginners",
        "primary_keyword": "lead climbing",
        "supporting_keywords": ["belay practice"],
        "search_intent": "informational",
    }


def _site() -> Website:
    return Website(id=7, name="Climbing Lab", domain="climbing.test", brand_name="Climbing Lab")


def test_auto_links_send_ids_and_reuse_cached_relevance() -> None:
    ai = _AiRepo()
    localai = _LocalAI([2, 4])
    service = BlogLinkService(None, Settings(), ai, localai, link_repo=_Links())
    site = _site()
    selected = service.select(site, **_selection_args())
    assert [link.content_id for link in selected] == [1, 2, 4]
    assert selected[0].url == "https://www.climbing.test/"
    assert selected[1].url == "https://www.climbing.test/lessons/"
    assert selected[1].anchor_text == "guided climbing lessons"
    assert localai.prompt["search_intent"] == "informational"
    assert {candidate["content_id"] for candidate in localai.prompt["candidates"]} == {2, 3, 4, 5}
    assert all("url" not in candidate for candidate in localai.prompt["candidates"])
    assert service.select(site, **_selection_args()) == selected
    assert (localai.calls, ai.hits) == (1, 1)


def test_link_review_rejects_invented_ids_and_allows_manual_replacements() -> None:
    localai = _LocalAI([2, 999])
    service = BlogLinkService(
        None, Settings(localai_enabled=False, openrouter_enabled=False), _AiRepo(),
        localai, link_repo=_Links()
    )
    site = _site()
    with pytest.raises(BlogLinkReviewError, match="could not verify"):
        service.select(site, **_selection_args())
    with pytest.raises(BlogLinkReviewError, match="distinct eligible"):
        service.select(site, **_selection_args(), manual_content_ids=[2, 2])
    localai.selection = [2]
    selected = service.select(site, **_selection_args(), manual_content_ids=[2, 3])
    assert selected[1].anchor_text == "guided climbing lessons"
    assert selected[2].relevance_reason.startswith("Administrator selected this replacement")
    assert {candidate["content_id"] for candidate in localai.prompt["candidates"]} == {2, 3}
    assert localai.calls == 2


def test_link_review_reports_shortfalls_before_model_requests() -> None:
    links = _Links()
    links.rows = []
    localai = _LocalAI([2])
    service = BlogLinkService(None, Settings(), _AiRepo(), localai, link_repo=links)

    with pytest.raises(BlogLinkReviewError) as error:
        service.select(_site(), **_selection_args())
    assert len(error.value.issues) == 2
    assert localai.calls == 0


def test_blog_planner_accepts_two_to_three_internal_links_and_prioritizes_homepage() -> None:
    localai = _LocalAI([2, 4])
    service = BlogLinkService(None, Settings(), _AiRepo(), localai, link_repo=_Links())
    selected_three = service.select(_site(), **_selection_args())
    assert [link.content_id for link in selected_three] == [1, 2, 4]

    three_link_article = """
Lead climbing takes practice. Read [Climbing Lab](https://www.climbing.test/) before you start.

## Plan your route

Use [guided climbing lessons](https://www.climbing.test/lessons/) to build skills.

### Rehearse the moves

Work on [belay practice](https://www.climbing.test/belaying/) with a trained partner.

## Conclusion

Follow [climbing safety guidance](https://guide.test/safety) during practice.
"""
    assert _validate(
        three_link_article, approved_links=selected_three, legacy_internal_links=False,
    ) == []

    two_link_article = three_link_article.replace(
        "[belay practice](https://www.climbing.test/belaying/)", "belay practice"
    )
    assert _validate(
        two_link_article, approved_links=selected_three[:2], legacy_internal_links=False,
    ) == []
    localai.selection = [2]
    one_candidate_links = BlogLinkService(
        None, Settings(), _AiRepo(), localai, link_repo=_Links(),
    )
    assert [item.content_id for item in one_candidate_links.select(
        _site(), **_selection_args(), manual_content_ids=[2],
    )] == [1, 2]
    assert any(
        "2 to 3 distinct internal" in issue
        for issue in _validate(
            _ARTICLE, approved_links=selected_three, legacy_internal_links=False,
        )
    )
    page_link = "[guided climbing lessons](https://www.climbing.test/lessons/)"
    bad_order = three_link_article.replace(
        f"Use {page_link}", "Use guided climbing lessons"
    ).replace("Read [Climbing Lab]", f"Read {page_link} and [Climbing Lab]")
    assert any("homepage as the first" in issue for issue in _validate(
        bad_order, approved_links=selected_three, legacy_internal_links=False,
    ))
    repeated_anchor = three_link_article.replace("[guided climbing lessons]", "[CLIMBING   LAB]")
    assert any("different anchor text" in issue for issue in _validate(
        repeated_anchor, approved_links=selected_three, legacy_internal_links=False,
    ))


_ARTICLE = """
Lead climbing takes practice. Read [Climbing Lab](https://www.climbing.test/) before you start.

## Plan your route

Use [guided climbing lessons](https://www.climbing.test/lessons/) to build skills.

### Rehearse the moves

Try a [climbing simulator](https://www.climbing.test/simulator/) before you leave the ground.
Work on [belay practice](https://www.climbing.test/belaying/) with a trained partner.

## Conclusion

Keep your [indoor rope clean](https://www.climbing.test/rope-care/(indoor)).
Follow [climbing safety guidance](https://guide.test/safety) during practice.
"""


def _validate(article: str, **kwargs: object) -> list[str]:
    options = {
        "seo_title": "Lead climbing for beginners",
        "blog_title": "Lead climbing for beginners",
        "primary_keyword": "lead climbing",
        "supporting_keywords": ["belay practice"],
        "website_domain": "climbing.test",
        "approved_links": [
            BlogLink(row.content_id, row.url, row.content_type, row.title, row.title, "", "")
            for row in _records()[:5]
        ],
        "ending_section": "Conclusion",
        "legacy_internal_links": True,
        "verified_reference_urls": ["https://guide.test/safety"],
    }
    return validate_blog_article(markdown=article, **(options | kwargs))


def test_valid_blog_counts_only_five_link_targets_and_keeps_external_citation() -> None:
    assert _validate(_ARTICLE) == []


def test_validator_accepts_the_final_thoughts_api_value() -> None:
    article = _ARTICLE.replace("## Conclusion", "## Final Thoughts")
    assert _validate(article, ending_section="final_thoughts") == []


def test_validation_details_wrong_titles_malformed_links_repetition_and_ending() -> None:
    invalid = (
        _ARTICLE.replace("Lead climbing takes practice.", "**Lead climbing** takes practice.")
        .replace("before you start.", "before you start lead climbing.")
        .replace("[climbing simulator](https://www.climbing.test/simulator/)", "[here](/simulator)")
        .replace("https://guide.test/safety", "https://guide.test/fabricated")
        .replace("## Conclusion", "## FAQs")
        .rstrip(".\n")
    )
    issues = _validate(invalid, seo_title="The lead climbing guide", incomplete=True)
    assert any("complete primary keyword" in issue for issue in issues)
    assert any("provider returned an incomplete response" in issue for issue in issues)
    assert any("bold formatting" in issue for issue in issues)
    assert any("primary keyword exactly once" in issue for issue in issues)
    assert any("repeats in text block" in issue for issue in issues)
    assert any("descriptive anchor text" in issue for issue in issues)
    assert any("not a valid absolute" in issue for issue in issues)
    assert any("verified reference" in issue for issue in issues)
    assert any("Include all 5 selected approved internal links" in issue for issue in issues)
    assert any("The ending is FAQs" in issue for issue in issues)
    assert any("does not end with a complete sentence" in issue for issue in issues)


def test_title_checks_require_full_phrase_and_a_sixty_character_limit() -> None:
    issues = validate_blog_titles(
        seo_title="Lead climbings " + "a" * 60,
        blog_title="Lead climbingwall tips",
        primary_keyword="Lead climbing",
    )
    assert len(issues) == 3
