"""Shared parser for the public regional search feed."""

import feedparser

from app.core.exceptions import ServiceUnavailableError
from app.services.seo.analysis import normalize_keyword

GOOGLE_TRENDS_RSS_URL = "https://trends.google.com/trending/rss"


def parse_google_trends(content: bytes) -> list[dict[str, str | None]]:
    parsed_feed = feedparser.parse(content)
    if parsed_feed.bozo and not parsed_feed.entries:
        raise ServiceUnavailableError(
            "Google Trends RSS returned an invalid feed.",
            code="GOOGLE_TRENDS_INVALID_FEED",
        )
    items = []
    seen: set[str] = set()
    for entry in parsed_feed.entries:
        keyword = str(entry.get("title") or "").strip()
        normalized = normalize_keyword(keyword)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        items.append(
            {
                "keyword": keyword,
                "published_at": str(entry.get("published") or "") or None,
            }
        )
        if len(items) == 25:
            break
    return items
