from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.core.dependencies import get_publisher_registry
from app.core.security import decrypt_secret
from app.services.publishers.exceptions import PublisherError
from app.services.publishers.facebook import FacebookPagesAdapter
from app.services.publishers.registry import PublisherAdapterRegistry
from tests.test_phase4_connections import _create_profile, _create_website


class SampleFacebook:
    """Two portfolios, a shared Page, an inaccessible Page and paginated results."""

    def __init__(self) -> None:
        self.paths: list[str] = []
        self.denied: set[str] = set()
        self.extra_page = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "GET" and request.url.host == "graph.facebook.com"
        path = request.url.path.split("/", 2)[2]
        self.paths.append(path)
        if path == "oauth/access_token":
            return httpx.Response(200, json={"access_token": "sample-user-secret"})
        if path == "debug_token":
            return httpx.Response(200, json={"data": {
                "is_valid": True, "type": "PAGE",
                "scopes": ["pages_manage_posts", "pages_read_engagement"],
            }})
        if path in self.denied:
            return httpx.Response(403, json={"error": {"message": "Permission denied"}})
        if path == "203" and "access_token" not in request.url.params["fields"]:
            assert request.url.params["access_token"] == "sample-owned-secret"
            return httpx.Response(200, json={"id": "203", "name": "Market", "category": "Shop"})
        assert request.headers.get("authorization") == "Bearer sample-user-secret"
        assert "access_token" not in request.url.params
        if path == "203":
            return httpx.Response(200, json={"id": "203", "access_token": "sample-owned-secret"})
        if path in ("102", "204"):
            return httpx.Response(200, json={"id": path})
        after = request.url.params.get("after")
        if path == "me/accounts":
            if after:
                return httpx.Response(200, json={"data": [
                    {"id": "102", "name": "Direct", "access_token": "sample-late-secret"},
                ]})
            return httpx.Response(200, json={
                "data": [{"id": "101", "name": "News", "access_token": "sample-direct-secret"}],
                "paging": {"next": "https://graph.facebook.com/next?after=more-direct"},
            })
        if path == "me/businesses":
            if after:
                return httpx.Response(200, json={"data": [
                    {"id": "2", "name": "Business profile 2"},
                ]})
            return httpx.Response(200, json={
                "data": [{"id": "1", "name": "Business profile 1"}],
                "paging": {"next": "https://example.invalid/", "cursors": {"after": "second"}},
            })
        if path == "1/owned_pages":
            return httpx.Response(200, json={"data": [{"id": "101", "name": "News"}]})
        if path == "1/client_pages":
            return httpx.Response(200, json={"data": [{"id": "202", "name": "Shared"}]})
        if path == "2/owned_pages":
            if after:
                pages = [{"id": "203", "name": "Market"}]
                if self.extra_page:
                    pages.append({"id": "205", "name": "Added later"})
                return httpx.Response(200, json={"data": pages})
            return httpx.Response(200, json={
                "data": [{"id": "202", "name": "Shared"}],
                "paging": {"next": "https://graph.facebook.com/next?after=more-owned"},
            })
        if path == "2/client_pages":
            return httpx.Response(200, json={"data": [{"id": "204", "name": "Limited"}]})
        raise AssertionError(f"Unexpected Facebook path {path}")


def test_portfolios_oauth_refresh_and_safe_page_selection(
    auth_client: tuple[TestClient, str], app: FastAPI, test_settings: Settings,
    memory_repos: dict[str, Any],
) -> None:
    client, csrf = auth_client
    headers = {"X-CSRF-Token": csrf}
    graph = SampleFacebook()
    app.dependency_overrides[get_publisher_registry] = lambda: PublisherAdapterRegistry(
        settings=test_settings, transport=httpx.MockTransport(graph),
    )
    site = _create_website(client, csrf)
    profile = _create_profile(
        client, csrf, site["id"], platform_key="facebook", profile_name="Shop",
    )
    base = f"/api/v1/social-profiles/{profile['id']}"
    assert client.post(f"{base}/refresh-targets").status_code == 403
    assert client.post(f"{base}/refresh-targets", headers=headers).status_code == 422
    start = client.post(f"{base}/connect", headers=headers, json={
        "mode": "oauth", "app_id": "sample-app", "app_secret": "sample-app-secret",
        "scopes": ["business_management"],
    })
    query = parse_qs(urlsplit(start.json()["authorization_url"]).query)
    assert set(query["scope"][0].split(",")) == {
        "pages_show_list", "pages_manage_posts", "pages_read_engagement", "business_management",
    }
    result = client.post(f"{base}/oauth/complete", headers=headers, json={
        "state": query["state"][0], "code": "test-auth-code",
    })
    assert result.status_code == 200
    assert "secret" not in result.text
    body = result.json()
    assert body["connection_status"] == "configured" and not body["target_resource_id"]
    assert body["metadata"]["can_refresh_facebook_pages"]
    portfolios = ["Business profile 1", "Business profile 2"]
    assert body["metadata"]["facebook_portfolios"] == portfolios
    assert body["metadata"]["facebook_page_warnings"] == []
    rows = body["available_targets"]
    assert [r["target_id"] for r in rows] == ["101", "102", "202", "203", "204"]
    assert rows[0]["metadata"]["business_portfolios"] == portfolios[:1]
    assert rows[2]["metadata"]["business_portfolios"] == portfolios
    selected = client.post(f"{base}/select-target", headers=headers, json={
        "target_resource_id": "203", "target_resource_name": "Incorrect client name",
    })
    assert selected.status_code == 200 and "secret" not in selected.text
    assert selected.json()["target_resource_name"] == "Market"
    assert selected.json()["eligibility_status"] == "eligible"
    rotated = client.post(f"{base}/refresh", headers=headers)
    assert rotated.json()["target_resource_id"] == "203"
    assert rotated.json()["connection_status"] == "connected"
    graph.extra_page = True
    refreshed = client.post(f"{base}/refresh-targets", headers=headers)
    assert refreshed.headers["cache-control"] == "no-store"
    assert refreshed.json()["target_resource_id"] == "203"
    assert len(refreshed.json()["available_targets"]) == 6
    assert "secret" not in refreshed.text
    for invalid in ("204", "999"):
        result = client.post(f"{base}/select-target", headers=headers, json={
            "target_resource_id": invalid,
        })
        assert result.status_code == 422
    assert "999" not in graph.paths
    stored = memory_repos["social_profiles"].get_by_id(profile["id"])
    assert stored.external_account_id == "203"
    key = test_settings.app_encryption_key
    assert decrypt_secret(stored.encrypted_access_token, key) == "sample-owned-secret"
    assert decrypt_secret(stored.encrypted_refresh_token, key) == "sample-user-secret"


def test_ordinary_login_and_paginated_page_token_fallback() -> None:
    graph = SampleFacebook()
    adapter = FacebookPagesAdapter(transport=httpx.MockTransport(graph))
    oauth = adapter.build_oauth_authorize_url(
        credentials={"app_id": "sample"}, redirect_uri="https://example.org", state="state",
    )
    assert "business_management" not in oauth.requested_scopes
    targets, _ = adapter.discover_pages("sample-user-secret", include_business_pages=False)
    assert len(targets) == 2 and "me/businesses" not in graph.paths
    assert adapter.page_token_for_selection("102", "sample-user-secret") == "sample-late-secret"


def test_denied_portfolio_or_edge_keeps_other_pages_with_warning() -> None:
    graph = SampleFacebook()
    adapter = FacebookPagesAdapter(transport=httpx.MockTransport(graph))
    graph.denied = {"me/businesses"}
    pages, metadata = adapter.discover_pages("sample-user-secret", include_business_pages=True)
    assert [page.target_id for page in pages] == ["101", "102"]
    assert "business_management" in metadata["facebook_page_warnings"][0]
    graph.denied = {"1/owned_pages", "me/accounts"}
    pages, metadata = adapter.discover_pages("sample-user-secret", include_business_pages=True)
    assert [page.target_id for page in pages] == ["202", "203", "204"]
    assert len(metadata["facebook_page_warnings"]) == 2
    graph.denied = {"me/accounts", "me/businesses"}
    with pytest.raises(PublisherError, match="could not load Pages"):
        adapter.discover_pages("sample-user-secret", include_business_pages=True)
