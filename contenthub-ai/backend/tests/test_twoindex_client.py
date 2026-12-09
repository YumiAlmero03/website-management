from __future__ import annotations

import json

import httpx
import pytest

from app.services.backlink_indexing.twoindex import TwoIndexClient

URL = "https://publisher.example.net/articles/backlink"


def test_verifies_existing_external_project_without_mutating_it() -> None:
    def provider(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert str(request.url) == "https://2index.ninja/api/v1/project/17"
        assert request.headers["Authorization"] == "Bearer fixture-token"
        assert request.headers["Accept"] == "application/json"
        return httpx.Response(200, json={
            "success": True,
            "project": {
                "id": 17, "type": "indexing", "links_type": "internal, external",
                "status": "in progress", "check_links": True,
            },
        })

    result = TwoIndexClient(
        api_token="fixture-token", transport=httpx.MockTransport(provider),
    ).verify_project(17)

    assert (result.status, result.http_status, result.provider_status) == (
        "verified", 200, "in progress",
    )


@pytest.mark.parametrize("fields,message", [
    ({"type": "indexing_check"}, "indexing project"),
    ({"links_type": "internal"}, "external URLs"),
    ({"status": "wait for moderation"}, "non-archived"),
    ({"status": "archived"}, "non-archived"),
])
def test_rejects_an_ineligible_project(fields: dict[str, str], message: str) -> None:
    def provider(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "success": True,
            "project": {
                "id": 17, "type": "indexing", "links_type": "external",
                "status": "in progress", **fields,
            },
        })

    result = TwoIndexClient(
        api_token="fixture-token", transport=httpx.MockTransport(provider),
    ).verify_project(17)

    assert result.status == "failed"
    assert message in result.message


def test_submits_one_new_url_and_explicitly_requests_google_only() -> None:
    paths: list[str] = []

    def provider(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        assert request.method == "POST"
        if request.url.path.endswith("/status"):
            assert json.loads(request.content) == {"project_id": 17, "link": URL}
            return httpx.Response(200, json={"success": False, "errors": ["URL not found"]})
        assert json.loads(request.content) == {
            "project_id": 17, "links": [URL], "google": 1, "yandex": 0, "bing": 0,
        }
        return httpx.Response(200, json={"success": True, "invalid_links": [], "project_id": 17})

    result = TwoIndexClient(
        api_token="fixture-token", transport=httpx.MockTransport(provider),
    ).submit(17, URL)

    assert result.status == "accepted"
    assert paths == ["/api/v1/link/status", "/api/v1/link/add"]


@pytest.mark.parametrize("provider_status,status", [
    ("In the queue", "already_submitted"), ("Sent", "already_submitted"),
    ("Don't index", "failed"), ("Error sending", "failed"),
])
def test_existing_urls_are_not_added_again(provider_status: str, status: str) -> None:
    def provider(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/link/status"
        return httpx.Response(200, json={
            "success": True, "link": {"id": 123, "url": URL, "google": provider_status},
        })

    result = TwoIndexClient(
        api_token="fixture-token", transport=httpx.MockTransport(provider),
    ).submit(17, URL)

    assert (result.status, result.provider_link_id, result.provider_status) == (
        status, 123, provider_status,
    )


@pytest.mark.parametrize("response,status", [
    (httpx.Response(200, json={
        "success": False, "errors": ["You do not have enough tokens to add any links."],
    }), "failed"),
    (httpx.Response(200, json={
        "success": True, "invalid_links": [URL], "project_id": 17,
    }), "failed"),
    (httpx.Response(200, json={"success": True, "project_id": 17}), "verification_required"),
    (httpx.Response(502, text="upstream error"), "verification_required"),
    (httpx.Response(302, headers={"Location": "https://untrusted.example.org/"}),
     "verification_required"),
    (httpx.Response(429, headers={"Retry-After": "75"}), "rate_limited"),
])
def test_distinguishes_rejection_rate_limits_and_ambiguous_receipts(
    response: httpx.Response, status: str,
) -> None:
    calls: list[str] = []

    def provider(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/status"):
            return httpx.Response(200, json={"success": False, "errors": ["URL not found"]})
        assert request.url.host == "2index.ninja"
        return response

    result = TwoIndexClient(
        api_token="fixture-token", transport=httpx.MockTransport(provider),
    ).submit(17, URL)

    assert result.status == status
    assert result.http_status == response.status_code
    assert calls == ["/api/v1/link/status", "/api/v1/link/add"]
    if status == "rate_limited":
        assert result.retry_after_seconds == 75


def test_timeout_has_ambiguous_outcome_and_keeps_provider_error_private() -> None:
    def provider(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/status"):
            return httpx.Response(200, json={"success": False, "errors": ["URL not found"]})
        raise httpx.ReadTimeout("fixture-token echoed in failure", request=request)

    result = TwoIndexClient(
        api_token="fixture-token", transport=httpx.MockTransport(provider),
    ).submit(17, URL)

    assert result.status == "verification_required"
    assert "fixture-token" not in result.message


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/admin", "https://user:pass@example.org/article", "https://example.org/a b",
])
def test_does_not_transmit_unsafe_backlink_urls(url: str) -> None:
    def provider(_request: httpx.Request) -> httpx.Response:
        pytest.fail("Unsafe URL should be refused before a provider request")

    result = TwoIndexClient(
        api_token="fixture-token", transport=httpx.MockTransport(provider),
    ).submit(17, url)

    assert result.status == "failed"
