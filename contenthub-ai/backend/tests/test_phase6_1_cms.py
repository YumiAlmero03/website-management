import json
from datetime import timedelta
from urllib.parse import parse_qs

import httpx
import pytest

from app.core.exceptions import ConflictError, ValidationAppError
from app.core.security import encrypt_secret
from app.models.base import utc_now_naive
from app.services.editorial.telegraph import page_content
from tests.test_phase5_article_publishing import _EditorialRepo, _service, _verified_profile


def test_telegraph_keeps_drafts_local_and_updates_an_approved_page() -> None:
    requests: list[tuple[str, dict[str, list[str]]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.telegra.ph" and not request.url.query
        form = parse_qs(request.content.decode())
        requests.append((request.url.path, form))
        if request.url.path == "/getAccountInfo":
            return httpx.Response(200, json={"ok": True, "result": {"short_name": "QA"}})
        return httpx.Response(
            200,
            json={
                "ok": True,
                "result": {"path": "qa-12-03", "url": "https://telegra.ph/qa-12-03"},
            },
        )

    repo = _EditorialRepo(platform="telegraph", credentials={})
    service = _service(repo, httpx.MockTransport(handler))
    repo.profile.encrypted_credentials = encrypt_secret(
        json.dumps({"access_token": "mock-telegraph-secret"}),
        service.settings.app_encryption_key,
    )
    repo.profile.settings_json = {"author_name": "QA Writer", "token": "hidden-legacy-value"}
    _verified_profile(service, repo)
    assert service.list_profiles(7)[0].settings_json == {"author_name": "QA Writer"}
    with pytest.raises(ValidationAppError, match="drafts stay"):
        service.enqueue_publication(7, 3, 12, requested_status="draft", dispatch=False)
    assert [path for path, _ in requests] == ["/getAccountInfo"]

    queued = service.enqueue_publication(7, 3, 12, requested_status="publish", dispatch=False)
    repo.article.body_html = "<p>Edited while queued.</p>"
    assert service.execute_job(queued.job.id).status == "failed"
    assert len(requests) == 1

    repo.article.status = "draft"
    with pytest.raises(ConflictError, match="Approve"):
        service.enqueue_publication(7, 3, 12, requested_status="publish", dispatch=False)
    repo.article.status = "approved"
    queued = service.enqueue_publication(7, 3, 12, requested_status="publish", dispatch=False)
    assert service.execute_job(queued.job.id).status == "completed"
    assert repo.records[-1].published_url == "https://telegra.ph/qa-12-03"
    assert requests[-1][0] == "/createPage"
    assert json.loads(requests[-1][1]["content"][0]) == [
        {
            "tag": "p",
            "children": ["Edited while queued."],
        }
    ]

    repo.article.status = "approved"
    repo.article.body_html = "<h2>Update</h2><p>A revised approved page.</p>"
    queued = service.enqueue_publication(7, 3, 12, requested_status="publish", dispatch=False)
    assert service.execute_job(queued.job.id).status == "completed"
    assert requests[-1][0] == "/editPage/qa-12-03"


def test_blogger_reuses_the_existing_draft_when_publishing() -> None:
    mutations: list[tuple[str, str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "mock"})
        if request.url.path.endswith("/users/self/blogs"):
            return httpx.Response(200, json={"items": [{"id": "123456789", "name": "Demo"}]})
        mutations.append((request.method, request.url.path, request.url.params.get("isDraft")))
        return httpx.Response(
            200,
            json={
                "id": "73",
                "url": "https://example.blogspot.com/approved-article.html",
            },
        )

    repo = _EditorialRepo(platform="blogger", credentials={})
    service = _service(repo, httpx.MockTransport(handler))
    _verified_profile(service, repo)
    draft = service.enqueue_publication(7, 3, 12, requested_status="draft", dispatch=False)
    assert service.execute_job(draft.job.id).status == "completed"
    publish = service.enqueue_publication(7, 3, 12, requested_status="publish", dispatch=False)
    assert service.execute_job(publish.job.id).status == "completed"
    assert mutations == [
        ("POST", "/blogger/v3/blogs/123456789/posts", "true"),
        ("PUT", "/blogger/v3/blogs/123456789/posts/73", None),
        ("POST", "/blogger/v3/blogs/123456789/posts/73/publish", None),
    ]


def test_telegraph_inline_spacing_and_auto_publish_scheduling() -> None:
    nodes_json = page_content("<p><em>Hello</em> <strong>World</strong></p>")
    assert json.loads(nodes_json) == [
        {
            "tag": "p",
            "children": [
                {"tag": "em", "children": ["Hello"]},
                " ",
                {"tag": "strong", "children": ["World"]},
            ],
        }
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/getAccountInfo":
            return httpx.Response(200, json={"ok": True, "result": {"short_name": "Auto"}})
        return httpx.Response(
            200,
            json={
                "ok": True,
                "result": {"path": "auto-12-03", "url": "https://telegra.ph/auto-12-03"},
            },
        )

    repo = _EditorialRepo(platform="telegraph", credentials={})
    repo.list_due_publication_jobs = lambda *, limit=10, platform=None: [
        job
        for job in repo.jobs.values()
        if job.status == "queued" and job.available_at <= utc_now_naive()
    ][:limit]
    service = _service(repo, httpx.MockTransport(handler))
    repo.profile.encrypted_credentials = encrypt_secret(
        json.dumps({"access_token": "telegraph-secret-token"}),
        service.settings.app_encryption_key,
    )

    with pytest.raises(ConflictError, match="Test the Telegraph connection"):
        service.update_profile(7, repo.profile.id, {"auto_publish_enabled": True})

    _verified_profile(service, repo)
    updated = service.update_profile(7, repo.profile.id, {"auto_publish_enabled": True})
    assert updated.auto_publish_enabled is True

    future_at = utc_now_naive() + timedelta(hours=2)
    scheduled = service.enqueue_publication(
        7,
        3,
        repo.profile.id,
        requested_status="publish",
        available_at=future_at,
        dispatch=True,
    )
    assert scheduled.job.status == "queued"
    assert scheduled.job.available_at > utc_now_naive()
    assert service.run_due_jobs(platform="telegraph") == []

    # Simulate slot becoming due
    repo.jobs[scheduled.job.id].available_at = utc_now_naive() - timedelta(minutes=1)
    ran = service.run_due_jobs(platform="telegraph")
    assert len(ran) == 1
    assert ran[0].status == "completed"
    assert repo.records[-1].published_url == "https://telegra.ph/auto-12-03"
    assert repo.article.status == "published"

    disabled = service.update_profile(7, repo.profile.id, {"enabled": False})
    assert disabled.auto_publish_enabled is False


def test_telegraph_token_normalization_clear_errors_and_error_state_recovery() -> None:
    from app.core.exceptions import ValidationAppError
    from app.services.editorial.article_publishing_service import ArticlePublishingService

    # Rejects Telegraph auth_url (including JSON-escaped slashes)
    with pytest.raises(ValidationAppError, match="auth_url"):
        ArticlePublishingService._normalize_telegraph_token(
            r"https:\/\/edit.telegra.ph\/auth\/sampleToken12345"
        )
    with pytest.raises(ValidationAppError, match="auth_url"):
        ArticlePublishingService._normalize_telegraph_token(
            "https://edit.telegra.ph/auth/sampleToken12345"
        )

    # Extracts access_token from pasted Telegraph createAccount JSON or access_token= prefix
    pasted_json = json.dumps(
        {
            "ok": True,
            "result": {
                "short_name": "Raze",
                "access_token": "a" * 60,
                "auth_url": "https://edit.telegra.ph/auth/xyz",
            },
        }
    )
    assert ArticlePublishingService._normalize_telegraph_token(pasted_json) == "a" * 60
    assert (
        ArticlePublishingService._normalize_telegraph_token(f'access_token="{"b" * 60}"')
        == "b" * 60
    )

    # Testing a profile with a previously saved auth_url surfaces an actionable message
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/getAccountInfo":
            return httpx.Response(200, json={"ok": False, "error": "ACCESS_TOKEN_INVALID"})
        if request.url.path == "/createAccount":
            return httpx.Response(
                200,
                json={"ok": True, "result": {"short_name": "Raze", "access_token": "c" * 60}},
            )
        return httpx.Response(404)

    repo = _EditorialRepo(platform="telegraph", credentials={})
    service = _service(repo, httpx.MockTransport(handler))
    repo.profile.encrypted_credentials = encrypt_secret(
        json.dumps({"access_token": r"https:\/\/edit.telegra.ph\/auth\/badlink"}),
        service.settings.app_encryption_key,
    )

    with pytest.raises(ValidationAppError, match="auth_url.*ACCESS_TOKEN_INVALID"):
        service.test_profile(7, repo.profile.id)
    assert repo.profile.connection_status == "error"

    # Error-state profile can recover cleanly by creating a fresh Telegraph account
    def claim_if_recoverable(_profile_id: int):
        if repo.profile.encrypted_credentials and repo.profile.connection_status != "error":
            raise ConflictError("Already exists")
        repo.profile.connection_status = "account_creation_pending"
        return repo.profile

    repo.claim_telegraph_account_creation = claim_if_recoverable
    recreated = service.create_telegraph_account(7, repo.profile.id)
    assert recreated.has_credentials is True
    assert recreated.connection_status == "not_tested"
