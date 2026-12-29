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


def test_telegraph_medium_disambiguates_duplicate_profile_names_and_recovers_dns_errors() -> None:
    from types import SimpleNamespace

    from app.core.exceptions import ValidationAppError
    from app.services.editorial.article_publishing_service import ArticlePublishingService

    existing_profiles: list[SimpleNamespace] = [
        SimpleNamespace(
            id=1,
            website_id=7,
            medium_id=10,
            platform="telegraph",
            name="Raze Telegraph",
            destination_url="https://telegra.ph",
            api_url=None,
            account_id=None,
            encrypted_credentials=None,
            settings_json={"short_name": "Raze Telegraph"},
            enabled=False,
            auto_publish_enabled=False,
            connection_status="not_tested",
            last_verified_at=None,
            created_at=utc_now_naive(),
            updated_at=utc_now_naive(),
        )
    ]

    repo = _EditorialRepo(platform="telegraph", credentials={})

    def get_profile_for_medium(medium_id: int):
        return next((p for p in existing_profiles if p.medium_id == medium_id), None)

    def get_profile_by_id(profile_id: int):
        return next((p for p in existing_profiles if p.id == profile_id), None)

    def profile_name_exists(
        website_id: int,
        platform: str,
        name: str,
        *,
        exclude_profile_id: int | None = None,
    ) -> bool:
        target = name.strip().lower()
        return any(
            p.website_id == website_id
            and p.platform == platform
            and p.name.strip().lower() == target
            and (exclude_profile_id is None or p.id != exclude_profile_id)
            for p in existing_profiles
        )

    def create_profile(data: dict):
        if profile_name_exists(data["website_id"], data["platform"], data["name"]):
            raise ConflictError("Duplicate profile name")
        created = SimpleNamespace(
            id=len(existing_profiles) + 1,
            created_at=utc_now_naive(),
            updated_at=utc_now_naive(),
            **data,
        )
        existing_profiles.append(created)
        return created

    def get_profile(website_id: int, profile_id: int):
        return get_profile_by_id(profile_id)

    def update_profile(profile, data: dict):
        for key, value in data.items():
            setattr(profile, key, value)
        return profile

    def claim(profile_id: int):
        profile = get_profile_by_id(profile_id)
        assert profile is not None
        if profile.connection_status == "account_creation_pending":
            raise ConflictError("Already pending")
        profile.connection_status = "account_creation_pending"
        return profile

    repo.get_profile_for_medium = get_profile_for_medium
    repo.get_profile_by_id = get_profile_by_id
    repo.profile_name_exists = profile_name_exists
    repo.create_profile = create_profile
    repo.get_profile = get_profile
    repo.update_profile = update_profile
    repo.claim_telegraph_account_creation = claim

    medium = SimpleNamespace(
        id=11,
        account_name="raze telegraph",
        category="editorial",
        platform_key="telegraph",
        is_archived=False,
    )
    fake_medium_service = SimpleNamespace(
        repo=SimpleNamespace(active_website_ids=lambda: [7]),
        get_medium=lambda _mid: medium,
        validate_assignment=lambda *_args, **_kwargs: medium,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/createAccount":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": {"short_name": "raze telegraph", "access_token": "d" * 60},
                },
            )
        if request.url.path == "/getAccountInfo":
            return httpx.Response(
                200,
                json={"ok": True, "result": {"short_name": "raze telegraph"}},
            )
        return httpx.Response(404)

    service = _service(repo, httpx.MockTransport(handler))
    service.medium_service = fake_medium_service

    created = service.create_telegraph_medium_account(11)
    assert created.name == "raze telegraph (#11)"
    assert created.connection_status == "connected"
    assert created.enabled is True

    configured = service.configure_telegraph_medium(11, {"author_name": "Editorial Desk"})
    assert configured.name == "raze telegraph (#11)"
    assert configured.settings_json["author_name"] == "Editorial Desk"

    # Pre-send ValidationAppError (e.g. DNS failure) resets account_creation_pending back to error
    failing_profile = create_profile(
        {
            "website_id": 7,
            "medium_id": 12,
            "platform": "telegraph",
            "name": "Transient Telegraph",
            "destination_url": "https://telegra.ph",
            "api_url": None,
            "account_id": None,
            "encrypted_credentials": None,
            "settings_json": {"short_name": "Transient"},
            "enabled": False,
            "auto_publish_enabled": False,
            "connection_status": "not_tested",
            "last_verified_at": None,
        }
    )

    def raise_dns(*_args, **_kwargs):
        raise ValidationAppError("DNS resolution failed for 'api.telegra.ph'.")

    service._telegraph_request = raise_dns  # type: ignore[method-assign]
    with pytest.raises(ValidationAppError, match="DNS resolution failed"):
        service.create_telegraph_account(7, failing_profile.id)
    assert failing_profile.connection_status == "error"
    assert isinstance(service, ArticlePublishingService)


def test_sqlalchemy_error_handler_distinguishes_integrity_conflicts() -> None:
    import asyncio

    from sqlalchemy.exc import DataError, IntegrityError, OperationalError
    from starlette.requests import Request

    from app.main import create_app

    app = create_app()
    handler = None
    for exc_type, fn in app.exception_handlers.items():
        if getattr(exc_type, "__name__", "") == "SQLAlchemyError":
            handler = fn
            break
    assert handler is not None

    req = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/mediums/9/telegraph/create-account",
            "headers": [],
        }
    )

    conflict_resp = asyncio.run(
        handler(req, IntegrityError("INSERT ...", {}, Exception("Duplicate entry")))
    )
    assert conflict_resp.status_code == 409
    assert json.loads(conflict_resp.body)["code"] == "DATABASE_CONFLICT"

    data_resp = asyncio.run(
        handler(req, DataError("UPDATE ...", {}, Exception("Data too long for column")))
    )
    assert data_resp.status_code == 422
    assert json.loads(data_resp.body)["code"] == "DATABASE_DATA_ERROR"

    unavailable_resp = asyncio.run(
        handler(req, OperationalError("SELECT 1", {}, Exception("Lost connection")))
    )
    assert unavailable_resp.status_code == 503
    assert json.loads(unavailable_resp.body)["code"] == "DATABASE_UNAVAILABLE"

    for errno, expected in [
        (1054, "DATABASE_SCHEMA_MISMATCH"),
        (1146, "DATABASE_SCHEMA_MISMATCH"),
        (1045, "DATABASE_CONFIGURATION_ERROR"),
    ]:
        response = asyncio.run(handler(req, OperationalError(
            "SELECT ...", {}, Exception(errno, "private database values"),
        )))
        body = json.loads(response.body)
        assert body["code"] == expected
        assert "Reopen the medium" in body["detail"]
        assert "private database values" not in body["detail"]


def test_editorial_topic_can_reassign_posting_medium_when_unpublished() -> None:
    from types import SimpleNamespace

    from app.services.editorial.editorial_service import EditorialService

    topic = SimpleNamespace(
        id=44,
        website_id=7,
        plan_id=1,
        medium_id=10,
        reservation_id=501,
        post_type="backlink_post",
        content_source_id=None,
        source_item_id=None,
        title="Best Slots Guide",
        focus_keyphrase="best slots guide",
        target_publish_at=utc_now_naive() + timedelta(days=1),
        target_url="https://example.com/slots",
        target_platform="manual",
        brief_json={},
        status="planned",
    )
    article = SimpleNamespace(id=88, status="approved")

    reassigned_calls: list[dict] = []

    class _FakeMediums:
        def validate_assignment(self, medium_id: int, website_id: int, expected_category=None):
            assert medium_id == 20 and website_id == 7 and expected_category == "editorial"

        def get_medium(self, medium_id: int):
            return SimpleNamespace(id=medium_id, platform_key="telegraph")

        def reassign_reservation_medium(self, **kwargs):
            reassigned_calls.append(kwargs)
            return SimpleNamespace(
                id=902,
                medium_id=kwargs["new_medium_id"],
                post_type="backlink_post",
                scheduled_at=kwargs["scheduled_at"],
            )

    class _FakeRepo:
        def get_topic(self, website_id: int, topic_id: int, *, for_update: bool = False):
            return topic if (website_id == 7 and topic_id == 44) else None

        def get_article_for_topic(self, website_id: int, topic_id: int):
            return article

        def list_publication_records(self, article_id: int):
            return []

        def list_publication_jobs_for_article(self, article_id: int):
            return []

        def update_topic(self, row, updates: dict):
            for key, value in updates.items():
                setattr(row, key, value)
            return row

    service = EditorialService.__new__(EditorialService)
    service.editorial_repo = _FakeRepo()  # type: ignore[assignment]
    service.medium_service = _FakeMediums()  # type: ignore[assignment]
    service.ai_generation_service = None

    updated = service.update_topic(7, 44, {"medium_id": 20})
    assert updated.medium_id == 20
    assert updated.reservation_id == 902
    assert updated.target_platform == "telegraph"
    assert len(reassigned_calls) == 1
    assert reassigned_calls[0]["old_medium_id"] == 10
    assert reassigned_calls[0]["new_medium_id"] == 20

    # Published article blocks medium reassignment
    article.status = "published"
    with pytest.raises(ConflictError, match="already published"):
        service.update_topic(7, 44, {"medium_id": 21})
