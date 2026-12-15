from __future__ import annotations

from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings
from app.core.dependencies import get_backlink_indexing_service
from app.core.exceptions import ConflictError, ValidationAppError
from app.schemas.backlink_indexing import (
    BacklinkBankCreateRequest,
    BacklinkUrlUpdateRequest,
    MediumBacklinkAvailabilityResponse,
    MediumBacklinkCreateRequest,
)
from app.services.backlink_indexing.backlink_bank_sync import (
    DUPLICATE_MANUAL_PLATFORM_MESSAGE,
    infer_platform_key_from_host,
    validate_manual_backlink_url,
)
from app.services.backlink_indexing.gsc_provider import (
    GoogleInspectionOutcome,
    GoogleSearchConsoleCoordinator,
    ResolvedGoogleProperty,
    normalize_gsc_property_url,
    validate_service_account_json,
)
from app.services.backlink_indexing.indexnow import (
    INDEXNOW_DEFAULT_ENDPOINT,
    default_key_location,
    generate_indexnow_key,
    submit_indexnow_batch,
    validate_key_location,
    validate_url_scope,
    verify_host_key_file,
)
from app.services.backlink_indexing.technical_inspector import inspect_backlink_url
from app.services.scanner.security import SafeHttpFetcher


def test_indexnow_key_generation_and_host_verification_and_ssrf_block(
    test_settings: Settings,
) -> None:
    key = generate_indexnow_key()
    assert len(key) == 32
    loc = default_key_location("publisher.example.com", key)
    assert loc == f"https://publisher.example.com/{key}.txt"

    # Reject keyLocation pointing to a different domain
    try:
        validate_key_location("publisher.example.com", f"https://other-host.com/{key}.txt")
    except Exception as exc:
        assert "must match" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("Expected host mismatch error")

    assert validate_url_scope("publisher.example.com", "https://publisher.example.com/post-1")
    assert not validate_url_scope("publisher.example.com", "https://client-site.com/post-1")

    def verified_transport(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=key, headers={"content-type": "text/plain"})

    fetcher_ok = SafeHttpFetcher(
        settings=test_settings,
        resolver=lambda _host, _port: ["93.184.216.34"],
        transport=httpx.MockTransport(verified_transport),
    )
    ok_res = verify_host_key_file(
        fetcher_ok,
        hostname="publisher.example.com",
        key=key,
        key_location=loc,
    )
    fetcher_ok.close()
    assert ok_res.status == "verified"
    assert ok_res.http_status == 200

    # Key mismatch
    fetcher_bad = SafeHttpFetcher(
        settings=test_settings,
        resolver=lambda _host, _port: ["93.184.216.34"],
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, text="wrong-key-value")),
    )
    mismatch_res = verify_host_key_file(
        fetcher_bad,
        hostname="publisher.example.com",
        key=key,
        key_location=loc,
    )
    fetcher_bad.close()
    assert mismatch_res.status == "mismatch"

    # SSRF block against loopback / cloud metadata
    fetcher_ssrf = SafeHttpFetcher(settings=test_settings)
    blocked = verify_host_key_file(
        fetcher_ssrf,
        hostname="169.254.169.254",
        key=key,
        key_location=f"http://169.254.169.254/{key}.txt",
    )
    fetcher_ssrf.close()
    assert blocked.status in {"mismatch", "ssrf_blocked"}


def test_indexnow_batch_response_handling_and_host_mismatch_rejection() -> None:
    key = generate_indexnow_key()
    host = "blog.example.org"
    key_loc = default_key_location(host, key)

    # Cross-host URL injection must be rejected locally without sending outbound traffic
    called = False

    def should_not_call(_req: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200)

    rejected = submit_indexnow_batch(
        api_endpoint=INDEXNOW_DEFAULT_ENDPOINT,
        host=host,
        key=key,
        key_location=key_loc,
        url_list=["https://blog.example.org/p1", "https://unrelated-target.com/p2"],
        transport=httpx.MockTransport(should_not_call),
    )
    assert rejected.status == "failed"
    assert rejected.http_status == 422
    assert called is False

    # Documented status responses: 200, 202, 400, 403, 422, 429 with Retry-After
    for code, expected_status, headers in [
        (200, "accepted", {}),
        (202, "key_verification_pending", {}),
        (400, "failed", {}),
        (403, "failed", {}),
        (422, "failed", {}),
        (429, "rate_limited", {"Retry-After": "120"}),
    ]:
        res = submit_indexnow_batch(
            api_endpoint=INDEXNOW_DEFAULT_ENDPOINT,
            host=host,
            key=key,
            key_location=key_loc,
            url_list=["https://blog.example.org/post-a"],
            transport=httpx.MockTransport(
                lambda _req, c=code, h=headers: httpx.Response(c, headers=h, text=f"status-{c}")
            ),
        )
        assert res.status == expected_status
        assert res.http_status == code
        if code == 429:
            assert res.retry_after_seconds == 120


def test_technical_inspector_redirects_robots_noindex_backlinks_and_ssrf(
    test_settings: Settings,
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nDisallow: /blocked-by-robots/\n")
        if url == "https://pub.example.com/old-post":
            return httpx.Response(
                301,
                headers={"Location": "https://pub.example.com/new-post"},
            )
        if url == "https://pub.example.com/new-post":
            html = (
                "<html><head>"
                '<link rel="canonical" href="https://pub.example.com/new-post" />'
                "</head><body>"
                '<a href="https://target-site.com/guide?utm_source=wp" rel="sponsored nofollow">'
                "Complete Cloud Guide</a>"
                "</body></html>"
            )
            return httpx.Response(200, text=html, headers={"content-type": "text/html"})
        if url == "https://pub.example.com/blocked-by-robots/post":
            return httpx.Response(200, text="<html><body>robots blocked</body></html>")
        if url == "https://pub.example.com/noindex-header":
            return httpx.Response(
                200,
                text='<html><body><a href="https://target-site.com/guide">Link</a></body></html>',
                headers={"X-Robots-Tag": "noindex"},
            )
        if url == "https://www.facebook.com/page123/posts/999":
            return httpx.Response(302, headers={"Location": "https://www.facebook.com/page123"})
        if url == "https://www.facebook.com/page123":
            return httpx.Response(200, text="<html><body>Page profile home</body></html>")
        return httpx.Response(404, text="Not found")

    fetcher = SafeHttpFetcher(
        settings=test_settings,
        resolver=lambda _host, _port: ["93.184.216.34"],
        transport=httpx.MockTransport(respond),
    )

    ok = inspect_backlink_url(
        url="https://pub.example.com/old-post",
        destination_url="https://target-site.com/guide",
        settings=test_settings,
        fetcher=fetcher,
    )
    assert ok.http_status == 200
    assert ok.http_accessible is True
    assert ok.is_indexable is True
    assert ok.redirect_chain == [
        "https://pub.example.com/old-post",
        "https://pub.example.com/new-post",
    ]
    assert ok.backlink_found is True
    assert ok.backlink_verification_status == "verified"
    assert ok.found_anchor_text == "Complete Cloud Guide"
    assert ok.found_link_rel == "sponsored nofollow"
    assert ok.html_canonical_url == "https://pub.example.com/new-post"
    assert ok.content_fingerprint

    robots_blocked = inspect_backlink_url(
        url="https://pub.example.com/blocked-by-robots/post",
        destination_url="https://target-site.com/guide",
        settings=test_settings,
        fetcher=fetcher,
    )
    assert robots_blocked.is_indexable is False
    assert "robots.txt" in (robots_blocked.non_indexable_reason or "")

    x_noindex = inspect_backlink_url(
        url="https://pub.example.com/noindex-header",
        destination_url="https://target-site.com/guide",
        settings=test_settings,
        fetcher=fetcher,
    )
    assert x_noindex.is_indexable is False
    assert "X-Robots-Tag" in (x_noindex.non_indexable_reason or "")

    missing = inspect_backlink_url(
        url="https://pub.example.com/gone",
        destination_url="https://target-site.com/guide",
        settings=test_settings,
        fetcher=fetcher,
    )
    assert missing.http_status == 404
    assert missing.backlink_verification_status == "removed"
    assert missing.is_indexable is False

    # Facebook permalink redirecting to profile URL must not be marked verified
    from types import SimpleNamespace

    fb_res = inspect_backlink_url(
        url="https://www.facebook.com/page123/posts/999",
        destination_url="https://target-site.com/guide",
        settings=test_settings,
        fetcher=fetcher,
        platform_key="facebook",
        social_profile=SimpleNamespace(
            profile_url="https://www.facebook.com/page123",
            external_account_id="page123",
        ),
    )
    assert fb_res.backlink_verification_status == "removed"
    assert fb_res.http_accessible is False
    fetcher.close()

    # SSRF private IP blocking
    live_fetcher = SafeHttpFetcher(settings=test_settings)
    ssrf_res = inspect_backlink_url(
        url="http://127.0.0.1/internal",
        destination_url="https://target-site.com/guide",
        settings=test_settings,
        fetcher=live_fetcher,
    )
    live_fetcher.close()
    assert ssrf_res.backlink_verification_status == "verification_failed"
    assert "SSRF" in (ssrf_res.non_indexable_reason or "")


def test_gsc_canonical_mismatch_vs_indexed_and_property_normalization(
    test_settings: Settings,
) -> None:
    assert normalize_gsc_property_url("sc-domain:Example.COM.") == "sc-domain:example.com"
    assert normalize_gsc_property_url("https://Blog.Example.com/en") == "https://blog.example.com/en/"

    try:
        validate_service_account_json('{"type": "authorized_user"}')
    except Exception as exc:
        assert "service_account" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("Expected service_account validation error")

    # Canonical mismatch vs exact URL indexed
    def fake_transport(request: httpx.Request) -> httpx.Response:
        if "oauth2.googleapis.com/token" in str(request.url):
            return httpx.Response(200, json={"access_token": "tok"})
        return httpx.Response(
            200,
            json={
                "inspectionResult": {
                    "inspectionResultLink": "https://search.google.com/search-console/inspect?id=1",
                    "indexStatusResult": {
                        "verdict": "PASS",
                        "coverageState": "Submitted and indexed",
                        "indexingState": "INDEXING_ALLOWED",
                        "robotsTxtState": "ALLOWED",
                        "pageFetchState": "SUCCESSFUL",
                        "googleCanonical": "https://pub.example.com/other-canonical",
                        "userCanonical": "https://pub.example.com/article-1",
                        "lastCrawlTime": "2026-12-06T08:30:00Z",
                    },
                }
            },
        )

    coord = GoogleSearchConsoleCoordinator(
        db=None,  # type: ignore[arg-type]
        settings=test_settings,
        transport=httpx.MockTransport(fake_transport),
    )
    prop = ResolvedGoogleProperty(
        config_id=1,
        website_id=None,
        property_url="sc-domain:pub.example.com",
        property_type="domain",
        auth_mode="oauth",
        oauth_payload={
            "client_id": "cid",
            "client_secret": "csec",
            "refresh_token": "rtok",
        },
    )
    mismatch: GoogleInspectionOutcome = coord.inspect_url(
        prop, "https://pub.example.com/article-1"
    )
    assert mismatch.google_index_status == "canonical_mismatch"
    assert mismatch.google_canonical == "https://pub.example.com/other-canonical"
    assert mismatch.robots_txt_state == "ALLOWED"
    assert mismatch.page_fetch_state == "SUCCESSFUL"

    exact: GoogleInspectionOutcome = coord.inspect_url(
        prop, "https://pub.example.com/other-canonical"
    )
    assert exact.google_index_status == "indexed"
    assert exact.google_request_status is None


def test_backlink_indexing_endpoints_require_auth_and_csrf(
    app: FastAPI,
    auth_client: tuple[TestClient, str],
) -> None:
    app.dependency_overrides[get_backlink_indexing_service] = lambda: Mock()
    anon = TestClient(app)
    assert anon.get("/api/v1/backlink-indexing").status_code == 401
    assert anon.get("/api/v1/indexing-integrations").status_code == 401

    authed, _csrf = auth_client
    assert authed.post("/api/v1/backlink-indexing/run", json={}).status_code == 403
    assert (
        authed.post(
            "/api/v1/indexing-integrations/indexnow",
            json={"name": "Test", "hostname": "blog.example.com"},
        ).status_code
        == 403
    )
    assert anon.post(
        "/api/v1/mediums/1/backlinks",
        json={"website_id": 1, "url": "https://forum.example.org/post-1"},
    ).status_code == 401
    assert authed.post(
        "/api/v1/mediums/1/backlinks",
        json={"website_id": 1, "url": "https://forum.example.org/post-1"},
    ).status_code == 403
    assert authed.post(
        "/api/v1/websites/1/backlink-bank",
        json={"url": "https://forum.example.org/post-1"},
    ).status_code == 403
    assert anon.get("/api/v1/mediums/1/backlink-availability").status_code == 401
    assert anon.patch(
        "/api/v1/backlink-indexing/1",
        json={"url": "https://linktr.ee/brand-updated"},
    ).status_code == 401
    assert authed.patch(
        "/api/v1/backlink-indexing/1",
        json={"url": "https://linktr.ee/brand-updated"},
    ).status_code == 403


def test_simplified_manual_backlink_validation_schemas_and_platform_inference() -> None:
    # Simplified payloads require only URL (and website_id on medium endpoint) and default tier=None
    site_req = BacklinkBankCreateRequest(url="https://blog.example.org/review#top")
    assert site_req.referring_url == "https://blog.example.org/review#top"
    assert site_req.backlink_tier is None
    assert site_req.destination_url is None
    assert site_req.anchor_text is None
    assert site_req.platform_key is None

    med_req = MediumBacklinkCreateRequest(website_id=7, url="https://www.quora.com/answer-1")
    assert med_req.website_id == 7
    assert med_req.referring_url == "https://www.quora.com/answer-1"

    with pytest.raises(ValidationError):
        BacklinkBankCreateRequest()
    with pytest.raises(ValidationError):
        MediumBacklinkCreateRequest(website_id=7)

    # URL normalization and public host checks
    norm, host = validate_manual_backlink_url("  HTTPS://Blog.Example.ORG/post-1#section  ")
    assert norm == "https://blog.example.org/post-1"
    assert host == "blog.example.org"

    for bad_url in (
        "",
        "ftp://example.com/file",
        "javascript:alert(1)",
        "https://localhost/admin",
        "http://127.0.0.1/internal",
        "http://192.168.1.50/post",
        "http://169.254.169.254/latest/meta-data",
        "https://intranet/post",
        "https://user:pass@example.com/post",
        "https://example.com/has space",
    ):
        with pytest.raises(ValidationAppError):
            validate_manual_backlink_url(bad_url)

    assert infer_platform_key_from_host("www.quora.com") == "quora"
    assert infer_platform_key_from_host("linktr.ee") == "linktree"
    assert infer_platform_key_from_host("magly.co") == "magly"
    assert infer_platform_key_from_host("telegra.ph") == "telegraph"
    assert infer_platform_key_from_host("mybrand.wordpress.com") == "wordpress_com"
    assert infer_platform_key_from_host("independent-directory.example.org") == "unclassified"

    edit_req = BacklinkUrlUpdateRequest(url="https://linktr.ee/new-handle")
    assert edit_req.referring_url == "https://linktr.ee/new-handle"
    with pytest.raises(ValidationError):
        BacklinkUrlUpdateRequest()


def test_technical_inspector_discovers_root_site_and_parent_tier_links_without_destination_url(
    test_settings: Settings,
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if url == "https://partner-blog.example.org/tier1-article":
            return httpx.Response(
                200,
                text=(
                    "<html><body><article>"
                    '<a href="https://www.mybrand.com/guides/seo" rel="ugc">SEO Playbook</a>'
                    "</article></body></html>"
                ),
                headers={"content-type": "text/html"},
            )
        if url == "https://bookmark.example.net/tier2-mention":
            return httpx.Response(
                200,
                text=(
                    "<html><body><p>Read more at "
                    '<a href="https://partner-blog.example.org/tier1-article">Partner Review</a>'
                    "</p></body></html>"
                ),
                headers={"content-type": "text/html"},
            )
        if url == "https://unrelated.example.net/no-link":
            return httpx.Response(
                200,
                text='<html><body><a href="https://other-site.example.com/">Other</a></body></html>',
                headers={"content-type": "text/html"},
            )
        return httpx.Response(404)

    fetcher = SafeHttpFetcher(
        settings=test_settings,
        resolver=lambda _host, _port: ["93.184.216.34"],
        transport=httpx.MockTransport(respond),
    )
    try:
        # 1. Direct link to target website domain verifies & infers Tier 1
        t1 = inspect_backlink_url(
            url="https://partner-blog.example.org/tier1-article",
            destination_url=None,
            settings=test_settings,
            fetcher=fetcher,
            root_website_domain="mybrand.com",
        )
        assert t1.backlink_verification_status == "verified"
        assert t1.backlink_found is True
        assert t1.found_destination_url == "https://www.mybrand.com/guides/seo"
        assert t1.found_anchor_text == "SEO Playbook"
        assert t1.found_link_rel == "ugc"
        assert t1.inferred_backlink_tier == "tier_1"
        assert t1.matched_parent_backlink_id is None

        # 2. Link to existing Tier 1 backlink verifies & infers Tier 2 + parent link
        t2 = inspect_backlink_url(
            url="https://bookmark.example.net/tier2-mention",
            destination_url=None,
            settings=test_settings,
            fetcher=fetcher,
            root_website_domain="mybrand.com",
            known_backlink_targets={
                "https://partner-blog.example.org/tier1-article": (101, "tier_1")
            },
        )
        assert t2.backlink_verification_status == "verified"
        assert t2.backlink_found is True
        assert t2.found_destination_url == "https://partner-blog.example.org/tier1-article"
        assert t2.found_anchor_text == "Partner Review"
        assert t2.matched_parent_backlink_id == 101
        assert t2.inferred_backlink_tier == "tier_2"

        # 3. Page without link to root domain or known backlinks stays unclassified & not_found
        missing = inspect_backlink_url(
            url="https://unrelated.example.net/no-link",
            destination_url=None,
            settings=test_settings,
            fetcher=fetcher,
            root_website_domain="mybrand.com",
            known_backlink_targets={
                "https://partner-blog.example.org/tier1-article": (101, "tier_1")
            },
        )
        assert missing.backlink_verification_status == "not_found"
        assert missing.backlink_found is False
        assert missing.inferred_backlink_tier is None
        assert missing.matched_parent_backlink_id is None
    finally:
        fetcher.close()


def test_medium_backlink_endpoint_passes_path_medium_id_and_surfaces_duplicate_conflict(
    app: FastAPI,
    auth_client: tuple[TestClient, str],
) -> None:
    mock_service = Mock()
    mock_service.create_medium_backlink.side_effect = ConflictError(
        DUPLICATE_MANUAL_PLATFORM_MESSAGE
    )
    mock_service.get_medium_backlink_availability.return_value = (
        MediumBacklinkAvailabilityResponse(
            medium_id=42,
            platform_id=13,
            platform_key="linktree",
            platform_name="Linktree",
            category="manual",
            registered_website_ids=[9],
            existing_backlinks=[],
        )
    )
    app.dependency_overrides[get_backlink_indexing_service] = lambda: mock_service

    client, csrf = auth_client
    avail = client.get("/api/v1/mediums/42/backlink-availability")
    assert avail.status_code == 200
    assert avail.json()["registered_website_ids"] == [9]
    assert avail.json()["platform_key"] == "linktree"

    resp = client.post(
        "/api/v1/mediums/42/backlinks",
        headers={"X-CSRF-Token": csrf},
        json={"website_id": 9, "url": "https://linktr.ee/brand-1"},
    )
    assert resp.status_code == 409
    assert resp.json()["detail"] == DUPLICATE_MANUAL_PLATFORM_MESSAGE
    args = mock_service.create_medium_backlink.call_args.args
    assert args[0] == 42
    assert args[1].website_id == 9
    assert args[1].referring_url == "https://linktr.ee/brand-1"

    mock_service.update_backlink_url.side_effect = ConflictError(
        DUPLICATE_MANUAL_PLATFORM_MESSAGE
    )
    patch_resp = client.patch(
        "/api/v1/backlink-indexing/55",
        headers={"X-CSRF-Token": csrf},
        json={"url": "https://linktr.ee/brand-2"},
    )
    assert patch_resp.status_code == 409
    assert patch_resp.json()["detail"] == DUPLICATE_MANUAL_PLATFORM_MESSAGE
