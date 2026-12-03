from types import SimpleNamespace

import httpx
import pytest

from app.core.exceptions import ValidationAppError
from app.services.seo.research_service import SearchConsoleResearchService

FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Google Trends</title>
    <item><title>Popular topic</title><pubDate>Mon, 01 Dec 2025 12:00:00 GMT</pubDate></item>
    <item><title>POPULAR TOPIC</title><pubDate>Mon, 01 Dec 2025 12:00:00 GMT</pubDate></item>
    <item><title>Another topic</title></item>
  </channel>
</rss>"""


def _service(transport: httpx.MockTransport) -> SearchConsoleResearchService:
    return SearchConsoleResearchService(
        settings=SimpleNamespace(
            scanner_user_agent="ContentHubAI-Test/1.0",
            publishing_request_timeout_seconds=10,
        ),
        website_repo=SimpleNamespace(get_by_id=lambda _website_id: object()),
        content_repo=object(),
        keyword_repo=object(),
        editorial_repo=object(),
        access_token_getter=lambda _account: "unused",
        transport=transport,
    )


def test_google_trends_uses_mocked_rss_and_deduplicates_queries() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, content=FEED, headers={"Content-Type": "application/rss+xml"})

    result = _service(httpx.MockTransport(handler)).google_trends(7, "us")

    assert requests[0].url.host == "trends.google.com"
    assert requests[0].url.path == "/trending/rss"
    assert requests[0].url.params["geo"] == "US"
    assert [item["keyword"] for item in result["items"]] == [
        "Popular topic",
        "Another topic",
    ]
    assert result["items"][0]["published_at"] == "Mon, 01 Dec 2025 12:00:00 GMT"
    assert "not measured search volume" in result["notice"]


def test_google_trends_rejects_non_country_region_without_request() -> None:
    requests: list[httpx.Request] = []
    service = _service(
        httpx.MockTransport(
            lambda request: requests.append(request) or httpx.Response(200, content=FEED)
        )
    )

    with pytest.raises(ValidationAppError, match="two-letter country code"):
        service.google_trends(7, "https://attacker.example")

    assert requests == []
