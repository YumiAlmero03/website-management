from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from collections import defaultdict
from typing import Any

from rapidfuzz import fuzz

from app.repositories.keyword_approval_repo import normalize_keyphrase


def normalize_keyword(value: str | None) -> str:
    if not value:
        return ""
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return " ".join(re.findall(r"[\w]+", normalized, flags=re.UNICODE))


def keyword_hash(value: str) -> str:
    return hashlib.sha256(normalize_keyword(value).encode("utf-8")).hexdigest()


def classify_search_intent(keyword: str) -> str:
    tokens = set(normalize_keyword(keyword).split())
    if tokens & {"buy", "price", "pricing", "order", "purchase", "discount"}:
        return "transactional"
    if tokens & {"best", "review", "compare", "vs", "versus", "alternative"}:
        return "commercial"
    if tokens & {"login", "official", "website", "support", "download"}:
        return "navigational"
    if tokens & {"how", "what", "why", "when", "guide", "meaning", "tutorial"}:
        return "informational"
    return "unknown"


def build_keyword_opportunities(
    metrics: list[Any],
    approved_keywords: set[str],
    *,
    minimum_impressions: int = 20,
) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for row in metrics:
        query = str(getattr(row, "query", None) or "").strip()
        normalized = normalize_keyword(query)
        if not normalized:
            continue
        item = grouped.setdefault(
            normalized,
            {
                "keyword": query,
                "clicks": 0,
                "impressions": 0,
                "position_weight": 0.0,
                "position_impressions": 0,
                "pages": defaultdict(lambda: {"clicks": 0, "impressions": 0}),
            },
        )
        clicks = max(0, int(getattr(row, "clicks", 0) or 0))
        impressions = max(0, int(getattr(row, "impressions", 0) or 0))
        position = max(0.0, float(getattr(row, "average_position", 0.0) or 0.0))
        item["clicks"] += clicks
        item["impressions"] += impressions
        item["position_weight"] += position * impressions
        item["position_impressions"] += impressions
        page = str(getattr(row, "page_url", None) or "").strip()
        if page:
            item["pages"][page]["clicks"] += clicks
            item["pages"][page]["impressions"] += impressions

    opportunities: list[dict[str, Any]] = []
    approved = {normalize_keyword(item) for item in approved_keywords}
    for normalized, item in grouped.items():
        impressions = item["impressions"]
        if impressions < minimum_impressions:
            continue
        clicks = item["clicks"]
        ctr = clicks / impressions if impressions else 0.0
        position = (
            item["position_weight"] / item["position_impressions"]
            if item["position_impressions"]
            else 0.0
        )
        pages = item["pages"]
        target_url = (
            max(pages, key=lambda page: (pages[page]["clicks"], pages[page]["impressions"]))
            if pages
            else None
        )
        reasons: list[str] = []
        opportunity_types: list[str] = []
        if impressions >= minimum_impressions and ctr < 0.02:
            opportunity_types.append("low_ctr")
            reasons.append(
                f"{impressions} Search Console impressions produced a {ctr:.1%} click-through rate."
            )
        if 8 <= position <= 20:
            opportunity_types.append("near_page_one")
            reasons.append(f"Average Search Console position is {position:.1f}.")
        if normalized not in approved:
            opportunity_types.append("unmapped_query")
            reasons.append("No approved focus or secondary keyword mapping matches this query.")
        if not opportunity_types:
            continue
        recommendations = {
            "low_ctr": "Review the title and description of the strongest matching page.",
            "near_page_one": "Review on-page coverage and relevant internal links.",
            "unmapped_query": "Review the existing page or plan a topic for this query.",
        }

        score = min(
            100.0,
            round(
                min(35.0, math.log1p(impressions) * 4)
                + (25.0 if "low_ctr" in opportunity_types else 0.0)
                + (25.0 if "near_page_one" in opportunity_types else 0.0)
                + (15.0 if "unmapped_query" in opportunity_types else 0.0),
                2,
            ),
        )
        opportunities.append(
            {
                "keyword": item["keyword"],
                "keyword_hash": keyword_hash(item["keyword"]),
                "opportunity_type": opportunity_types[0],
                "opportunity_types": opportunity_types,
                "target_url": target_url,
                "score": score,
                "evidence": {
                    "source": "Google Search Console",
                    "clicks": clicks,
                    "impressions": impressions,
                    "ctr": ctr,
                    "average_position": round(position, 2),
                    "pages": [
                        {
                            "url": url,
                            "clicks": values["clicks"],
                            "impressions": values["impressions"],
                        }
                        for url, values in sorted(
                            pages.items(), key=lambda pair: pair[1]["impressions"], reverse=True
                        )[:5]
                    ],
                    "reasons": reasons,
                    "recommendation": recommendations[opportunity_types[0]],
                    "score_note": (
                        "Application-generated prioritization score; not a Google metric."
                    ),
                },
            }
        )
    return sorted(opportunities, key=lambda item: (-item["score"], item["keyword"].casefold()))


def build_content_opportunities(
    keyword_bank: list[str], entries: list[tuple[Any, Any, Any]], content_rows: list[Any]
) -> list[dict[str, Any]]:
    mapped_terms: set[str] = set()
    primary_by_id: dict[int, str] = {}
    for content, mapping, _ in entries:
        focus = str(mapping.focus_keyphrase or "")
        primary_by_id[content.id] = focus
        mapped_terms.update(
            normalize_keyword(term) for term in [focus, *(mapping.secondary_keywords_json or [])]
        )

    opportunities: dict[str, dict[str, Any]] = {}
    recommendations = {
        "improve_existing_page": "Add a descriptive snippet for the approved focus keyphrase.",
        "review_keyword_mapping": "Review this page and approve a suitable focus keyphrase.",
        "unassigned_keyword": "Review whether an existing page or a new topic should target it.",
    }

    def add(keyword: str, kind: str, url: str | None, score: float, reason: str) -> None:
        keyword = keyword[:500].strip()
        normalized = normalize_keyword(keyword)
        if normalized and normalized not in opportunities:
            opportunities[normalized] = {
                "keyword": keyword,
                "keyword_hash": keyword_hash(keyword),
                "opportunity_type": kind,
                "target_url": url,
                "score": score,
                "evidence": {
                    "source": (
                        "Website keyword bank"
                        if kind == "unassigned_keyword"
                        else "Website content and approved keyword mappings"
                    ),
                    "reasons": [reason],
                    "recommendation": recommendations[kind],
                },
            }

    for row in content_rows:
        if row.is_excluded or row.extraction_status != "extracted":
            continue
        url = row.url
        focus = primary_by_id.get(row.id)
        if focus and not (row.meta_description or "").strip():
            add(
                focus,
                "improve_existing_page",
                url,
                45.0,
                "The extracted page has an approved focus keyphrase and no meta description.",
            )
        elif not focus:
            title = str(row.title or "").strip()
            if normalize_keyword(title) not in mapped_terms:
                add(
                    title,
                    "review_keyword_mapping",
                    url,
                    25.0,
                    "The Content Library page has no approved primary keyword mapping.",
                )

    for term in keyword_bank:
        keyword = str(term).strip()
        if normalize_keyword(keyword) not in mapped_terms:
            add(
                keyword,
                "unassigned_keyword",
                None,
                35.0,
                "The website keyword bank contains this term without an approved target URL.",
            )

    return sorted(
        opportunities.values(), key=lambda item: (-item["score"], item["keyword"].casefold())
    )


def detect_keyword_competition(
    entries: list[dict[str, Any]],
    metrics: list[Any],
    *,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Find exact primary keyword matches across distinct approved page URLs."""
    terms: dict[str, dict[str, str]] = defaultdict(dict)
    intents: dict[str, str] = {}
    titles: dict[str, str] = {}
    for entry in entries:
        url = str(entry.get("url") or entry.get("canonical_url") or "").strip()
        focus = str(entry.get("focus_keyphrase") or "").strip()
        normalized = normalize_keyphrase(focus)
        if not url or not normalized:
            continue
        terms[normalized].setdefault(url, focus)
        titles[url] = str(entry.get("title") or "")
        intents[url] = str(entry.get("search_intent") or classify_search_intent(focus))

    duplicates = {keyword: pages for keyword, pages in terms.items() if len(pages) > 1}
    if not duplicates:
        return []

    metric_pages: dict[str, dict[str, dict[str, int]]] = defaultdict(
        lambda: defaultdict(lambda: {"clicks": 0, "impressions": 0})
    )
    for row in metrics:
        query = str(getattr(row, "query", None) or "").strip()
        normalized = normalize_keyphrase(query)
        page = str(getattr(row, "page_url", None) or "").strip()
        impressions = int(getattr(row, "impressions", 0) or 0)
        if impressions > 0 and page in duplicates.get(normalized, {}):
            metric_pages[normalized][page]["clicks"] += int(getattr(row, "clicks", 0) or 0)
            metric_pages[normalized][page]["impressions"] += impressions

    candidates = []
    for key, matched in duplicates.items():
        urls = sorted(matched)
        keyword = matched[urls[0]]
        observations = metric_pages[key]
        observed = [
            {"query": keyword, "url": url, **observations[url]}
            for url in urls
            if url in observations
        ]
        ranks = {url: (0, 0) for url in urls}
        ranks.update({
            url: (metric["clicks"], metric["impressions"]) for url, metric in observations.items()
        })
        ranked = sorted(urls, key=ranks.__getitem__, reverse=True)
        target = ranked[0] if ranks[ranked[0]] > ranks[ranked[1]] else None
        candidates.append({
            "keyword": keyword,
            "similarity": 100,
            "search_intents": [intents[url] for url in urls],
            "competing_urls": [
                {
                    "url": url,
                    "title": titles[url],
                    "matched_keyword": matched[url],
                    "mapping_role": "primary",
                }
                for url in urls
            ],
            "search_console_evidence": observed,
            "mapping_evidence": "Multiple approved pages share the same primary keyword.",
            "recommended_target_url": target,
            "recommendation": (
                "Review the suggested target and assign distinct primary keywords to related pages."
                if target
                else "Review each page and choose a preferred target for the shared keyword."
            ),
            "status": "possible_competition",
        })
    return sorted(
        candidates,
        key=lambda item: (
            -len(item["search_console_evidence"]),
            item["keyword"].casefold(),
        ),
    )[:limit]


def find_content_gaps(
    metrics: list[Any],
    approved_keywords: set[str],
    existing_titles: list[str],
    *,
    minimum_impressions: int = 20,
) -> list[dict[str, Any]]:
    known = {normalize_keyword(value) for value in approved_keywords}
    title_norms = [normalize_keyword(value) for value in existing_titles if value.strip()]
    grouped: dict[str, dict[str, Any]] = {}
    for row in metrics:
        query = str(getattr(row, "query", None) or "").strip()
        normalized = normalize_keyword(query)
        if not normalized:
            continue
        item = grouped.setdefault(
            normalized,
            {"query": query, "clicks": 0, "impressions": 0, "pages": set()},
        )
        item["clicks"] += int(getattr(row, "clicks", 0) or 0)
        item["impressions"] += int(getattr(row, "impressions", 0) or 0)
        page = str(getattr(row, "page_url", None) or "")
        if page:
            item["pages"].add(page)

    gaps: list[dict[str, Any]] = []
    for normalized, item in grouped.items():
        if item["impressions"] < minimum_impressions or normalized in known:
            continue
        if any(fuzz.token_set_ratio(normalized, title) >= 92 for title in title_norms):
            continue
        gaps.append(
            {
                "topic": item["query"],
                "search_intent": classify_search_intent(item["query"]),
                "type": "review_existing_content" if item["pages"] else "new_article",
                "evidence": {
                    "source": "Google Search Console",
                    "clicks": item["clicks"],
                    "impressions": item["impressions"],
                    "observed_pages": sorted(item["pages"]),
                    "note": "Search Console evidence only; not a complete list of search demand.",
                },
            }
        )
    return sorted(
        gaps, key=lambda item: (-item["evidence"]["impressions"], item["topic"].casefold())
    )
