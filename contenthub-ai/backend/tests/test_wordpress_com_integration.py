from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.core.dependencies import require_admin, require_csrf
from app.core.exceptions import ConflictError, ValidationAppError
from app.core.security import decrypt_secret, encrypt_secret, hash_token
from app.main import create_app
from app.models.base import utc_now_naive
from app.routers import wordpress_com as wp_router
from app.schemas.editorial import ArticlePublicationResponse
from app.services.editorial.article_publishing_service import (
    ArticlePublisherHttpClient,
    ArticlePublishingService,
)
from app.services.editorial.editorial_service import EditorialService
from app.services.publishers.base import classify_http_failure, parse_retry_after
from app.services.publishers.exceptions import PublisherError
from app.services.settings_service import SettingsService
from app.services.wordpress_com_service import WP_SCOPES, WordPressComService


class _MemorySettingsRepo:
    def __init__(self) -> None:
        self.rows: dict[str, SimpleNamespace] = {}

    def list_all(self) -> list[SimpleNamespace]:
        return list(self.rows.values())

    def get_by_key(self, key: str) -> SimpleNamespace | None:
        return self.rows.get(key)

    def upsert(
        self,
        *,
        key: str,
        category: str,
        value_json: Any,
        encrypted_value: str | None,
        is_secret: bool,
        description: str | None,
        updated_by: int | None,
        value_type: str = "string",
    ) -> SimpleNamespace:
        row = SimpleNamespace(
            setting_key=key,
            key=key,
            category=category,
            value_type=value_type,
            value_json=value_json,
            encrypted_value=encrypted_value,
            is_secret=is_secret,
            description=description,
            updated_by=updated_by,
            updated_at=utc_now_naive(),
        )
        self.rows[key] = row
        return row

    upsert_setting = upsert


class _MemoryOAuthDb:
    def __init__(self) -> None:
        self.states: list[Any] = []
        self.records: list[Any] = []
        self.commits = 0
        self.rollbacks = 0
        self._next_id = 1

    def add(self, obj: Any) -> None:
        if getattr(obj, "id", None) is None:
            obj.id = self._next_id
            self._next_id += 1
        self.states.append(obj)

    def scalar(self, statement: Any) -> Any:
        text = str(statement)
        params = statement.compile().params
        if "wordpress_oauth_states" in text:
            state_hash = next(iter(params.values()), None)
            return next((row for row in self.states if row.state_hash == state_hash), None)
        if "article_publication_records" in text:
            published = [r.published_at for r in self.records if r.status == "published"]
            return max(published) if published else None
        return None

    def query(self, _model: Any) -> Any:
        db = self

        class _Query:
            def __init__(self) -> None:
                self._target_id: int | None = None

            def filter(self, expr: Any) -> _Query:
                self._target_id = getattr(expr.right, "value", None)
                return self

            def update(self, values: dict[str, Any]) -> int:
                count = 0
                for row in db.states:
                    if self._target_id is None or row.id == self._target_id:
                        for key, val in values.items():
                            setattr(row, key, val)
                        count += 1
                return count

        return _Query()

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1


class _MemoryEditorialRepo:
    def __init__(self, key: str) -> None:
        self.key = key
        self.article = SimpleNamespace(
            id=3,
            website_id=7,
            topic_id=9,
            title="Approved Guide",
            slug="approved-guide",
            focus_keyphrase="sports guide",
            seo_title="Custom SEO Title",
            body_html=(
                '<h1>Approved Guide</h1>'
                '<p>Read <a href="https://example.com/tips">our tips</a>.</p>'
            ),
            meta_description="Helpful guide summary.",
            status="approved",
        )
        self.topic = SimpleNamespace(
            id=9,
            website_id=7,
            medium_id=6,
            reservation_id=44,
            status="approved",
            target_publish_at=None,
        )
        self.profile: Any = None
        self.jobs: dict[int, SimpleNamespace] = {}
        self.records: list[SimpleNamespace] = []
        self._next_job_id = 1
        self._next_record_id = 1
        self._next_profile_id = 12

    def get_profile_for_medium(self, medium_id: int) -> Any:
        if self.profile and self.profile.medium_id == medium_id:
            return self.profile
        return None

    def get_profile(self, website_id: int, profile_id: int) -> Any:
        if self.profile and self.profile.id == profile_id:
            return self.profile
        return None

    def get_profile_by_id(self, profile_id: int) -> Any:
        if self.profile and self.profile.id == profile_id:
            return self.profile
        return None

    def create_profile(self, data: dict[str, Any]) -> Any:
        self.profile = SimpleNamespace(
            id=self._next_profile_id,
            created_at=utc_now_naive(),
            updated_at=utc_now_naive(),
            **data,
        )
        self._next_profile_id += 1
        return self.profile

    def update_profile(self, profile: Any, data: dict[str, Any]) -> Any:
        for key, value in data.items():
            setattr(profile, key, value)
        return profile

    def get_article(self, website_id: int, article_id: int) -> Any:
        return self.article if website_id == 7 and article_id == self.article.id else None

    def get_article_by_id(self, article_id: int) -> Any:
        return self.article if article_id == self.article.id else None

    def save_article(self, article: Any, data: dict[str, Any], **_kwargs: Any) -> Any:
        for key, value in data.items():
            setattr(article, key, value)
        return article

    def get_topic(self, _website_id: int, _topic_id: int) -> Any:
        return self.topic

    def update_topic(self, topic: Any, data: dict[str, Any], *, commit: bool = True) -> Any:
        for key, value in data.items():
            setattr(topic, key, value)
        return topic

    def topic_reference_is_current(self, _topic: Any) -> bool:
        return True

    def list_publication_records(self, article_id: int) -> list[Any]:
        return [r for r in self.records if r.article_id == article_id]

    def get_publication_record(self, record_id: int) -> Any:
        return next((r for r in self.records if r.id == record_id), None)

    def create_publication_record(self, data: dict[str, Any], *, commit: bool = True) -> Any:
        row = SimpleNamespace(id=self._next_record_id, **data)
        self._next_record_id += 1
        self.records.append(row)
        return row

    def get_publication_record_by_idempotency_key(self, key: str) -> Any:
        return next((r for r in self.records if r.idempotency_key == key), None)

    def update_publication_record(
        self, record: Any, data: dict[str, Any], *, commit: bool = True
    ) -> Any:
        for key, value in data.items():
            setattr(record, key, value)
        return record

    def list_scheduled_publication_records(
        self, *, platform: str, due_before: datetime, limit: int = 100
    ) -> list[Any]:
        return [
            r
            for r in self.records
            if r.platform == platform
            and r.status == "scheduled"
            and r.scheduled_at is not None
            and r.scheduled_at <= due_before
        ][:limit]

    def has_active_publication_job(self, article_id: int, profile_id: int) -> bool:
        return any(
            j.article_id == article_id
            and j.profile_id == profile_id
            and j.status in {"queued", "processing", "verification_required"}
            for j in self.jobs.values()
        )

    def get_publication_job_by_idempotency_key(self, key: str) -> Any:
        return next((j for j in self.jobs.values() if j.idempotency_key == key), None)

    def create_publication_job(self, data: dict[str, Any], *, commit: bool = True) -> Any:
        job = SimpleNamespace(id=self._next_job_id, **data)
        self.jobs[job.id] = job
        self._next_job_id += 1
        return job

    def get_publication_job(self, job_id: int) -> Any:
        return self.jobs.get(job_id)

    def claim_publication_job(self, job_id: int, *, stale_before: datetime) -> Any:
        job = self.jobs.get(job_id)
        if job is None or job.status != "queued":
            return None
        job.status = "processing"
        job.attempts += 1
        job.started_at = utc_now_naive()
        return job

    def update_publication_job(
        self, job: Any, data: dict[str, Any], *, commit: bool = True
    ) -> Any:
        for key, value in data.items():
            setattr(job, key, value)
        return job

    def list_due_publication_jobs(
        self, *, limit: int = 10, platform: str | None = None
    ) -> list[Any]:
        now = utc_now_naive()
        return [
            j
            for j in self.jobs.values()
            if j.status == "queued" and j.available_at <= now
        ][:limit]

    def rollback_publication(self) -> None:
        return None


class _StubMediumService:
    def __init__(self, *, limit_error: Exception | None = None) -> None:
        self.limit_error = limit_error
        self.transitions: list[tuple[int, int, str]] = []
        self.reservation = SimpleNamespace(id=44, medium_id=6, status="reserved")
        self.repo = SimpleNamespace(active_website_ids=lambda: [7])

    def get_medium(self, medium_id: int) -> Any:
        return SimpleNamespace(
            id=medium_id,
            account_name=f"Editorial WP Blog {medium_id}",
            category="editorial",
            platform_key="wordpress_com",
            profile_url=f"https://editorial-{medium_id}.wordpress.com"
            if medium_id != 6
            else "https://editorial.wordpress.com",
            is_archived=False,
            is_active=True,
        )

    def validate_assignment(self, *_args: Any, **_kwargs: Any) -> Any:
        return self.get_medium(6)

    def validate_reservation_for_publication(self, *_args: Any, **_kwargs: Any) -> Any:
        if self.limit_error:
            raise self.limit_error
        return self.reservation

    def transition_reservation(
        self, medium_id: int, reservation_id: int, status: str, **_kwargs: Any
    ) -> None:
        self.transitions.append((medium_id, reservation_id, status))
        self.reservation.status = status


def _make_settings(key: str | None = None) -> Settings:
    return Settings(
        app_url="https://hub.example.com",
        app_secret_key="0" * 64,
        app_encryption_key=key or Fernet.generate_key().decode(),
        db_password="test-password",
    )


def _seed_wp_credentials(settings_repo: _MemorySettingsRepo, key: str) -> None:
    settings_repo.upsert_setting(
        key="wordpress_com.client_id",
        category="wordpress_com",
        value_type="string",
        value_json="wp-client-123",
        encrypted_value=None,
        is_secret=False,
        description="Client ID",
        updated_by=1,
    )
    settings_repo.upsert_setting(
        key="wordpress_com.client_secret",
        category="wordpress_com",
        value_type="secret",
        value_json=None,
        encrypted_value=encrypt_secret("wp-super-secret", key),
        is_secret=True,
        description="Client Secret",
        updated_by=1,
    )


def _connected_profile(repo: _MemoryEditorialRepo, key: str) -> Any:
    return repo.create_profile(
        {
            "website_id": 7,
            "medium_id": 6,
            "platform": "wordpress_com",
            "name": "Editorial WP Blog",
            "destination_url": "https://editorial.wordpress.com",
            "api_url": None,
            "account_id": "123456789",
            "encrypted_credentials": encrypt_secret(
                json.dumps({"access_token": "wp-live-token-secret"}), key
            ),
            "settings_json": {
                "default_categories": [10],
                "default_tags": [20],
                "granted_scopes": list(WP_SCOPES),
            },
            "enabled": True,
            "auto_publish_enabled": False,
            "connection_status": "connected",
            "last_verified_at": utc_now_naive(),
        }
    )


def test_wordpress_com_settings_live_per_medium_not_global_and_support_multiple_apps() -> None:
    settings = _make_settings()
    settings_repo = _MemorySettingsRepo()
    activity_repo = SimpleNamespace(create=lambda **_kwargs: None)
    global_settings = SettingsService(
        settings=settings,
        settings_repo=settings_repo,
        activity_repo=activity_repo,
    )
    global_keys = {item.key for item in global_settings.list_settings().items}
    assert "wordpress_com.client_id" not in global_keys
    assert "wordpress_com.client_secret" not in global_keys
    assert "wordpress_com.redirect_url" not in global_keys

    class _MultiMediumEditorialRepo(_MemoryEditorialRepo):
        def __init__(self, key: str) -> None:
            super().__init__(key)
            self.profiles: dict[int, Any] = {}

        def get_profile_for_medium(self, medium_id: int) -> Any:
            return self.profiles.get(medium_id)

        def create_profile(self, data: dict[str, Any]) -> Any:
            row = SimpleNamespace(
                id=self._next_profile_id,
                created_at=utc_now_naive(),
                updated_at=utc_now_naive(),
                **data,
            )
            self._next_profile_id += 1
            self.profiles[row.medium_id] = row
            return row

    editorial_repo = _MultiMediumEditorialRepo(settings.app_encryption_key)
    db = _MemoryOAuthDb()
    wp_service = WordPressComService(
        db=db,
        settings=settings,
        settings_repo=settings_repo,
        editorial_repo=editorial_repo,
        medium_service=_StubMediumService(),
        http_client=ArticlePublisherHttpClient(
            settings=settings,
            transport=httpx.MockTransport(lambda _req: httpx.Response(200, json={})),
        ),
    )

    first = wp_service.update_app_settings(
        6,
        client_id="client-site-a",
        client_secret="secret-site-a",
        timezone="Asia/Manila",
    )
    second = wp_service.update_app_settings(
        8,
        client_id="client-site-b",
        client_secret="secret-site-b",
        timezone="UTC",
    )
    assert first["client_id"] == "client-site-a"
    assert first["has_client_secret"] is True
    assert first["connected"] is False
    assert (
        first["redirect_url"]
        == "https://hub.example.com/api/v1/editorial/wordpress-com/callback"
    )
    assert first["timezone"] == "Asia/Manila"
    assert "secret-site-a" not in json.dumps(first, default=str)

    assert second["client_id"] == "client-site-b"
    assert second["has_client_secret"] is True
    assert second["timezone"] == "UTC"

    # Each medium starts OAuth with its own client_id
    auth_a = parse_qs(urlparse(wp_service.begin_oauth(6, 7, 1)["authorization_url"]).query)
    auth_b = parse_qs(urlparse(wp_service.begin_oauth(8, 7, 1)["authorization_url"]).query)
    assert auth_a["client_id"] == ["client-site-a"]
    assert auth_b["client_id"] == ["client-site-b"]

    # Blank client_secret update keeps existing encrypted secret intact
    kept = wp_service.update_app_settings(6, client_id="client-site-a-v2", client_secret="")
    assert kept["client_id"] == "client-site-a-v2"
    assert kept["has_client_secret"] is True
    decrypted_a = json.loads(
        decrypt_secret(
            editorial_repo.profiles[6].encrypted_credentials,
            settings.app_encryption_key,
        )
    )
    assert decrypted_a["client_secret"] == "secret-site-a"


def test_oauth_flow_site_specific_token_preserves_defaults_and_blocks_replay() -> None:
    settings = _make_settings()
    settings_repo = _MemorySettingsRepo()
    _seed_wp_credentials(settings_repo, settings.app_encryption_key)
    db = _MemoryOAuthDb()
    editorial_repo = _MemoryEditorialRepo(settings.app_encryption_key)
    # Pre-existing connected profile with default taxonomy to verify reconnect preservation
    _connected_profile(editorial_repo, settings.app_encryption_key)

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/oauth2/token":
            return httpx.Response(
                200,
                json={
                    "access_token": "brand-new-oauth-token",
                    "blog_id": "123456789",
                    "blog_url": "https://editorial.wordpress.com",
                    "scope": "posts sites media taxonomy",
                },
            )
        if request.url.path == "/rest/v1.1/me":
            return httpx.Response(200, json={"ID": 42, "username": "lead-editor"})
        if request.url.path == "/wp/v2/sites/123456789/":
            return httpx.Response(
                200, json={"ID": 123456789, "URL": "https://editorial.wordpress.com"}
            )
        return httpx.Response(404)

    service = WordPressComService(
        db=db,
        settings=settings,
        settings_repo=settings_repo,
        editorial_repo=editorial_repo,
        medium_service=_StubMediumService(),
        http_client=ArticlePublisherHttpClient(
            settings=settings, transport=httpx.MockTransport(handler)
        ),
    )

    started = service.begin_oauth(medium_id=6, website_id=7, user_id=99)
    parsed = urlparse(started["authorization_url"])
    qs = parse_qs(parsed.query)
    assert parsed.scheme == "https"
    assert parsed.netloc == "public-api.wordpress.com"
    assert parsed.path == "/oauth2/authorize"
    assert qs["scope"] == ["posts sites media taxonomy"]
    assert qs["blog"] == ["https://editorial.wordpress.com"]
    assert qs["response_type"] == ["code"]
    raw_state = qs["state"][0]
    assert db.states[0].state_hash == hash_token(raw_state)

    # Wrong administrator cannot consume state
    with pytest.raises(ConflictError):
        service.complete_oauth(state=raw_state, code="abc", error=None, user_id=100)

    # Valid admin completes OAuth
    profile_id = service.complete_oauth(
        state=raw_state, code="oauth-code-1", error=None, user_id=99
    )
    assert profile_id == editorial_repo.profile.id
    assert editorial_repo.profile.account_id == "123456789"
    assert editorial_repo.profile.settings_json["default_categories"] == [10]
    assert editorial_repo.profile.settings_json["default_tags"] == [20]
    assert editorial_repo.profile.settings_json["granted_scopes"] == list(WP_SCOPES)
    decrypted = json.loads(
        decrypt_secret(editorial_repo.profile.encrypted_credentials, settings.app_encryption_key)
    )
    assert decrypted == {"access_token": "brand-new-oauth-token"}
    # Ensure site-specific token did NOT call /me/sites
    assert not any(req.url.path.endswith("/me/sites") for req in seen)

    # Status never exposes token
    status_payload = service.connection_status(6)
    assert status_payload["connected"] is True
    assert status_payload["site_id"] == "123456789"
    assert "brand-new-oauth-token" not in json.dumps(status_payload, default=str)

    # Replaying single-use state fails
    with pytest.raises(ValidationAppError, match="already-used"):
        service.complete_oauth(state=raw_state, code="oauth-code-1", error=None, user_id=99)


def test_oauth_denied_expired_and_callback_redirect_reasons() -> None:
    settings = _make_settings()
    settings_repo = _MemorySettingsRepo()
    _seed_wp_credentials(settings_repo, settings.app_encryption_key)
    db = _MemoryOAuthDb()
    editorial_repo = _MemoryEditorialRepo(settings.app_encryption_key)
    service = WordPressComService(
        db=db,
        settings=settings,
        settings_repo=settings_repo,
        editorial_repo=editorial_repo,
        medium_service=_StubMediumService(),
        http_client=ArticlePublisherHttpClient(
            settings=settings,
            transport=httpx.MockTransport(lambda _req: httpx.Response(200, json={})),
        ),
    )

    # Denied flow via FastAPI callback route
    started = service.begin_oauth(medium_id=6, website_id=7, user_id=5)
    raw_state = parse_qs(urlparse(started["authorization_url"]).query)["state"][0]

    app = FastAPI()
    app.include_router(wp_router.router, prefix="/api/v1")
    admin_stub = SimpleNamespace(user=SimpleNamespace(id=5))
    app.dependency_overrides[require_admin] = lambda: admin_stub
    app.dependency_overrides[require_csrf] = lambda: admin_stub
    app.dependency_overrides[wp_router.get_wordpress_com_service] = lambda: service

    client = TestClient(app)
    denied_resp = client.get(
        "/api/v1/editorial/wordpress-com/callback",
        params={"state": raw_state, "error": "access_denied"},
        follow_redirects=False,
    )
    assert denied_resp.status_code == 303
    assert denied_resp.headers["location"].endswith("/mediums?wordpress_oauth=error&reason=denied")
    assert db.states[0].status == "denied"

    # Expired state
    started2 = service.begin_oauth(medium_id=6, website_id=7, user_id=5)
    expired_state = parse_qs(urlparse(started2["authorization_url"]).query)["state"][0]
    db.states[-1].expires_at = utc_now_naive() - timedelta(minutes=1)
    expired_resp = client.get(
        "/api/v1/editorial/wordpress-com/callback",
        params={"state": expired_state, "code": "late-code"},
        follow_redirects=False,
    )
    assert expired_resp.status_code == 303
    assert expired_resp.headers["location"].endswith(
        "/mediums?wordpress_oauth=error&reason=expired"
    )


def test_connection_test_disconnect_taxonomy_media_and_post_update() -> None:
    settings = _make_settings()
    settings_repo = _MemorySettingsRepo()
    db = _MemoryOAuthDb()
    editorial_repo = _MemoryEditorialRepo(settings.app_encryption_key)
    _connected_profile(editorial_repo, settings.app_encryption_key)

    seen_updates: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rest/v1.1/me":
            return httpx.Response(200, json={"ID": 42})
        if request.url.path == "/wp/v2/sites/123456789/":
            return httpx.Response(200, json={"ID": 123456789})
        if request.url.path.endswith("/categories"):
            return httpx.Response(200, json=[{"id": 10, "name": "Guides"}])
        if request.url.path.endswith("/tags"):
            return httpx.Response(200, json=[{"id": 20, "name": "SEO"}])
        if request.url.path.endswith("/media"):
            return httpx.Response(
                201, json={"id": 888, "source_url": "https://editorial.wordpress.com/img.png"}
            )
        if request.url.path.endswith("/posts/555") and request.method == "POST":
            seen_updates.append(json.loads(request.content))
            return httpx.Response(200, json={"id": 555, "status": "draft"})
        return httpx.Response(404)

    service = WordPressComService(
        db=db,
        settings=settings,
        settings_repo=settings_repo,
        editorial_repo=editorial_repo,
        medium_service=_StubMediumService(),
        http_client=ArticlePublisherHttpClient(
            settings=settings, transport=httpx.MockTransport(handler)
        ),
    )

    assert service.test_connection(6)["connected"] is True
    assert service.list_taxonomy(6, "categories") == [{"id": 10, "name": "Guides"}]
    assert service.list_taxonomy(6, "tags") == [{"id": 20, "name": "SEO"}]
    uploaded = service.upload_media(
        6, filename="hero.png", content_type="image/png", content=b"\x89PNGfake"
    )
    assert uploaded == {"id": 888, "url": "https://editorial.wordpress.com/img.png"}

    service.update_post(
        6,
        555,
        title="Updated",
        content='<p>Safe <a href="https://example.com">link</a><script>alert(1)</script></p>',
        categories=[10],
        tags=[20],
        featured_media=888,
    )
    assert "<script>" not in seen_updates[0]["content"]
    assert 'href="https://example.com"' in seen_updates[0]["content"]
    assert seen_updates[0]["categories"] == [10]
    assert seen_updates[0]["featured_media"] == 888

    disconnected = service.disconnect(6)
    assert disconnected["connected"] is False
    assert disconnected["connection_status"] == "disconnected"
    # Disconnect removes access_token while keeping any saved per-medium client_secret
    assert service._stored_credentials(editorial_repo.profile).get("access_token") is None


def test_draft_seo_warning_manila_schedule_duplicate_guard_and_retry_without_ai() -> None:
    settings = _make_settings()
    editorial_repo = _MemoryEditorialRepo(settings.app_encryption_key)
    profile = _connected_profile(editorial_repo, settings.app_encryption_key)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = json.loads(request.content)
        return httpx.Response(
            201,
            json={
                "id": 701,
                "link": "https://editorial.wordpress.com/approved-guide/",
                "status": body["status"],
            },
        )

    service = ArticlePublishingService(
        settings=settings,
        website_repo=SimpleNamespace(get_by_id=lambda wid: SimpleNamespace(id=wid)),
        editorial_repo=editorial_repo,
        http_client=ArticlePublisherHttpClient(
            settings=settings, transport=httpx.MockTransport(handler)
        ),
        dispatcher=lambda _jid: None,
        medium_service=_StubMediumService(),
    )

    # 1. Create draft with featured image and unsupported SEO metadata warning
    queued_draft = service.enqueue_publication(
        7, 3, profile.id, requested_status="draft", featured_image_id=888, dispatch=False
    )
    completed_draft = service.execute_job(queued_draft.job.id)
    assert completed_draft.status == "completed"
    draft_payload = json.loads(seen[0].content)
    assert draft_payload["status"] == "draft"
    assert draft_payload["categories"] == [10]
    assert draft_payload["tags"] == [20]
    assert draft_payload["featured_media"] == 888
    assert editorial_repo.records[0].status == "draft"
    warnings = editorial_repo.records[0].response_json.get("metadata_warnings", [])
    assert any("SEO title" in w and "focus keyphrase" in w for w in warnings)

    # Serialize ArticlePublicationResponse to ensure all new history fields are exposed
    serialized = ArticlePublicationResponse.model_validate(editorial_repo.records[0])
    assert serialized.wordpress_site_id == "123456789"
    assert serialized.publication_type == "draft"
    assert serialized.retry_count == 0

    # 2. Schedule using Asia/Manila timezone -> converted to UTC date_gmt and updates post 701
    manila_future = (
        datetime.now(ZoneInfo("Asia/Manila")) + timedelta(days=2)
    ).replace(second=0, microsecond=0)
    queued_sched = service.enqueue_publication(
        7,
        3,
        profile.id,
        requested_status="schedule",
        available_at=manila_future,
        dispatch=False,
    )
    completed_sched = service.execute_job(queued_sched.job.id)
    assert completed_sched.status == "completed"
    assert seen[1].url.path.endswith("/posts/701")
    sched_payload = json.loads(seen[1].content)
    assert sched_payload["status"] == "future"
    assert sched_payload["date_gmt"] == manila_future.astimezone(UTC).replace(
        tzinfo=None
    ).isoformat(timespec="seconds")
    assert editorial_repo.article.status == "scheduled"

    # 3. Duplicate schedule while already scheduled is rejected
    editorial_repo.article.status = "approved"
    with pytest.raises(ConflictError, match="already scheduled"):
        service.enqueue_publication(
            7,
            3,
            profile.id,
            requested_status="schedule",
            available_at=manila_future + timedelta(hours=2),
            dispatch=False,
        )


def test_rate_limit_backoff_401_403_404_and_ambiguous_reconciliation() -> None:
    settings = _make_settings()
    # 1. Verify HTTP 404 & HTTP-date Retry-After classification
    http_date = format_datetime(datetime.now(UTC) + timedelta(seconds=90), usegmt=True)
    resp_429 = httpx.Response(429, headers={"Retry-After": http_date}, text="Rate limited")
    retry_after = parse_retry_after(resp_429)
    assert retry_after is not None and 60 <= retry_after <= 120

    err_404 = classify_http_failure(httpx.Response(404, json={"message": "Unknown blog"}))
    assert err_404.error_category == "resource_not_found"
    assert err_404.retryable is False

    err_403 = classify_http_failure(httpx.Response(403, json={"message": "Forbidden"}))
    assert err_403.error_category == "missing_permissions"

    # 2. Rate-limited job reschedules with Retry-After; 401 disables profile; timeout -> reconcile
    editorial_repo = _MemoryEditorialRepo(settings.app_encryption_key)
    profile = _connected_profile(editorial_repo, settings.app_encryption_key)
    attempt_responses: list[Any] = [
        httpx.Response(429, headers={"Retry-After": "45"}, json={"message": "Slow down"}),
        httpx.TimeoutException("Timed out after sending"),
        # Reconciliation finds the post actually created remotely as future!
        httpx.Response(
            200,
            json=[
                {
                    "id": 999,
                    "slug": "approved-guide",
                    "status": "publish",
                    "link": "https://editorial.wordpress.com/approved-guide/",
                    "date_gmt": "2026-12-14T08:00:00",
                }
            ],
        ),
    ]

    def handler(_request: httpx.Request) -> httpx.Response:
        nxt = attempt_responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    service = ArticlePublishingService(
        settings=settings,
        website_repo=SimpleNamespace(get_by_id=lambda wid: SimpleNamespace(id=wid)),
        editorial_repo=editorial_repo,
        http_client=ArticlePublisherHttpClient(
            settings=settings, transport=httpx.MockTransport(handler)
        ),
        dispatcher=lambda _jid: None,
        medium_service=_StubMediumService(),
    )

    queued = service.enqueue_publication(
        7, 3, profile.id, requested_status="publish", dispatch=False
    )
    after_429 = service.execute_job(queued.job.id)
    assert after_429.status == "queued"
    assert editorial_repo.records[0].retry_count == 1
    assert after_429.available_at > utc_now_naive() + timedelta(seconds=30)

    # Make due again -> timeout -> verification_required / reconciliation_required (NO blind retry)
    after_429.available_at = utc_now_naive() - timedelta(seconds=1)
    after_timeout = service.execute_job(queued.job.id)
    assert after_timeout.status == "verification_required"
    assert editorial_repo.records[0].status == "reconciliation_required"
    with pytest.raises(ConflictError):
        service.retry_job(after_timeout.id)
    with pytest.raises(ConflictError, match="Reconcile"):
        service.enqueue_publication(
            7, 3, profile.id, requested_status="publish", dispatch=False
        )

    # Reconcile finds remote post #999 by slug and confirms published!
    reconciled = service.reconcile_wordpress_com_record(editorial_repo.records[0].id)
    assert reconciled.status == "published"
    assert reconciled.external_id == "999"
    assert reconciled.published_url == "https://editorial.wordpress.com/approved-guide/"
    assert editorial_repo.article.status == "published"
    assert editorial_repo.jobs[queued.job.id].status == "completed"


def test_sync_preserves_scheduled_on_transient_error_and_reconcile_marks_absent_safe_to_retry() -> (
    None
):
    settings = _make_settings()
    editorial_repo = _MemoryEditorialRepo(settings.app_encryption_key)
    profile = _connected_profile(editorial_repo, settings.app_encryption_key)
    record = editorial_repo.create_publication_record(
        {
            "article_id": 3,
            "medium_id": 6,
            "profile_id": profile.id,
            "job_id": None,
            "idempotency_key": "sync-transient-test",
            "platform": "wordpress_com",
            "wordpress_site_id": "123456789",
            "external_id": "555",
            "published_url": None,
            "publication_type": "scheduled",
            "status": "scheduled",
            "api_verified": True,
            "administrator_reported": False,
            "scheduled_at": utc_now_naive() - timedelta(minutes=1),
            "published_at": None,
            "retry_count": 0,
            "error_message": None,
            "response_json": {},
        }
    )

    service = ArticlePublishingService(
        settings=settings,
        website_repo=SimpleNamespace(get_by_id=lambda wid: SimpleNamespace(id=wid)),
        editorial_repo=editorial_repo,
        http_client=ArticlePublisherHttpClient(
            settings=settings,
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(503, json={"message": "Temporary outage"})
            ),
        ),
        dispatcher=lambda _jid: None,
    )
    assert service.sync_wordpress_com_publications() == 0
    assert record.status == "scheduled"
    assert record.retry_count == 1

    # Reconciling an ambiguous creation with empty remote search marks failed so retry is safe
    ambiguous = editorial_repo.create_publication_record(
        {
            "article_id": 3,
            "medium_id": 6,
            "profile_id": profile.id,
            "job_id": None,
            "idempotency_key": "ambiguous-absent",
            "platform": "wordpress_com",
            "wordpress_site_id": "123456789",
            "external_id": None,
            "published_url": None,
            "publication_type": "immediate",
            "status": "reconciliation_required",
            "api_verified": False,
            "administrator_reported": False,
            "scheduled_at": None,
            "published_at": None,
            "retry_count": 1,
            "error_message": "Timeout",
            "response_json": {},
        }
    )
    reconcile_service = ArticlePublishingService(
        settings=settings,
        website_repo=SimpleNamespace(get_by_id=lambda wid: SimpleNamespace(id=wid)),
        editorial_repo=editorial_repo,
        http_client=ArticlePublisherHttpClient(
            settings=settings,
            transport=httpx.MockTransport(lambda _req: httpx.Response(200, json=[])),
        ),
        dispatcher=lambda _jid: None,
    )
    updated = reconcile_service.reconcile_wordpress_com_record(ambiguous.id)
    assert updated.status == "failed"
    assert "safe to retry" in (updated.error_message or "").lower()


def test_revoked_token_on_publish_disables_profile_and_planner_keeps_wp_platform() -> None:
    settings = _make_settings()
    editorial_repo = _MemoryEditorialRepo(settings.app_encryption_key)
    profile = _connected_profile(editorial_repo, settings.app_encryption_key)

    service = ArticlePublishingService(
        settings=settings,
        website_repo=SimpleNamespace(get_by_id=lambda wid: SimpleNamespace(id=wid)),
        editorial_repo=editorial_repo,
        http_client=ArticlePublisherHttpClient(
            settings=settings,
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(401, json={"message": "Invalid token"})
            ),
        ),
        dispatcher=lambda _jid: None,
        medium_service=_StubMediumService(),
    )

    queued = service.enqueue_publication(
        7, 3, profile.id, requested_status="publish", dispatch=False
    )
    failed = service.execute_job(queued.job.id)
    assert failed.status == "failed"
    assert profile.connection_status == "error"
    assert profile.enabled is False

    # Blog Planner / Weekly Planner preserves wordpress_com as target_platform
    wp_medium = SimpleNamespace(platform_key="wordpress_com")
    assert EditorialService._medium_platform(wp_medium) == "wordpress_com"

    # Unapproved article cannot be queued
    editorial_repo.article.status = "draft"
    profile.connection_status = "connected"
    profile.enabled = True
    with pytest.raises(ConflictError, match="Approve"):
        service.enqueue_publication(7, 3, profile.id, requested_status="publish", dispatch=False)

    # Posting limit exceeded blocks publication
    editorial_repo.article.status = "approved"
    limited_service = ArticlePublishingService(
        settings=settings,
        website_repo=SimpleNamespace(get_by_id=lambda wid: SimpleNamespace(id=wid)),
        editorial_repo=editorial_repo,
        http_client=ArticlePublisherHttpClient(
            settings=settings,
            transport=httpx.MockTransport(lambda _req: httpx.Response(201, json={"id": 1})),
        ),
        dispatcher=lambda _jid: None,
        medium_service=_StubMediumService(limit_error=ConflictError("Daily limit reached.")),
    )
    with pytest.raises(ConflictError, match="Daily limit"):
        limited_service.enqueue_publication(
            7, 3, profile.id, requested_status="publish", dispatch=False
        )


def test_oauth_callback_relays_missing_cookie_and_completes_with_csrf() -> None:
    from fastapi.responses import JSONResponse

    from app.core.exceptions import AppError

    settings = _make_settings().model_copy(
        update={
            "app_url": "http://127.0.0.1:3100",
            "cors_origins": "http://127.0.0.1:3100,http://localhost:3100",
        }
    )
    settings_repo = _MemorySettingsRepo()
    _seed_wp_credentials(settings_repo, settings.app_encryption_key)
    db = _MemoryOAuthDb()
    editorial_repo = _MemoryEditorialRepo(settings.app_encryption_key)

    def wp_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth2/token":
            return httpx.Response(
                200,
                json={
                    "access_token": "relayed-oauth-token",
                    "blog_id": "123456789",
                    "blog_url": "https://editorial.wordpress.com",
                    "scope": "posts sites media taxonomy",
                },
            )
        if request.url.path == "/rest/v1.1/me":
            return httpx.Response(200, json={"ID": 42, "username": "publisher"})
        if request.url.path == "/wp/v2/sites/123456789/":
            return httpx.Response(
                200,
                json={"ID": 123456789, "URL": "https://editorial.wordpress.com"},
            )
        return httpx.Response(404)

    service = WordPressComService(
        db=db,
        settings=settings,
        settings_repo=settings_repo,
        editorial_repo=editorial_repo,
        medium_service=_StubMediumService(),
        http_client=ArticlePublisherHttpClient(
            settings=settings,
            transport=httpx.MockTransport(wp_handler),
        ),
    )

    # Disallowed evil origin falls back to app_url (prevents open redirect)
    assert service.resolve_return_origin("https://evil.example") == "http://127.0.0.1:3100"
    assert service.resolve_return_origin("http://localhost:3100") == "http://localhost:3100"

    # Admin initiates OAuth from http://localhost:3100 while APP_URL is http://127.0.0.1:3100
    started = service.begin_oauth(
        medium_id=6,
        website_id=7,
        user_id=5,
        return_origin="http://localhost:3100",
    )
    raw_state = parse_qs(urlparse(started["authorization_url"]).query)["state"][0]
    assert db.states[0].return_origin == "http://localhost:3100"

    app = FastAPI()

    @app.exception_handler(AppError)
    async def _app_error_handler(_req: Any, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "code": exc.code},
        )

    app.include_router(wp_router.router, prefix="/api/v1")
    app.dependency_overrides[wp_router.get_wordpress_com_service] = lambda: service

    client = TestClient(app)

    # 1. Unknown/unauthenticated state probe is still rejected with 401
    bad_resp = client.get(
        "/api/v1/editorial/wordpress-com/callback",
        params={"state": "not-a-valid-state", "code": "abc"},
        follow_redirects=False,
    )
    assert bad_resp.status_code == 401

    # 2. Legitimate callback arriving without session cookie (e.g. localhost vs 127.0.0.1
    # or cross-site HTTPS->HTTP cookie drop) relays cleanly to allowlisted origin without
    # consuming the pending OAuth state
    relay_resp = client.get(
        "/api/v1/editorial/wordpress-com/callback",
        params={"state": raw_state, "code": "wp-code-99"},
        follow_redirects=False,
    )
    assert relay_resp.status_code == 303
    location = urlparse(relay_resp.headers["location"])
    assert (
        f"{location.scheme}://{location.netloc}{location.path}" == "http://localhost:3100/mediums"
    )
    relay_q = parse_qs(location.query)
    assert relay_q["wordpress_oauth_complete"] == ["1"]
    assert relay_q["state"] == [raw_state]
    assert relay_q["code"] == ["wp-code-99"]
    assert db.states[0].status == "pending"

    # 3. Completing via POST /callback/complete enforces user binding (wrong admin -> 409)
    app.dependency_overrides[require_csrf] = lambda: SimpleNamespace(user=SimpleNamespace(id=999))
    wrong_user_resp = client.post(
        "/api/v1/editorial/wordpress-com/callback/complete",
        json={"state": raw_state, "code": "wp-code-99"},
    )
    assert wrong_user_resp.status_code == 409
    assert db.states[0].status == "pending"

    # 4. Same authenticated admin completes OAuth cleanly on their own origin
    app.dependency_overrides[require_csrf] = lambda: SimpleNamespace(user=SimpleNamespace(id=5))
    ok_resp = client.post(
        "/api/v1/editorial/wordpress-com/callback/complete",
        json={"state": raw_state, "code": "wp-code-99"},
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json()["connected"] is True
    assert ok_resp.json()["site_id"] == "123456789"
    assert db.states[0].status == "completed"


def test_single_blog_token_succeeds_when_me_endpoint_returns_403_and_fails_on_invalid_token() -> (
    None
):
    settings = _make_settings()
    settings_repo = _MemorySettingsRepo()
    _seed_wp_credentials(settings_repo, settings.app_encryption_key)
    db = _MemoryOAuthDb()
    editorial_repo = _MemoryEditorialRepo(settings.app_encryption_key)
    site_status = {"code": 200}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth2/token":
            return httpx.Response(
                200,
                json={
                    "access_token": "single-blog-token",
                    "blog_id": "254782144",
                    "blog_url": "https://editorial.wordpress.com",
                    "scope": "",
                },
            )
        if request.url.path == "/rest/v1.1/me":
            return httpx.Response(
                403,
                json={
                    "error": "unauthorized",
                    "message": "Token is restricted to a single blog and cannot access /me.",
                },
            )
        if request.url.path == "/wp/v2/sites/254782144/":
            if site_status["code"] == 401:
                return httpx.Response(
                    401,
                    json={
                        "code": "oauth2_invalid_token",
                        "message": "The OAuth2 token is invalid.",
                    },
                )
            return httpx.Response(200, json={"namespace": "wp/v2", "routes": {}})
        return httpx.Response(404)

    http_client = ArticlePublisherHttpClient(
        settings=settings, transport=httpx.MockTransport(handler)
    )
    service = WordPressComService(
        db=db,
        settings=settings,
        settings_repo=settings_repo,
        editorial_repo=editorial_repo,
        medium_service=_StubMediumService(),
        http_client=http_client,
    )

    started = service.begin_oauth(medium_id=6, website_id=7, user_id=99)
    raw_state = parse_qs(urlparse(started["authorization_url"]).query)["state"][0]
    profile_id = service.complete_oauth(
        state=raw_state, code="single-blog-code", error=None, user_id=99
    )
    assert profile_id == editorial_repo.profile.id
    assert editorial_repo.profile.account_id == "254782144"
    assert editorial_repo.profile.destination_url == "https://editorial.wordpress.com"
    assert editorial_repo.profile.settings_json["granted_scopes"] == list(WP_SCOPES)
    assert service.test_connection(6)["connected"] is True

    # ArticlePublishingService.test_profile also succeeds when /me is 403 on a single-blog token
    pub_service = ArticlePublishingService(
        settings=settings,
        website_repo=SimpleNamespace(get_by_id=lambda wid: SimpleNamespace(id=wid)),
        editorial_repo=editorial_repo,
        http_client=http_client,
        dispatcher=lambda _jid: None,
        medium_service=_StubMediumService(),
    )
    profile_response = pub_service.test_profile(7, editorial_repo.profile.id)
    assert profile_response.connection_status == "connected"

    # Revoked/invalid token still fails on the site endpoint (401)
    site_status["code"] = 401
    with pytest.raises(PublisherError) as exc_info:
        service.test_connection(6)
    assert exc_info.value.http_status == 401
    assert editorial_repo.profile.connection_status == "error"


@pytest.mark.parametrize(
    ("token_site", "metadata_site", "posts_status"),
    [
        ({"blog_id": "254782144", "blog_url": "https://editorial.wordpress.com"}, None, 200),
        ({"blog_id": "254782144"}, "https://editorial.wordpress.com", 200),
        ({}, "https://editorial.wordpress.com", 200),
        ({"blog_id": 0}, "https://editorial.wordpress.com", 200),
        ({}, "https://editorial.wordpress.com", 403),
        ({}, "https://different.wordpress.com", 200),
    ],
    ids=["blog-token", "no-blog-url", "no-blog-id", "zero-blog-id", "cannot-edit", "wrong-site"],
)
def test_scoped_authorization_falls_back_to_editable_posts_on_selected_site(
    token_site: dict[str, str | int], metadata_site: str | None, posts_status: int,
) -> None:
    settings = _make_settings()
    settings_repo = _MemorySettingsRepo()
    _seed_wp_credentials(settings_repo, settings.app_encryption_key)
    db = _MemoryOAuthDb()
    editorial_repo = _MemoryEditorialRepo(settings.app_encryption_key)
    attempts: list[str] = []
    scope = " ".join(WP_SCOPES)
    configured_url = "https://editorial.wordpress.com"
    site_id = "254782144"

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.rstrip("/")
        attempts.append(path)
        if path == "/oauth2/token":
            assert request.method == "POST"
            return httpx.Response(200, json={
                "access_token": "scoped-token",
                "token_type": "bearer",
                "scope": scope,
                **token_site,
            })
        assert request.method == "GET"
        if path in {f"/rest/v1.1/sites/{site_id}", "/rest/v1.1/sites/editorial.wordpress.com"}:
            assert "Authorization" not in request.headers
            assert metadata_site is not None
            return httpx.Response(200, json={"ID": int(site_id), "URL": metadata_site})
        assert request.headers["Authorization"] == "Bearer scoped-token"
        if path in {f"/wp/v2/sites/{site_id}", "/rest/v1.1/me/sites", "/rest/v1.1/me"}:
            return httpx.Response(403, json={
                "error": "access_denied",
                "message": "Required scope global; granted posts,sites,media,taxonomy",
            })
        if path == f"/wp/v2/sites/{site_id}/posts":
            assert request.url.params["context"] == "edit"
            assert request.url.params["per_page"] == "1"
            assert request.url.params["_fields"] == "id"
            if posts_status != 200:
                return httpx.Response(posts_status, json={
                    "code": "rest_forbidden_context",
                    "message": "This account cannot edit posts on this site.",
                })
            return httpx.Response(200, json=[])
        pytest.fail(f"Unexpected request to {path}")

    http_client = ArticlePublisherHttpClient(
        settings=settings, transport=httpx.MockTransport(handler),
    )
    service = WordPressComService(
        db=db, settings=settings, settings_repo=settings_repo, editorial_repo=editorial_repo,
        medium_service=_StubMediumService(), http_client=http_client,
    )
    started = service.begin_oauth(medium_id=6, website_id=7, user_id=99)
    params = parse_qs(urlparse(started["authorization_url"]).query)
    assert params["scope"] == [scope]
    raw_state = params["state"][0]
    if metadata_site and metadata_site != configured_url:
        with pytest.raises(ValidationAppError) as mismatch:
            service.complete_oauth(state=raw_state, code="scoped-code", error=None, user_id=99)
        assert mismatch.value.code == "WORDPRESS_SITE_MISMATCH"
    elif posts_status == 403:
        with pytest.raises(PublisherError) as denied:
            service.complete_oauth(state=raw_state, code="scoped-code", error=None, user_id=99)
        assert denied.value.http_status == 403
    else:
        profile_id = service.complete_oauth(
            state=raw_state, code="scoped-code", error=None, user_id=99,
        )
        assert profile_id == editorial_repo.profile.id
        assert db.states[0].status == "completed"
        assert editorial_repo.profile.account_id == site_id
        assert editorial_repo.profile.destination_url == configured_url
        assert editorial_repo.profile.settings_json["granted_scopes"] == list(WP_SCOPES)
        assert service.test_connection(6)["connected"] is True
        publisher = ArticlePublishingService(
            settings=settings,
            website_repo=SimpleNamespace(get_by_id=lambda wid: SimpleNamespace(id=wid)),
            editorial_repo=editorial_repo,
            http_client=http_client,
            dispatcher=lambda _jid: None,
            medium_service=_StubMediumService(),
        )
        assert publisher.test_profile(7, profile_id).connection_status == "connected"
        assert attempts.count(f"/wp/v2/sites/{site_id}/posts") == 3
        return

    assert db.states[0].status == "failed"
    assert editorial_repo.profile is None


def test_oauth_callback_classifies_provider_error_reasons_without_leaking_secrets() -> None:
    settings = _make_settings()
    settings_repo = _MemorySettingsRepo()
    _seed_wp_credentials(settings_repo, settings.app_encryption_key)
    db = _MemoryOAuthDb()
    editorial_repo = _MemoryEditorialRepo(settings.app_encryption_key)

    cases = [
        (
            400,
            {"error": "invalid_client", "error_description": "Unknown client_id."},
            "invalid_client",
        ),
        (
            400,
            {
                "error": "invalid_request",
                "error_description": "The redirect_uri does not match.",
            },
            "redirect_uri_mismatch",
        ),
        (
            400,
            {"error": "invalid_grant", "error_description": "Invalid authorization_code."},
            "invalid_grant",
        ),
        (
            403,
            {"error": "unauthorized", "message": "Forbidden"},
            "insufficient_permissions",
        ),
    ]

    for http_status, body, expected_reason in cases:
        service = WordPressComService(
            db=db,
            settings=settings,
            settings_repo=settings_repo,
            editorial_repo=editorial_repo,
            medium_service=_StubMediumService(),
            http_client=ArticlePublisherHttpClient(
                settings=settings,
                transport=httpx.MockTransport(
                    lambda _req, s=http_status, b=body: httpx.Response(s, json=b)
                ),
            ),
        )
        started = service.begin_oauth(medium_id=6, website_id=7, user_id=5)
        raw_state = parse_qs(urlparse(started["authorization_url"]).query)["state"][0]

        app = FastAPI()
        app.include_router(wp_router.router, prefix="/api/v1")
        admin_stub = SimpleNamespace(user=SimpleNamespace(id=5))
        app.dependency_overrides[require_admin] = lambda a=admin_stub: a
        app.dependency_overrides[wp_router.get_wordpress_com_service] = lambda s=service: s

        client = TestClient(app)
        resp = client.get(
            "/api/v1/editorial/wordpress-com/callback",
            params={"state": raw_state, "code": "bad-code"},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        location = resp.headers["location"]
        assert location.endswith(f"/mediums?wordpress_oauth=error&reason={expected_reason}")
        assert "wp-super-secret" not in location


@pytest.mark.parametrize("relay", [False, True], ids=["redirect", "relay"])
def test_global_scope_requires_an_explicit_retry_and_matches_the_medium_site(relay: bool) -> None:
    settings = _make_settings()
    settings_repo = _MemorySettingsRepo()
    _seed_wp_credentials(settings_repo, settings.app_encryption_key)
    db = _MemoryOAuthDb()
    editorial_repo = _MemoryEditorialRepo(settings.app_encryption_key)
    site_id = "254782144"
    configured_url = "https://editorial.wordpress.com"
    posts_tokens: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.rstrip("/")
        if path == "/oauth2/token":
            assert request.method == "POST"
            code = parse_qs(request.content.decode())["code"][0]
            if code == "scoped-code":
                return httpx.Response(200, json={
                    "access_token": "scoped-token", "blog_id": site_id,
                    "blog_url": configured_url, "scope": " ".join(WP_SCOPES),
                })
            assert code == "global-code"
            return httpx.Response(200, json={
                "access_token": "global-token", "blog_id": 0, "scope": "global",
            })
        assert request.method == "GET"
        authorization = request.headers["Authorization"]
        if path == "/rest/v1.1/me/sites":
            assert authorization == "Bearer global-token"
            return httpx.Response(200, json={"sites": [
                {"ID": 23, "URL": "https://different.wordpress.com"},
                {"ID": int(site_id), "URL": configured_url},
            ]})
        if path == "/rest/v1.1/me":
            return httpx.Response(200, json={"ID": 42})
        if path == f"/wp/v2/sites/{site_id}/posts":
            assert request.url.params["context"] == "edit"
            posts_tokens.append(authorization)
            if authorization == "Bearer global-token":
                return httpx.Response(200, json=[])
        if path in {f"/wp/v2/sites/{site_id}", f"/wp/v2/sites/{site_id}/posts"}:
            return httpx.Response(403, json={
                "error": "access_denied",
                "message": "Required scope: `global`; granted `posts,sites,media,taxonomy`",
            })
        pytest.fail(f"Unexpected request to {path}")

    service = WordPressComService(
        db=db, settings=settings, settings_repo=settings_repo, editorial_repo=editorial_repo,
        medium_service=_StubMediumService(), http_client=ArticlePublisherHttpClient(
            settings=settings, transport=httpx.MockTransport(handler),
        ),
    )
    app = create_app(settings_override=settings)
    admin = SimpleNamespace(user=SimpleNamespace(id=5))
    app.dependency_overrides[require_csrf] = lambda: admin
    if not relay:
        app.dependency_overrides[require_admin] = lambda: admin
    app.dependency_overrides[wp_router.get_wordpress_com_service] = lambda: service
    client = TestClient(app)
    root = "/api/v1/editorial/wordpress-com"

    normal = client.post(f"{root}/mediums/6/connect", json={"website_id": 7})
    assert normal.status_code == 200
    normal_query = parse_qs(urlparse(normal.json()["authorization_url"]).query)
    assert normal_query["scope"] == [" ".join(WP_SCOPES)]
    assert normal_query["blog"] == [configured_url]
    normal_payload = {"state": normal_query["state"][0], "code": "scoped-code"}
    result = client.get(f"{root}/callback", params=normal_payload, follow_redirects=False)
    assert result.status_code == 303
    result_query = parse_qs(urlparse(result.headers["location"]).query)
    if relay:
        assert result_query["wordpress_oauth_complete"] == ["1"]
        assert db.states[0].status == "pending"
        failure = client.post(f"{root}/callback/complete", json=normal_payload)
        assert failure.status_code == 422
        assert failure.json()["code"] == "WORDPRESS_GLOBAL_SCOPE_REQUIRED"
        assert failure.json()["details"]["medium_id"] == 6
    else:
        assert result_query["wordpress_oauth"] == ["error"]
        assert result_query["reason"] == ["global_scope_required"]
        assert result_query["medium_id"] == ["6"]
    assert db.states[0].status == "failed"
    assert editorial_repo.profile is None

    retry = client.post(
        f"{root}/mediums/6/connect", json={"website_id": 7, "request_global_scope": True},
    )
    assert retry.status_code == 200
    retry_query = parse_qs(urlparse(retry.json()["authorization_url"]).query)
    assert retry_query["scope"] == ["global"]
    assert "blog" not in retry_query
    assert retry_query["state"] != normal_query["state"]
    retry_payload = {"state": retry_query["state"][0], "code": "global-code"}
    if relay:
        connected = client.post(f"{root}/callback/complete", json=retry_payload)
        assert connected.status_code == 200
        assert connected.json()["connected"] is True
    else:
        connected = client.get(f"{root}/callback", params=retry_payload, follow_redirects=False)
        assert connected.status_code == 303
        connected_query = parse_qs(urlparse(connected.headers["location"]).query)
        assert connected_query["wordpress_oauth"] == ["connected"]
    assert db.states[1].status == "completed"
    assert editorial_repo.profile.account_id == site_id
    assert editorial_repo.profile.destination_url == configured_url
    assert editorial_repo.profile.settings_json["granted_scopes"] == ["global"]
    assert posts_tokens == ["Bearer scoped-token", "Bearer global-token"]


def test_wordpress_com_unreadable_secret_key_mismatch_recovery() -> None:
    old_key = Fernet.generate_key().decode()
    active_key = Fernet.generate_key().decode()
    settings = _make_settings(active_key)
    settings_repo = _MemorySettingsRepo()
    # Also seed an unreadable legacy global client secret to verify fallback does not crash.
    _seed_wp_credentials(settings_repo, old_key)

    editorial_repo = _MemoryEditorialRepo(active_key)
    old_ciphertext = encrypt_secret(
        json.dumps({"client_secret": "old-secret", "access_token": "old-token"}),
        old_key,
    )
    editorial_repo.create_profile(
        {
            "website_id": 7,
            "medium_id": 6,
            "platform": "wordpress_com",
            "name": "Editorial WP Blog",
            "destination_url": "https://editorial.wordpress.com",
            "api_url": None,
            "account_id": "123456789",
            "encrypted_credentials": old_ciphertext,
            "settings_json": {
                "client_id": "wp-client-old",
                "has_client_secret": True,
                "has_access_token": True,
                "timezone": "Asia/Manila",
                "default_categories": [10],
                "default_tags": [20],
                "granted_scopes": list(WP_SCOPES),
            },
            "enabled": True,
            "auto_publish_enabled": False,
            "connection_status": "connected",
            "last_verified_at": utc_now_naive(),
        }
    )
    service = WordPressComService(
        db=_MemoryOAuthDb(),
        settings=settings,
        settings_repo=settings_repo,
        editorial_repo=editorial_repo,
        medium_service=_StubMediumService(),
    )

    # 1. Reading connection status must NOT crash with ConfigurationError.
    status_payload = service.connection_status(6)
    assert status_payload["connected"] is False
    assert status_payload["has_client_secret"] is False
    assert status_payload["credentials_unreadable"] is True
    assert "APP_ENCRYPTION_KEY" in (status_payload["credential_warning"] or "")
    assert status_payload["connection_status"] == "error"

    # 2. Starting OAuth and testing connection raise actionable ValidationAppError (422), not 500.
    with pytest.raises(ValidationAppError) as oauth_err:
        service.begin_oauth(6, 7, user_id=5)
    assert oauth_err.value.code == "WORDPRESS_SECRET_UNREADABLE"

    with pytest.raises(ValidationAppError) as test_err:
        service.test_connection(6)
    assert test_err.value.code == "WORDPRESS_SECRET_UNREADABLE"
    assert editorial_repo.profile.connection_status == "error"
    assert editorial_repo.profile.enabled is False

    # 3. Updating non-secret settings (blank client_secret) does NOT crash and preserves old blob.
    partial = service.update_app_settings(6, client_id="wp-client-updated", timezone="Asia/Manila")
    assert partial["client_id"] == "wp-client-updated"
    assert partial["credentials_unreadable"] is True
    assert editorial_repo.profile.encrypted_credentials == old_ciphertext

    # 4. Entering a fresh client_secret overwrites the unreadable blob using the active key.
    recovered = service.update_app_settings(
        6,
        client_id="wp-client-updated",
        client_secret="fresh-wp-secret",
        timezone="Asia/Manila",
    )
    assert recovered["credentials_unreadable"] is False
    assert recovered["credential_warning"] is None
    assert recovered["has_client_secret"] is True
    assert recovered["connection_status"] == "disconnected"
    decrypted = json.loads(
        decrypt_secret(editorial_repo.profile.encrypted_credentials, active_key)
    )
    assert decrypted == {"client_secret": "fresh-wp-secret"}

    # OAuth can now start cleanly with the freshly saved secret.
    started = service.begin_oauth(6, 7, user_id=5)
    assert "authorization_url" in started


def test_wordpress_com_disconnect_clears_unreadable_credentials() -> None:
    old_key = Fernet.generate_key().decode()
    active_key = Fernet.generate_key().decode()
    settings = _make_settings(active_key)
    editorial_repo = _MemoryEditorialRepo(active_key)
    _connected_profile(editorial_repo, old_key)
    service = WordPressComService(
        db=_MemoryOAuthDb(),
        settings=settings,
        settings_repo=_MemorySettingsRepo(),
        editorial_repo=editorial_repo,
        medium_service=_StubMediumService(),
    )

    disconnected = service.disconnect(6)
    assert disconnected["connected"] is False
    assert disconnected["credentials_unreadable"] is False
    assert disconnected["has_client_secret"] is False
    assert disconnected["connection_status"] == "disconnected"
    assert editorial_repo.profile.encrypted_credentials is None


def test_article_publishing_handles_unreadable_credentials_gracefully() -> None:
    old_key = Fernet.generate_key().decode()
    active_key = Fernet.generate_key().decode()
    settings = _make_settings(active_key)
    editorial_repo = _MemoryEditorialRepo(active_key)
    profile = _connected_profile(editorial_repo, old_key)
    editorial_repo.records.append(
        SimpleNamespace(
            id=99,
            article_id=3,
            profile_id=profile.id,
            medium_id=6,
            platform="wordpress_com",
            external_id="555",
            status="scheduled",
            scheduled_at=utc_now_naive() - timedelta(minutes=1),
            published_at=None,
            published_url=None,
            retry_count=0,
            error_message=None,
            response_json={},
            job_id=None,
        )
    )
    service = ArticlePublishingService(
        settings=settings,
        editorial_repo=editorial_repo,
        website_repo=SimpleNamespace(get_by_id=lambda _id: SimpleNamespace(id=7, status="active")),
        medium_service=_StubMediumService(),
    )

    with pytest.raises(ValidationAppError) as exc:
        service.test_profile(7, profile.id)
    assert exc.value.code == "CREDENTIALS_UNREADABLE"
    assert profile.connection_status == "error"
    assert profile.enabled is False

    assert service.sync_wordpress_com_publications() == 0
    assert editorial_repo.records[0].status == "reconciliation_required"

    # Saving fresh credentials overwrites the unreadable blob cleanly.
    updated = service.update_profile(
        7,
        profile.id,
        {"credentials": {"access_token": "fresh-token"}},
    )
    assert updated.has_credentials is True
    decrypted = json.loads(decrypt_secret(profile.encrypted_credentials, active_key))
    assert decrypted == {"access_token": "fresh-token"}



