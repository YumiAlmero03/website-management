"""Automated tests for centralized Social Media OAuth, Meta discovery, and per-account limits."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.config import Settings
from app.core.exceptions import ValidationAppError
from app.core.social_identity import account_key
from app.services.editorial.weekly_planning import distribute_account_slots
from app.services.medium_scheduling import cadence_slots
from app.services.social.facebook_integration import FacebookSocialIntegrationAdapter
from app.services.social.registry import SocialIntegrationRegistry
from app.services.social.service import SocialIntegrationService

MANILA = ZoneInfo("Asia/Manila")


def test_facebook_adapter_discovers_paginated_direct_owned_and_client_pages() -> None:
    seen_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        after = request.url.params.get("after")
        seen_paths.append(f"{path}?after={after}" if after else path)

        if path.endswith("/oauth/access_token"):
            if request.url.params.get("grant_type") == "fb_exchange_token":
                return httpx.Response(
                    200, json={"access_token": "long-lived-user-token-1", "expires_in": 5184000}
                )
            return httpx.Response(200, json={"access_token": "short-token-1"})
        if path.endswith("/me"):
            return httpx.Response(
                200,
                json={
                    "id": "fb-user-1",
                    "name": "Admin Account One",
                    "email": "admin1@example.com",
                    "picture": {"data": {"url": "https://cdn.example.com/u1.jpg"}},
                },
            )
        if path.endswith("/me/permissions"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"permission": "pages_show_list", "status": "granted"},
                        {"permission": "pages_read_engagement", "status": "granted"},
                        {"permission": "pages_manage_posts", "status": "granted"},
                        {"permission": "business_management", "status": "granted"},
                    ]
                },
            )
        if path.endswith("/debug_token"):
            return httpx.Response(
                200,
                json={
                    "data": {
                        "is_valid": True,
                        "expires_at": 1900000000,
                        "scopes": [
                            "pages_show_list",
                            "pages_read_engagement",
                            "pages_manage_posts",
                            "business_management",
                        ],
                    }
                },
            )
        if path.endswith("/me/accounts"):
            if not after:
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {
                                "id": "page-1",
                                "name": "Facebook Page 1",
                                "category": "Sports",
                                "link": "https://www.facebook.com/page1",
                                "tasks": ["MANAGE", "CREATE_CONTENT"],
                                "access_token": "page-1-token",
                            }
                        ],
                        "paging": {
                            "cursors": {"after": "cursor-2"},
                            "next": "https://graph.facebook.com/v27.0/me/accounts?after=cursor-2",
                        },
                    },
                )
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "page-2",
                            "name": "Facebook Page 2",
                            "category": "Media",
                            "link": "https://www.facebook.com/page2",
                            "tasks": ["CREATE_CONTENT"],
                            "access_token": "page-2-token",
                        }
                    ]
                },
            )
        if path.endswith("/me/businesses"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "biz-1", "name": "Business 1"},
                        {"id": "biz-2", "name": "Business 2"},
                        {"id": "biz-3", "name": "Business 3"},
                    ]
                },
            )
        if path.endswith("/biz-1/owned_pages"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "page-1", "name": "Facebook Page 1"},
                        {"id": "page-2", "name": "Facebook Page 2"},
                    ]
                },
            )
        if path.endswith("/biz-2/owned_pages"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "page-3",
                            "name": "Facebook Page 3",
                            "tasks": ["MODERATE"],
                            "access_token": "page-3-readonly-token",
                        }
                    ]
                },
            )
        if path.endswith("/biz-3/client_pages"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        # Discovered via client_pages without a Page Access Token -> must NOT
                        # assume publishing permission!
                        {"id": "page-4", "name": "Facebook Page 4"}
                    ]
                },
            )
        if path.endswith("/page-4"):
            return httpx.Response(200, json={"id": "page-4", "name": "Facebook Page 4"})
        return httpx.Response(200, json={"data": []})

    adapter = FacebookSocialIntegrationAdapter(
        settings=Settings(), transport=httpx.MockTransport(handler)
    )
    url, scopes = adapter.build_authorize_url(
        app_id="12345",
        redirect_uri="https://admin.example.com/settings?social_oauth_callback=1",
        state="state-token-abc",
        include_business_pages=True,
    )
    assert "business_management" in scopes
    assert "pages_manage_posts" in url
    assert "auth_type=rerequest" in url

    result = adapter.exchange_oauth_code(
        app_id="12345",
        app_secret="secret-xyz",
        code="oauth-code-123",
        redirect_uri="https://admin.example.com/settings?social_oauth_callback=1",
        include_business_pages=True,
    )

    assert result.user.external_user_id == "fb-user-1"
    assert result.user.account_name == "Admin Account One"
    assert len(result.businesses) == 3
    assert {b.name for b in result.businesses} == {"Business 1", "Business 2", "Business 3"}
    assert any("after=cursor-2" in p for p in seen_paths)

    by_id = {acc.external_account_id: acc for acc in result.accounts}
    assert set(by_id) == {"page-1", "page-2", "page-3", "page-4"}
    assert by_id["page-1"].publishing_permitted is True
    assert by_id["page-1"].status == "publishing_permitted"
    assert by_id["page-1"].business_external_ids == ["biz-1"]
    assert by_id["page-2"].publishing_permitted is True
    # Page 3 has only MODERATE task -> must be missing_permissions, NOT publishing_permitted
    assert by_id["page-3"].publishing_permitted is False
    assert by_id["page-3"].status == "missing_permissions"
    # Page 4 was discovered via client_pages without Page token -> status 'discovered'
    assert by_id["page-4"].publishing_permitted is False
    assert by_id["page-4"].status == "discovered"
    assert by_id["page-4"].business_external_ids == ["biz-3"]


def test_social_provider_catalog_keeps_future_platforms_unimplemented() -> None:
    registry = SocialIntegrationRegistry(settings=Settings())
    catalog = {item.platform_key: item for item in registry.catalog()}
    assert catalog["facebook"].implemented is True
    future_keys = (
        "instagram",
        "threads",
        "telegram",
        "twitter",
        "youtube",
        "linkedin",
        "tiktok",
    )
    for future_key in future_keys:
        assert future_key in catalog
        assert catalog[future_key].implemented is False
        with pytest.raises(ValidationAppError, match="not yet implemented"):
            registry.get(future_key)
    assert catalog["telegram"].auth_method == "bot_token"


def test_unique_account_posting_limits_and_round_robin_distribution() -> None:
    # Section 11 & 12 example:
    # Facebook Medium: 2 backlinks daily + 3 random daily.
    # Page 1 connected to Website 1 & Website 2 -> MUST get 2 backlinks + 3 random daily TOTAL.
    # Page 2 connected to Website 1 -> gets 2 backlinks + 3 random daily TOTAL.
    # Across 7 eligible days: (2+2)*7 = 28 backlinks, (3+3)*7 = 42 random -> 70 posts/week!
    p1_w1 = SimpleNamespace(
        id=1, website_id=1, publishing_account_id=101, external_account_id="fb-page-1",
        profile_url=None,
    )
    p1_w2 = SimpleNamespace(
        id=2, website_id=2, publishing_account_id=101, external_account_id="fb-page-1",
        profile_url=None,
    )
    p2_w1 = SimpleNamespace(
        id=3, website_id=1, publishing_account_id=102, external_account_id="fb-page-2",
        profile_url=None,
    )
    assert account_key("facebook", p1_w1) == account_key("facebook", p1_w2)
    assert account_key("facebook", p1_w1) != account_key("facebook", p2_w1)

    start = datetime(2026, 12, 27, 16, 0)  # Monday 00:00 Manila
    end = datetime(2027, 1, 3, 15, 59)  # Sunday 23:59 Manila (7 full days)

    p1_backlink_slots = cadence_slots(2, "daily", start, end, [], "backlink_post", limit=100)
    p1_random_slots = cadence_slots(3, "daily", start, end, [], "random_post", limit=100)
    p2_backlink_slots = cadence_slots(2, "daily", start, end, [], "backlink_post", limit=100)
    p2_random_slots = cadence_slots(3, "daily", start, end, [], "random_post", limit=100)

    assert len(p1_backlink_slots) == 14
    assert len(p1_random_slots) == 21
    assert len(p2_backlink_slots) == 14
    assert len(p2_random_slots) == 21
    assert (
        len(p1_backlink_slots)
        + len(p1_random_slots)
        + len(p2_backlink_slots)
        + len(p2_random_slots)
        == 70
    )

    # Balanced round-robin on Page 1 across Website 1 & Website 2
    distributed_2_sites = distribute_account_slots([p1_w1, p1_w2], p1_backlink_slots)
    assert [p.website_id for _, _, p in distributed_2_sites[:4]] == [1, 2, 1, 2]
    assert sum(1 for _, _, p in distributed_2_sites if p.website_id == 1) == 7
    assert sum(1 for _, _, p in distributed_2_sites if p.website_id == 2) == 7

    # When 3 websites share 2 daily backlink slots, rotation continues across subsequent days!
    p1_w3 = SimpleNamespace(
        id=4, website_id=3, publishing_account_id=101, external_account_id="fb-page-1",
        profile_url=None,
    )
    distributed_3_sites = distribute_account_slots(
        [p1_w1, p1_w2, p1_w3], p1_backlink_slots[:6]
    )
    assert [p.website_id for _, _, p in distributed_3_sites] == [1, 2, 3, 1, 2, 3]


def test_redirect_uri_rejects_untrusted_host_and_non_https_remote() -> None:
    svc = SocialIntegrationService(
        db=SimpleNamespace(),  # type: ignore[arg-type]
        settings=Settings(app_url="https://admin.example.com"),
        activity_repo=SimpleNamespace(),  # type: ignore[arg-type]
    )
    assert (
        svc._validate_redirect_uri("https://admin.example.com/settings?social_oauth_callback=1")
        == "https://admin.example.com/settings?social_oauth_callback=1"
    )
    assert (
        svc._validate_redirect_uri("http://localhost:3100/settings?social_oauth_callback=1")
        == "http://localhost:3100/settings?social_oauth_callback=1"
    )
    with pytest.raises(ValidationAppError, match="HTTPS"):
        svc._validate_redirect_uri("http://admin.example.com/settings?social_oauth_callback=1")
    with pytest.raises(ValidationAppError, match="Untrusted OAuth redirect host"):
        svc._validate_redirect_uri("https://evil.example.org/settings?social_oauth_callback=1")


def test_social_url_and_text_guards_handle_long_meta_cdn_urls() -> None:
    from app.services.social.service import _safe_page_url, _safe_text, _safe_url

    long_fbcdn_url = (
        "https://scontent.fmnl17-5.fna.fbcdn.net/v/t39.30808-1/sample.jpg?"
        + "a="
        + ("x" * 650)
        + "&oh=00_AYsignature&oe=67712345"
    )
    assert len(long_fbcdn_url) > 500
    # Preserved intact up to 2048 chars (never truncated mid-signature)
    assert _safe_url(long_fbcdn_url) == long_fbcdn_url
    # Dropped cleanly to None if exceeding DB column width (2048)
    assert _safe_url("https://scontent.fbcdn.net/" + ("y" * 2100)) is None
    assert (
        _safe_page_url("https://www.facebook.com/" + ("z" * 2100), "facebook", "123456789")
        == "https://www.facebook.com/123456789"
    )
    assert _safe_text("  " + ("A" * 300), 150) == "A" * 150
