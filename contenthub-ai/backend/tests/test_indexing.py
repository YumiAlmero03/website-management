from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy.dialects import mysql

from app.config import Settings
from app.core.dependencies import get_indexing_service
from app.core.exceptions import ValidationAppError
from app.models.base import utc_now_naive
from app.models.indexing import IndexingJob
from app.models.website import Website
from app.services.indexing_service import IndexingQuotaExceeded, IndexingService


def test_start_builds_mysql_compatible_query_and_dispatches_job(
    test_settings: Settings,
) -> None:
    site = SimpleNamespace(
        id=1,
        gsc_property_url="https://example.com/",
        gsc_property_verified_at=datetime(2026, 11, 28),
        encrypted_gsc_service_account_json="encrypted-test-key",
    )
    content = SimpleNamespace(
        id=23,
        canonical_url="https://example.com/",
        url="https://example.com/article",
        google_index_status="uninspected",
    )
    other_content = SimpleNamespace(
        id=24,
        canonical_url=content.canonical_url,
        url="https://example.com/other-article",
        google_index_status="uninspected",
    )
    active_job_result = SimpleNamespace(scalar_one_or_none=lambda: None)
    eligible_content_result = SimpleNamespace(scalars=lambda: [content, other_content])
    latest_job = SimpleNamespace(
        status="queued",
        progress_count=0,
        requested_count=2,
        processed_count=0,
        indexed_count=0,
        skipped_count=0,
        ready_count=0,
        failed_count=0,
    )
    latest_job_result = SimpleNamespace(scalar_one_or_none=lambda: latest_job)
    db = Mock(spec=["get", "execute", "add", "flush", "commit", "refresh"])
    db.get.return_value = site
    db.execute.side_effect = [
        SimpleNamespace(scalars=lambda: []),
        active_job_result,
        eligible_content_result,
        active_job_result,
        latest_job_result,
    ]
    db.add.side_effect = lambda job: setattr(job, "id", 72)
    dispatched: list[int] = []
    service = IndexingService(
        db=db,
        settings=test_settings,
        health_service=Mock(),
        dispatcher=dispatched.append,
    )

    status = service.start(1)

    eligible_query = db.execute.call_args_list[2].args[0]
    compiled_query = str(eligible_query.compile(dialect=mysql.dialect()))
    assert "NULLS LAST" not in compiled_query
    assert "NULLS FIRST" not in compiled_query
    assert status["state"] == "queued"
    assert status["total"] == 2
    assert dispatched == [72]
    assert content.google_index_status == other_content.google_index_status == "queued"


def test_start_restores_content_if_worker_cannot_be_launched(
    test_settings: Settings,
) -> None:
    content = SimpleNamespace(
        id=23,
        canonical_url="https://example.com/article",
        url="https://example.com/article",
        google_index_status="technical_issue",
    )
    db = Mock(spec=["get", "execute", "add", "flush", "commit", "refresh"])
    db.get.return_value = SimpleNamespace(
        id=1,
        gsc_property_url="https://example.com/",
        gsc_property_verified_at=datetime(2026, 11, 28),
        encrypted_gsc_service_account_json="encrypted-test-key",
    )
    db.execute.side_effect = [
        SimpleNamespace(scalars=lambda: []),
        SimpleNamespace(scalar_one_or_none=lambda: None),
        SimpleNamespace(scalars=lambda: [content]),
    ]
    created_jobs: list[IndexingJob] = []
    db.add.side_effect = created_jobs.append

    def fail_dispatch(_job_id: int) -> None:
        raise OSError("worker executable is unavailable")

    service = IndexingService(
        db=db,
        settings=test_settings,
        health_service=Mock(),
        dispatcher=fail_dispatch,
    )

    try:
        service.start(1)
    except ValidationAppError as exc:
        assert "could not be launched" in exc.detail
    else:
        raise AssertionError("Expected worker launch to fail.")

    assert created_jobs[0].status == "failed"
    assert content.google_index_status == "technical_issue"


def test_start_requires_authorized_search_console_property(test_settings: Settings) -> None:
    db = Mock(spec=["get", "execute"])
    db.get.return_value = SimpleNamespace(id=1, gsc_property_url=None)
    service = IndexingService(
        db=db,
        settings=test_settings,
        health_service=Mock(),
        dispatcher=Mock(),
    )

    try:
        service.start(1)
    except ValidationAppError as exc:
        assert "Search Console property" in exc.detail
    else:
        raise AssertionError("Expected indexing to require a Search Console property.")

    db.execute.assert_not_called()


def test_start_requires_service_account_credentials(test_settings: Settings) -> None:
    db = Mock(spec=["get", "execute"])
    db.get.return_value = SimpleNamespace(
        id=1,
        gsc_property_url="https://example.com/",
        encrypted_gsc_service_account_json=None,
    )
    service = IndexingService(
        db=db,
        settings=test_settings.model_copy(update={"google_service_account_json": ""}),
        health_service=Mock(),
        dispatcher=Mock(),
    )

    try:
        service.start(1)
    except ValidationAppError as exc:
        assert "Upload a Google service-account JSON file" in exc.detail
    else:
        raise AssertionError("Expected indexing to require service-account credentials.")

    db.execute.assert_not_called()


def test_start_requires_successful_google_account_test(test_settings: Settings) -> None:
    db = Mock(spec=["get", "execute"])
    db.get.return_value = SimpleNamespace(
        id=1,
        gsc_property_url="https://example.com/",
        gsc_property_verified_at=None,
        encrypted_gsc_service_account_json="encrypted-test-key",
    )
    service = IndexingService(
        db=db,
        settings=test_settings,
        health_service=Mock(),
        dispatcher=Mock(),
    )

    try:
        service.start(1)
    except ValidationAppError as exc:
        assert "Test the Google service account" in exc.detail
    else:
        raise AssertionError("Expected indexing to require a successful account test.")

    db.execute.assert_not_called()


def test_test_google_account_confirms_property_access_with_mocked_responses(
    test_settings: Settings,
    monkeypatch: Any,
) -> None:
    site = SimpleNamespace(
        id=1,
        gsc_property_url="https://example.com/",
        gsc_property_verified_at=None,
        encrypted_gsc_service_account_json="encrypted-test-key",
    )
    db = Mock(spec=["get", "commit"])
    db.get.return_value = site
    service = IndexingService(db=db, settings=test_settings, health_service=Mock())
    monkeypatch.setattr(
        service,
        "_website_service_account_json",
        lambda _website: json.dumps({
            "type": "service_account",
            "client_email": "indexer@example-project.iam.gserviceaccount.com",
        }),
    )
    monkeypatch.setattr(service, "_get_access_token", lambda _credentials: "mock-index-token")
    response = Mock()
    response.json.return_value = {
        "siteEntry": [
            {"siteUrl": "https://example.com/"},
            {"siteUrl": "sc-domain:other.example"},
        ],
    }
    google_requests: list[tuple[str, dict[str, str], int]] = []

    def fake_get(
        url: str,
        *,
        headers: dict[str, str],
        timeout: int,
    ) -> Mock:
        google_requests.append((url, headers, timeout))
        return response

    monkeypatch.setattr("app.services.indexing_service.httpx.get", fake_get)

    result = service.test_google_account(1)

    assert result["connected"] is True
    assert result["account_email"] == "indexer@example-project.iam.gserviceaccount.com"
    assert result["property_url"] == "https://example.com/"
    assert result["verified_at"] == site.gsc_property_verified_at
    assert google_requests == [
        (
            "https://www.googleapis.com/webmasters/v3/sites",
            {"Authorization": "Bearer mock-index-token"},
            20,
        ),
    ]
    db.commit.assert_called_once_with()


def test_test_google_account_rejects_property_not_accessible(
    test_settings: Settings,
    monkeypatch: Any,
) -> None:
    site = SimpleNamespace(
        id=1,
        gsc_property_url="https://example.com/",
        gsc_property_verified_at=None,
        encrypted_gsc_service_account_json="encrypted-test-key",
    )
    db = Mock(spec=["get", "commit"])
    db.get.return_value = site
    service = IndexingService(db=db, settings=test_settings, health_service=Mock())
    monkeypatch.setattr(
        service,
        "_website_service_account_json",
        lambda _website: json.dumps({
            "client_email": "indexer@example-project.iam.gserviceaccount.com",
        }),
    )
    monkeypatch.setattr(service, "_get_access_token", lambda _credentials: "mock-index-token")
    response = Mock()
    response.json.return_value = {"siteEntry": [{"siteUrl": "https://other.example/"}]}

    def fake_get(*_args: Any, **_kwargs: Any) -> Mock:
        return response

    monkeypatch.setattr("app.services.indexing_service.httpx.get", fake_get)

    try:
        service.test_google_account(1)
    except ValidationAppError as exc:
        assert "cannot access the configured Search Console property" in exc.detail
    else:
        raise AssertionError("Expected inaccessible Search Console property to be rejected.")

    assert site.gsc_property_verified_at is None
    db.commit.assert_not_called()


def test_test_account_route_requires_csrf_and_returns_verification(
    app: Any,
    auth_client: tuple[Any, str],
) -> None:
    client, csrf = auth_client
    verified_at = datetime(2026, 11, 28)
    service = Mock()
    service.test_google_account.return_value = {
        "connected": True,
        "account_email": "indexer@example-project.iam.gserviceaccount.com",
        "property_url": "https://example.com/",
        "verified_at": verified_at,
    }
    app.dependency_overrides[get_indexing_service] = lambda: service

    missing_csrf = client.post("/api/v1/indexing/websites/1/test-account")
    response = client.post(
        "/api/v1/indexing/websites/1/test-account",
        headers={"X-CSRF-Token": csrf},
    )

    assert missing_csrf.status_code == 403
    assert response.status_code == 200
    assert response.json() == {
        "connected": True,
        "account_email": "indexer@example-project.iam.gserviceaccount.com",
        "property_url": "https://example.com/",
        "verified_at": "2026-11-28T00:00:00",
    }
    service.test_google_account.assert_called_once_with(1)


def test_access_token_uses_uploaded_service_account_without_live_requests(
    test_settings: Settings,
    monkeypatch: Any,
) -> None:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_key_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    account_json = json.dumps({
        "type": "service_account",
        "client_email": "indexer@example-project.iam.gserviceaccount.com",
        "private_key": private_key_pem,
        "token_uri": "https://oauth2.googleapis.com/token",
    })
    requests: list[tuple[str, dict[str, str]]] = []

    def fake_post(url: str, *, data: dict[str, str], timeout: int) -> Mock:
        requests.append((url, data))
        response = Mock()
        response.json.return_value = {"access_token": "mock-index-token"}
        return response

    monkeypatch.setattr("app.services.indexing_service.httpx.post", fake_post)
    service = IndexingService(
        db=Mock(),
        settings=test_settings.model_copy(update={"google_service_account_json": ""}),
        health_service=Mock(),
    )

    token = service._get_access_token(account_json)

    encoded_payload = requests[0][1]["assertion"].split(".")[1]
    decoded_payload = base64.urlsafe_b64decode(encoded_payload + "=" * (-len(encoded_payload) % 4))
    jwt_payload = json.loads(decoded_payload)
    assert token == "mock-index-token"
    assert requests[0][0] == "https://oauth2.googleapis.com/token"
    assert jwt_payload["iss"] == "indexer@example-project.iam.gserviceaccount.com"
    assert jwt_payload["scope"] == "https://www.googleapis.com/auth/webmasters.readonly"
    assert jwt_payload["aud"] == "https://oauth2.googleapis.com/token"


def test_execute_job_uses_health_service_resource_check(test_settings: Settings) -> None:
    job = IndexingJob(
        id=1,
        job_uuid="index-job-1",
        website_id=1,
        status="queued",
        requested_count=0,
        processed_count=0,
        indexed_count=0,
        skipped_count=0,
        ready_count=0,
        failed_count=0,
        progress_count=0,
        content_ids_json=[],
        available_at=datetime(2026, 11, 28),
    )
    db = Mock(spec=["get", "execute", "commit", "refresh"])
    db.get.side_effect = [job, SimpleNamespace(id=1)]
    db.execute.return_value = SimpleNamespace(scalars=lambda: [], all=lambda: [])
    health_service = Mock(spec=["get_system_resources"])
    health_service.get_system_resources.return_value = SimpleNamespace(
        guardian_status="normal",
    )
    service = IndexingService(
        db=db,
        settings=test_settings,
        health_service=health_service,
    )

    completed = service.execute_job(1)

    assert completed.status == "completed"
    health_service.get_system_resources.assert_called_once_with()


def test_deferred_indexing_job_waits_until_quota_retry_time(
    test_settings: Settings,
) -> None:
    site = SimpleNamespace(
        id=1,
        gsc_property_url="https://example.com/",
        gsc_property_verified_at=datetime(2026, 11, 28),
        encrypted_gsc_service_account_json="encrypted-test-key",
    )
    active_job = SimpleNamespace(
        status="deferred",
        available_at=utc_now_naive() + timedelta(days=1),
        progress_count=2,
        requested_count=10,
        processed_count=2,
        indexed_count=1,
        skipped_count=1,
        ready_count=0,
        failed_count=0,
    )
    db = Mock(spec=["get", "execute"])
    db.get.return_value = site
    db.execute.side_effect = [
        SimpleNamespace(scalars=lambda: []),
        SimpleNamespace(scalar_one_or_none=lambda: active_job),
        SimpleNamespace(scalar_one_or_none=lambda: active_job),
    ]
    dispatch = Mock()
    service = IndexingService(
        db=db,
        settings=test_settings,
        health_service=Mock(),
        dispatcher=dispatch,
    )

    result = service.start(1)

    assert result["state"] == "deferred"
    dispatch.assert_not_called()
    db.get.assert_called_once_with(Website, 1, with_for_update=True)


def test_index_inspection_quota_defers_job_without_failing_remaining_urls(
    test_settings: Settings,
    monkeypatch: Any,
) -> None:
    content = SimpleNamespace(
        id=23,
        canonical_url="https://example.com/",
        url="https://example.com/article",
        google_index_status="queued",
        google_index_last_attempt_at=None,
    )
    site = SimpleNamespace(
        id=1,
        gsc_property_url="https://example.com/",
        encrypted_gsc_service_account_json="encrypted-test-key",
    )
    job = IndexingJob(
        id=72,
        job_uuid="quota-index-job",
        website_id=1,
        status="queued",
        requested_count=1,
        processed_count=0,
        indexed_count=0,
        skipped_count=0,
        ready_count=0,
        failed_count=0,
        progress_count=0,
        content_ids_json=[23],
        available_at=datetime(2026, 11, 28),
    )
    db = Mock(spec=["get", "execute", "add", "commit", "refresh"])
    db.execute.return_value = SimpleNamespace(scalars=lambda: [])
    db.get.side_effect = [job, site, content]
    health = Mock(spec=["get_system_resources"])
    health.get_system_resources.return_value = SimpleNamespace(guardian_status="normal")
    service = IndexingService(db=db, settings=test_settings, health_service=health)
    monkeypatch.setattr(service, "_website_service_account_json", lambda _site: "credentials")
    monkeypatch.setattr(service, "_get_access_token", lambda _credentials: "inspection-token")
    monkeypatch.setattr(service, "_technical_check", lambda _url: {"status": "ready"})

    def hit_quota(_property: str, url: str, *_args: Any, **_kwargs: Any) -> None:
        assert url == "https://example.com/article"
        raise IndexingQuotaExceeded(900)

    monkeypatch.setattr(service, "_inspect_url", hit_quota)

    result = service.execute_job(72)

    assert result.status == "deferred"
    assert result.failed_count == 0
    assert result.progress_count == 0
    assert result.available_at > datetime(2026, 11, 28)
    assert content.google_index_status == "queued"
    assert db.add.call_args.args[0].inspection_status == "quota_exceeded"
    assert db.add.call_args.args[0].url == content.url


def test_recover_stale_indexing_worker_requeues_job(test_settings: Settings) -> None:
    stale_job = SimpleNamespace(
        status="processing",
        heartbeat_at=datetime(2026, 11, 28),
        started_at=datetime(2026, 11, 28),
        available_at=datetime(2026, 11, 28),
        deferred_reason=None,
    )
    db = Mock(spec=["execute", "commit"])
    db.execute.return_value = SimpleNamespace(scalars=lambda: [stale_job])
    service = IndexingService(db=db, settings=test_settings, health_service=Mock())

    recovered = service.recover_stale_jobs(website_id=1)

    assert recovered == [stale_job]
    assert stale_job.status == "deferred"
    assert stale_job.available_at > datetime(2026, 11, 28)
    assert "Recovered stale worker" in stale_job.deferred_reason
    db.commit.assert_called_once_with()


def test_daily_budget_is_shared_across_websites(test_settings: Settings) -> None:
    db = Mock(spec=["execute", "scalar", "commit"])
    db.scalar.return_value = 50
    db.execute.side_effect = [
        None,
        SimpleNamespace(scalars=lambda: [SimpleNamespace(id=1), SimpleNamespace(id=2)]),
        SimpleNamespace(scalar_one_or_none=lambda: None),
        SimpleNamespace(scalar_one_or_none=lambda: None),
    ]
    service = IndexingService(db=db, settings=test_settings, health_service=Mock())
    limits: list[int] = []

    def start(site_id: int, *, limit: int, attempted_since: datetime) -> None:
        assert attempted_since <= utc_now_naive()
        limits.append(limit)
        service.dispatcher(site_id)

    completed = {
        1: SimpleNamespace(progress_count=25, status="completed"),
        2: SimpleNamespace(progress_count=125, status="completed"),
    }
    service.start = Mock(side_effect=start)
    service.execute_job = Mock(side_effect=completed.__getitem__)
    service.get_status = Mock(return_value={"state": "completed"})
    service._verify_published_backlinks = Mock()

    service.run_daily_indexing(execute_inline=True)

    assert limits == [75, 125]
    assert service._verify_published_backlinks.call_count == 2


def test_submit_routes_require_csrf_and_forward_website_schedule_flags(
    app: Any,
    auth_client: tuple[Any, str],
) -> None:
    client, csrf = auth_client
    ran_at = datetime(2026, 12, 3, 11, 30)
    service = Mock()
    service.submit_website_to_google.return_value = {
        "website_id": 1,
        "status": "completed",
        "urls_targeted": 3,
        "urls_submitted": 3,
        "urls_failed": 0,
        "urls_skipped": 0,
        "sitemaps_submitted": 1,
        "sitemaps_failed": 0,
        "sitemap_urls": ["https://example.com/sitemap_index.xml"],
        "permission_denied": False,
        "quota_exceeded": False,
        "message": "Submitted 3/3 URL(s) via Google Indexing API.",
        "ran_at": ran_at,
    }
    service.run_scheduled_google_submissions.return_value = {
        "evaluated": 1,
        "ran": 1,
        "skipped": 0,
        "failed": 0,
        "total_urls_submitted": 3,
        "total_sitemaps_submitted": 1,
        "websites": [],
    }
    app.dependency_overrides[get_indexing_service] = lambda: service

    missing_csrf = client.post("/api/v1/indexing/websites/1/submit")
    sub_res = client.post(
        "/api/v1/indexing/websites/1/submit",
        headers={"X-CSRF-Token": csrf},
    )
    sched_res = client.post(
        "/api/v1/indexing/submit-scheduled?force=true",
        headers={"X-CSRF-Token": csrf},
    )

    assert missing_csrf.status_code == 403
    assert sub_res.status_code == 200
    assert sub_res.json()["urls_submitted"] == 3
    assert sub_res.json()["sitemaps_submitted"] == 1
    assert sched_res.status_code == 200
    assert sched_res.json()["ran"] == 1
    service.submit_website_to_google.assert_called_once_with(1)
    service.run_scheduled_google_submissions.assert_called_once_with(force=True)
