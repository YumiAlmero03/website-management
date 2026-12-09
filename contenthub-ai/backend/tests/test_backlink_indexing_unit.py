from __future__ import annotations

from unittest.mock import Mock

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.core.dependencies import get_backlink_indexing_service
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
