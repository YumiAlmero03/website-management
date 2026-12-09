from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.dialects import mysql

from app.config import Settings
from app.services.indexing_service import IndexingService, google_index_classification

SITE_URL = "https://example.com/"
ARTICLE_URL = f"{SITE_URL}article"
NEGATIVE_RESULT = {"verdict": "NEUTRAL", "coverageState": "Discovered - currently not indexed"}
INDEXED_RESULT = {"verdict": "PASS", "coverageState": "Submitted and indexed"}


@pytest.mark.parametrize(
    ("index_result", "expected"),
    [
        (NEGATIVE_RESULT, "not_indexed"),
        ({"verdict": "NEUTRAL", "coverageState": "Crawled – currently not indexed"}, "not_indexed"),
        ({"verdict": "NEUTRAL", "coverageState": "URL is unknown to Google"}, "not_indexed"),
        ({"verdict": "NEUTRAL", "coverageState": "URL is not on Google"}, "unknown"),
        ({"verdict": "NEUTRAL"}, "unknown"),
        ({"coverageState": NEGATIVE_RESULT["coverageState"]}, "unknown"),
        ({"verdict": "PASS", "coverageState": NEGATIVE_RESULT["coverageState"]}, "unknown"),
        ({"verdict": "PARTIAL", "coverageState": NEGATIVE_RESULT["coverageState"]}, "unknown"),
        ({"verdict": "FAIL", "coverageState": "Excluded by ‘noindex’ tag"}, "ineligible"),
        ({**NEGATIVE_RESULT, "indexingState": "BLOCKED_BY_HTTP_HEADER"}, "ineligible"),
        ({**NEGATIVE_RESULT, "pageFetchState": "NOT_FOUND"}, "ineligible"),
        ({**NEGATIVE_RESULT, "robotsTxtState": "DISALLOWED"}, "ineligible"),
        ({**NEGATIVE_RESULT, "googleCanonical": SITE_URL}, "ineligible"),
        ({**NEGATIVE_RESULT, "userCanonical": SITE_URL}, "ineligible"),
        ({**INDEXED_RESULT, "userCanonical": SITE_URL}, "indexed"),
        ({**INDEXED_RESULT, "googleCanonical": SITE_URL}, "ineligible"),
    ],
)
def test_google_index_classification(index_result: dict[str, str], expected: str) -> None:
    assert google_index_classification(index_result, inspection_url=ARTICLE_URL) == expected


@pytest.mark.parametrize("include_confirmed", [False, True])
def test_daily_submission_uses_confirmed_exact_urls_and_keeps_sitemaps_independent(
    test_settings: Settings, include_confirmed: bool,
) -> None:
    site = SimpleNamespace(
        id=1,
        name="Example",
        gsc_property_url=SITE_URL,
        gsc_property_verified_at=datetime(2026, 12, 8),
        encrypted_gsc_service_account_json="unused by mocked client",
        google_index_auto_submit=True,
        google_index_submit_hour=11,
        google_index_submit_minute=0,
        google_index_daily_limit=10,
        google_index_submit_sitemap=True,
        google_index_last_submitted_at=None,
    )

    def content_row(
        content_id: int, url: str, index_result: dict[str, str], *, canonical: str | None = None,
    ) -> SimpleNamespace:
        return SimpleNamespace(
            id=content_id,
            url=url,
            canonical_url=canonical or url,
            google_index_inspection_json={"inspectionResult": {"indexStatusResult": index_result}},
        )

    rows = [
        content_row(1, f"{SITE_URL}no-result", {}),
        content_row(2, f"{SITE_URL}already-indexed", INDEXED_RESULT),
        content_row(3, f"{SITE_URL}blocked", {
            **NEGATIVE_RESULT, "indexingState": "BLOCKED_BY_META_TAG",
        }),
        content_row(4, f"{SITE_URL}variant", NEGATIVE_RESULT, canonical=SITE_URL),
        content_row(5, "https://example.net/elsewhere", NEGATIVE_RESULT),
    ]
    if include_confirmed:
        rows.append(content_row(6, ARTICLE_URL, NEGATIVE_RESULT))

    db = Mock()
    db.get.return_value = site
    db.scalar.return_value = 0
    db.scalars.side_effect = [[site], rows]
    health_service = Mock()
    health_service.get_system_resources.return_value.guardian_status = "normal"
    service = IndexingService(db=db, settings=test_settings, health_service=health_service)
    sitemap_url = f"{SITE_URL}sitemap.xml"
    service._website_service_account_json = Mock(return_value="mocked credentials")
    service._get_access_token = Mock(return_value="mocked token")
    service._publish_url_notification = Mock(return_value={})
    service._discover_website_sitemaps = Mock(return_value=[sitemap_url])
    service._submit_sitemap = Mock(return_value=204)

    result = service.run_scheduled_google_submissions(now_utc=datetime(2026, 12, 9, 3, tzinfo=UTC))

    assert result["ran"] == 1
    assert result["total_urls_submitted"] == int(include_confirmed)
    assert result["total_sitemaps_submitted"] == 1
    assert [call.args[0] for call in service._publish_url_notification.call_args_list] == (
        [ARTICLE_URL] if include_confirmed else []
    )
    assert service._submit_sitemap.call_args.args == (SITE_URL, sitemap_url, "mocked credentials")

    targets = db.scalars.call_args_list[1].args[0]
    sql = str(targets.compile(dialect=mysql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "website_contents.extraction_status = 'extracted'" in sql
    assert "website_contents.google_index_status IN ('ready_to_request', 'not_indexed')" in sql
    assert "indexing_history.outcome = 'ready'" in sql
    exact_url_match = (
        "CAST(indexing_history.url AS BINARY) = CAST(trim(website_contents.url) AS BINARY)"
    )
    assert exact_url_match in sql
    assert "indexing_history.created_at > website_contents.google_index_last_submitted_at" in sql
