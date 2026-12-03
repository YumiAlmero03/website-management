import base64
import json
from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet

from app.core.exceptions import ConflictError, ValidationAppError
from app.core.security import encrypt_secret
from app.models.base import utc_now_naive
from app.services.editorial.article_publishing_service import (
    ArticlePublisherHttpClient,
    ArticlePublishingService,
)
from app.services.publishers.exceptions import PublisherError


class _EditorialRepo:
    def __init__(self, *, platform: str, credentials: dict[str, str]) -> None:
        self.article = SimpleNamespace(
            id=3,
            website_id=7,
            topic_id=9,
            title="Approved article",
            slug="approved-article",
            body_html="<h1>Approved article</h1><p>Safe content.</p>",
            meta_description="Description",
            status="approved",
        )
        self.profile = SimpleNamespace(
            id=12,
            website_id=7,
            platform=platform,
            name="Primary",
            destination_url=(
                "https://cms.example.com"
                if platform == "wordpress"
                else "https://example.blogspot.com/"
            ),
            api_url=None,
            account_id="123456789" if platform == "blogger" else None,
            encrypted_credentials=encrypt_secret(
                json.dumps(credentials), Fernet.generate_key().decode()
            ),
            settings_json={},
            enabled=False,
            connection_status="not_tested",
            last_verified_at=None,
            created_at=utc_now_naive(),
            updated_at=utc_now_naive(),
        )
        self.jobs: dict[int, SimpleNamespace] = {}
        self.records: list[SimpleNamespace] = []
        self.next_job_id = 1

    def list_profiles(self, _website_id: int):
        return [self.profile]

    def get_profile(self, website_id: int, profile_id: int):
        return self.profile if website_id == 7 and profile_id == self.profile.id else None

    def get_profile_by_id(self, profile_id: int):
        return self.profile if profile_id == self.profile.id else None

    def update_profile(self, profile, data: dict):
        for key, value in data.items():
            setattr(profile, key, value)
        return profile

    def get_article(self, website_id: int, article_id: int):
        return self.article if website_id == 7 and article_id == self.article.id else None

    def list_publication_records(self, article_id: int):
        return [record for record in self.records if record.article_id == article_id]

    def has_active_publication_job(self, article_id: int, profile_id: int):
        return any(
            job.article_id == article_id
            and job.profile_id == profile_id
            and job.status in {"queued", "processing"}
            for job in self.jobs.values()
        )

    def get_publication_job_by_idempotency_key(self, key: str):
        return next((job for job in self.jobs.values() if job.idempotency_key == key), None)

    def create_publication_job(self, data: dict):
        job = SimpleNamespace(id=self.next_job_id, **data)
        self.jobs[job.id] = job
        self.next_job_id += 1
        return job

    def get_publication_job(self, job_id: int):
        return self.jobs.get(job_id)

    def claim_publication_job(self, job_id: int, *, stale_before):
        job = self.jobs.get(job_id)
        if job is None or job.status != "queued":
            return None
        job.status = "processing"
        job.attempts += 1
        job.started_at = utc_now_naive()
        return job

    def get_article_by_id(self, article_id: int):
        return self.article if article_id == self.article.id else None

    def create_publication_record(self, data: dict):
        record = SimpleNamespace(id=len(self.records) + 1, **data)
        self.records.append(record)
        return record

    def update_publication_job(self, job, data: dict):
        for key, value in data.items():
            setattr(job, key, value)
        return job

    def save_article(self, article, data: dict, **_kwargs):
        for key, value in data.items():
            setattr(article, key, value)
        return article


def _service(repo: _EditorialRepo, transport: httpx.MockTransport):
    key = Fernet.generate_key().decode()
    repo.profile.encrypted_credentials = encrypt_secret(
        json.dumps(
            {
                "username": "editor",
                "application_password": "abcd efgh ijkl mnop",
                "client_id": "google-client",
                "client_secret": "google-secret",
                "refresh_token": "user-consented-refresh-token",
            }
        ),
        key,
    )
    settings = SimpleNamespace(
        app_encryption_key=key,
        scanner_user_agent="ContentHubAI-Test/1.0",
        trusted_internal_host_set=frozenset(),
        publishing_stale_timeout_minutes=10,
    )
    client = ArticlePublisherHttpClient(settings=settings, transport=transport)
    service = ArticlePublishingService(
        settings=settings,
        website_repo=SimpleNamespace(
            get_by_id=lambda website_id: SimpleNamespace(id=website_id)
        ),
        editorial_repo=repo,
        http_client=client,
        dispatcher=lambda _job_id: None,
    )
    return service


def _verified_profile(service: ArticlePublishingService, repo: _EditorialRepo):
    service.test_profile(7, repo.profile.id)
    service.update_profile(7, repo.profile.id, {"enabled": True})


def test_wordpress_connection_and_publication_use_mocked_rest_responses() -> None:
    observed: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        observed.append(request)
        if request.url.path.endswith("/users/me"):
            return httpx.Response(200, json={"id": 8, "name": "Editor"})
        return httpx.Response(
            201,
            json={
                "id": 81,
                "link": "https://cms.example.com/approved-article/",
                "status": "publish",
            },
        )

    repo = _EditorialRepo(platform="wordpress", credentials={})
    service = _service(repo, httpx.MockTransport(handler))
    _verified_profile(service, repo)

    queued = service.enqueue_publication(
        7, 3, repo.profile.id, requested_status="publish", dispatch=False
    )
    completed = service.execute_job(queued.job.id)

    assert completed.status == "completed"
    assert repo.records[0].published_url == "https://cms.example.com/approved-article/"
    assert repo.records[0].api_verified is True
    assert repo.article.status == "published"
    assert observed[0].headers["authorization"] == "Basic " + base64.b64encode(
        b"editor:abcd efgh ijkl mnop"
    ).decode()
    assert json.loads(observed[1].content)["status"] == "publish"

    with pytest.raises(ConflictError):
        service.enqueue_publication(
            7, 3, repo.profile.id, requested_status="publish", dispatch=False
        )


def test_blogger_refreshes_user_oauth_and_captures_published_permalink() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "mock-access-token"})
        if request.url.path.endswith("/users/self/blogs"):
            return httpx.Response(
                200,
                json={"items": [{"id": "123456789", "name": "Test blog"}]},
            )
        return httpx.Response(
            200,
            json={
                "id": "post-123",
                "url": "https://example.blogspot.com/approved-article.html",
            },
        )

    repo = _EditorialRepo(platform="blogger", credentials={})
    service = _service(repo, httpx.MockTransport(handler))
    _verified_profile(service, repo)

    queued = service.enqueue_publication(
        7, 3, repo.profile.id, requested_status="publish", dispatch=False
    )
    completed = service.execute_job(queued.job.id)

    assert completed.status == "completed"
    assert repo.records[0].published_url == "https://example.blogspot.com/approved-article.html"
    assert seen[0].url.path == "/token"
    assert seen[1].headers["authorization"] == "Bearer mock-access-token"
    assert seen[-1].url.params["isDraft"] == "false"
    assert json.loads(seen[-1].content)["title"] == "Approved article"


def test_publishing_requires_approved_article_and_https_for_wordpress() -> None:
    repo = _EditorialRepo(platform="wordpress", credentials={})
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, json={}))
    service = _service(repo, transport)
    repo.article.status = "draft"

    with pytest.raises(ConflictError):
        service.enqueue_publication(
            7, 3, repo.profile.id, requested_status="publish", dispatch=False
        )

    with pytest.raises(PublisherError, match="HTTPS"):
        service.http.request("GET", "http://cms.example.com/wp-json/wp/v2/users/me")


def test_hashnode_automation_remains_explicitly_blocked() -> None:
    repo = _EditorialRepo(platform="hashnode", credentials={})
    service = _service(repo, httpx.MockTransport(lambda _request: httpx.Response(200, json={})))

    with pytest.raises(ValidationAppError, match="official API contract"):
        service._validate_profile_platform("hashnode")
