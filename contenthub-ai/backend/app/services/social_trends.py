"""Read public trend lists in draft workers. Never send account or post data."""

from __future__ import annotations

import json
import re
import time
from contextlib import closing

import httpx

from app.config import Settings
from app.core.exceptions import ServiceUnavailableError
from app.core.logging import get_logger
from app.services.scanner.exceptions import ScannerError
from app.services.scanner.security import SafeHttpFetcher
from app.services.seo.trends import GOOGLE_TRENDS_RSS_URL, parse_google_trends

logger = get_logger("social.trends")
_TAGS_URL = "https://mastodon.social/api/v1/trends/tags?limit=20"
_REGIONS = {
    "PHILIPPINES": "PH",
    "UNITED STATES": "US",
    "USA": "US",
    "UNITED KINGDOM": "GB",
    "UK": "GB",
}
_cache: dict[str, tuple[float, tuple[str, ...]]] = {}


def _feed(settings: Settings, url: str) -> tuple[str, ...]:
    now = time.monotonic()
    if url in _cache and _cache[url][0] > now:
        return _cache[url][1]
    social = url == _TAGS_URL
    try:
        with closing(SafeHttpFetcher(settings=settings)) as fetcher:
            response = fetcher.fetch(
                url, max_bytes=256_000, timeout_seconds=3, max_retries=0, stop_on_redirect=True
            )
        if response.status_code != 200:
            raise ScannerError(f"Unexpected HTTP status {response.status_code}")
        if social:
            rows = json.loads(response.content)
            if not isinstance(rows, list):
                raise ValueError("Expected a list of trending hashtags")
            terms = tuple(
                row["name"]
                for row in rows[:20]
                if isinstance(row, dict) and isinstance(row.get("name"), str)
            )
        else:
            terms = tuple(
                row["keyword"] for row in parse_google_trends(response.content) if row["keyword"]
            )
    except (ScannerError, ServiceUnavailableError, httpx.HTTPError, ValueError) as exc:
        logger.warning(
            "Skipping unavailable %s trend feed (%s).",
            "Mastodon" if social else "Google",
            type(exc).__name__,
        )
        terms = ()
    # Cache only public terms, backing off briefly when a feed is unavailable.
    _cache[url] = (now + (900 if terms else 60), terms)
    return terms


def current_trends(settings: Settings, country: str | None) -> tuple[str, ...]:
    tags = _feed(settings, _TAGS_URL)
    region = (country or "PH").strip().upper()
    region = _REGIONS.get(region, region)
    if re.fullmatch("[A-Z]{2}", region):
        tags += _feed(settings, f"{GOOGLE_TRENDS_RSS_URL}?geo={region}")
    return tags
