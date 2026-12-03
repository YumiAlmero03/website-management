import json
from collections.abc import Callable
from datetime import date, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import httpx
import pytest

from app.config import Settings
from app.core.dependencies import get_search_console_research_service
from app.core.exceptions import AppError
from app.core.security import encrypt_secret
from app.services.seo.research_service import SearchConsoleResearchService


@pytest.fixture
def search_service_factory(
    test_settings: Settings,
) -> Callable[..., tuple[SearchConsoleResearchService, Mock]]:
    def create(
        handler: Callable[[httpx.Request], httpx.Response],
        *,
        property_url: str = "sc-domain:example.test",
        token_getter: Any = None,
    ) -> tuple[SearchConsoleResearchService, Mock]:
        site = SimpleNamespace(
            id=1,
            gsc_property_url=property_url,
            gsc_property_verified_at=datetime(2026, 1, 1),
            encrypted_gsc_service_account_json=encrypt_secret(
                "test account", test_settings.app_encryption_key
            ),
            keyword_bank=[],
        )
        repo = Mock()
        repo.get_metric_cache.return_value = None
        repo.latest_metric_cache_retrieved_at.return_value = None
        repo.list_metrics.return_value = []
        repo.store_metric_snapshot.side_effect = (
            lambda _id, _range, start, end, retrieved, rows, truncated: SimpleNamespace(
                start_date=start,
                end_date=end,
                retrieved_at=retrieved,
                row_count=len(rows),
                truncated=truncated,
            )
        )
        service = SearchConsoleResearchService(
            settings=test_settings,
            website_repo=Mock(get_by_id=Mock(return_value=site)),
            content_repo=Mock(list_for_website=Mock(return_value=[])),
            keyword_repo=Mock(list_approved_keyword_entries=Mock(return_value=([], 0))),
            editorial_repo=repo,
            access_token_getter=token_getter or Mock(return_value="test-token"),
            transport=httpx.MockTransport(handler),
        )
        return service, repo

    return create


@pytest.mark.parametrize(
    ("property_url", "expected_path"),
    [
        ("sc-domain:example.test", "/sites/sc-domain%3Aexample.test/searchAnalytics/query"),
        ("https://example.test/", "/sites/https%3A%2F%2Fexample.test%2F/searchAnalytics/query"),
    ],
)
def test_search_console_reads_exact_property_and_keeps_google_measurements(
    search_service_factory: Callable[..., tuple[SearchConsoleResearchService, Mock]],
    property_url: str,
    expected_path: str,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.raw_path.decode().endswith(expected_path)
        assert request.headers["authorization"] == "Bearer test-token"
        payload = json.loads(request.content)
        assert payload["startDate"] == "2026-01-01"
        assert payload["endDate"] == "2026-01-03"
        assert payload["dimensions"] == ["date", "query", "page", "country", "device"]
        measured = {
            "keys": ["2026-01-02", "guide", "https://example.test/guide", "usa", "MOBILE"],
            "clicks": 3,
            "impressions": 120,
            "ctr": 0.025,
            "position": 15.5,
        }
        return httpx.Response(200, json={"rows": [measured, measured]})

    service, _repo = search_service_factory(handler, property_url=property_url)
    site = service._authorized_website(1)
    rows, truncated = service._fetch_rows(site, date(2026, 1, 1), date(2026, 1, 3))
    assert len(rows) == 1
    assert (
        rows[0]["query"],
        rows[0]["page_url"],
        rows[0]["clicks"],
        rows[0]["impressions"],
        rows[0]["ctr"],
        rows[0]["average_position"],
    ) == ("guide", "https://example.test/guide", 3, 120, 0.025, 15.5)
    assert not truncated


@pytest.mark.parametrize(
    ("http_status", "body", "error_code"),
    [
        (401, {}, "SEARCH_CONSOLE_AUTH_FAILED"),
        (403, {}, "SEARCH_CONSOLE_ACCESS_DENIED"),
        (
            403,
            {"error": {"status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded"}},
            "SEARCH_CONSOLE_QUOTA_EXCEEDED",
        ),
        (429, {}, "SEARCH_CONSOLE_QUOTA_EXCEEDED"),
        (200, {"rows": [{"keys": []}]}, "SEARCH_CONSOLE_INVALID_RESPONSE"),
    ],
)
def test_search_console_distinguishes_bad_responses(
    search_service_factory: Callable[..., tuple[SearchConsoleResearchService, Mock]],
    http_status: int,
    body: dict[str, Any],
    error_code: str,
) -> None:
    service, _repo = search_service_factory(lambda _request: httpx.Response(http_status, json=body))
    with pytest.raises(AppError) as raised:
        service._fetch_rows(service._authorized_website(1), date(2026, 1, 1), date(2026, 1, 3))
    assert raised.value.code == error_code


def test_search_console_reports_transport_and_token_errors(
    search_service_factory: Callable[..., tuple[SearchConsoleResearchService, Mock]],
) -> None:
    def timeout(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("test timeout")

    def unauthorized_token(_account: str) -> str:
        request = httpx.Request("POST", "https://oauth2.googleapis.com/token")
        raise httpx.HTTPStatusError(
            "bad token", request=request, response=httpx.Response(400, request=request)
        )

    analytics_timeout, _ = search_service_factory(timeout)
    with pytest.raises(AppError) as raised:
        analytics_timeout.get_performance(1, refresh=True)
    assert raised.value.code == "SEARCH_CONSOLE_NETWORK_ERROR"

    invalid_token, _ = search_service_factory(timeout, token_getter=unauthorized_token)
    with pytest.raises(AppError) as raised:
        invalid_token.get_performance(1, refresh=True)
    assert raised.value.code == "SEARCH_CONSOLE_AUTH_FAILED"


def test_search_console_route_shows_saved_empty_result_after_refresh(
    app: Any,
    auth_client: tuple[Any, str],
    search_service_factory: Callable[..., tuple[SearchConsoleResearchService, Mock]],
) -> None:
    client, csrf = auth_client
    handler = Mock(return_value=httpx.Response(200, json={}))
    service, repo = search_service_factory(handler)
    app.dependency_overrides[get_search_console_research_service] = lambda: service
    url = "/api/v1/seo/websites/1/search-console"

    assert client.get(url).json()["state"] == "not_loaded"
    handler.assert_not_called()
    assert client.post(f"{url}/refresh").status_code == 403
    refreshed = client.post(f"{url}/refresh", headers={"X-CSRF-Token": csrf})
    assert refreshed.status_code == 200
    assert refreshed.json()["state"] == "no_data"
    assert refreshed.json()["items"] == []
    snapshot = repo.store_metric_snapshot.side_effect(*repo.store_metric_snapshot.call_args.args)
    repo.get_metric_cache.return_value = snapshot
    repo.latest_metric_cache_retrieved_at.return_value = snapshot.retrieved_at
    cached = client.get(url)
    assert cached.json()["state"] == "no_data"
    assert cached.json()["cached"] is True
    handler.assert_called_once()


def test_opportunity_route_uses_website_evidence_without_search_console(
    app: Any,
    auth_client: tuple[Any, str],
    search_service_factory: Callable[..., tuple[SearchConsoleResearchService, Mock]],
) -> None:
    client, csrf = auth_client
    handler = Mock()
    service, repo = search_service_factory(handler)
    service.website_repo.get_by_id.return_value.keyword_bank = ["unassigned bike keyword"]
    repo.list_opportunities.return_value = []
    app.dependency_overrides[get_search_console_research_service] = lambda: service

    result = client.post(
        "/api/v1/seo/websites/1/opportunities/recompute", headers={"X-CSRF-Token": csrf}
    )
    assert result.status_code == 200
    computed = repo.save_opportunities.call_args.args[1]
    assert computed[0]["opportunity_type"] == "unassigned_keyword"
    assert computed[0]["target_url"] is None
    assert "clicks" not in computed[0]["evidence"]
    handler.assert_not_called()
