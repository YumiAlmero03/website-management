import base64
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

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
from app.services.editorial.editorial_service import EditorialService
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
                else "https://example.wordpress.com"
                if platform == "wordpress_com"
                else "https://example.blogspot.com/"
            ),
            api_url=None,
            account_id="123456789" if platform in {"blogger", "wordpress_com"} else None,
            medium_id=None,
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
        self.topic = SimpleNamespace(reservation_id=44, status="approved")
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

    def get_article(self, website_id: int, article_id: int, *, for_update: bool = False):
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

    def create_publication_job(self, data: dict, *, commit: bool = True):
        job = SimpleNamespace(id=self.next_job_id, **data)
        self.jobs[job.id] = job
        self.next_job_id += 1
        return job

    def get_publication_job(self, job_id: int, *, for_update: bool = False):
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

    def get_topic(self, _website_id: int, _topic_id: int):
        return self.topic

    def update_topic(self, topic, data: dict):
        for key, value in data.items():
            setattr(topic, key, value)
        return topic

    def create_publication_record(self, data: dict):
        record = SimpleNamespace(id=len(self.records) + 1, **data)
        self.records.append(record)
        return record

    def get_publication_record_by_idempotency_key(self, key: str):
        return next((record for record in self.records if record.idempotency_key == key), None)

    def update_publication_record(self, record, data: dict, *, commit: bool = True):
        for key, value in data.items():
            setattr(record, key, value)
        return record

    def list_scheduled_publication_records(
        self, *, platform: str, due_before: datetime, limit: int = 100
    ):
        return [
            record
            for record in self.records
            if record.platform == platform
            and record.status == "scheduled"
            and record.scheduled_at <= due_before
        ][:limit]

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
                "access_token": "mock-wordpress-token",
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


def test_sports_schedule_stays_local_and_rechecks_before_publish() -> None:
    repo = _EditorialRepo(platform="wordpress_com", credentials={})
    service = _service(repo, httpx.MockTransport(lambda _: pytest.fail("Remote post attempted")))
    repo.profile.enabled = True
    repo.profile.connection_status = "connected"
    repo.article.topic = repo.topic
    repo.topic.article_type = "match_preview"
    when = datetime.now(UTC) + timedelta(days=1)
    facts = {
        "source_id": 2, "source_item_id": 17, "content_hash": "first", "status": "scheduled",
        "starts_at_utc": (when + timedelta(days=1)).isoformat(),
    }
    repo.article.blog_generation_json = {
        "references": [{"source_kind": "sports_schedule", "facts": facts}]
    }
    repo.match_reference_is_current = lambda *_: True
    with pytest.raises(ConflictError, match="Manila"):
        service.enqueue_publication(
            7, 3, 12, requested_status="schedule", available_at=when + timedelta(days=1),
        )
    assert repo.article.status == "needs_review"
    repo.article.status = "approved"
    queued = service.enqueue_publication(7, 3, 12, requested_status="schedule", available_at=when)
    assert repo.jobs[queued.job.id].available_at == when.replace(tzinfo=None, microsecond=0)
    assert queued.job.requested_status == "publish"
    assert repo.records[0].publication_type == "scheduled"
    repo.match_reference_is_current = lambda *_: False
    blocked = service.execute_job(queued.job.id)
    assert blocked.status == "failed"
    assert blocked.result_json["code"] == "MATCH_REVIEW_REQUIRED"
    assert repo.article.status == "needs_review"
    assert repo.records[0].status == "failed"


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


def test_wordpress_com_schedules_natively_and_waits_for_remote_publication() -> None:
    observed: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        observed.append(request)
        if request.url.path.endswith("/rest/v1.1/me"):
            return httpx.Response(200, json={"ID": 3, "username": "editor"})
        if request.url.path.endswith("/wp/v2/sites/123456789/"):
            return httpx.Response(200, json={"ID": 123456789, "URL": "https://example.wordpress.com"})
        return httpx.Response(
            201,
            json={
                "id": 321,
                "link": "https://example.wordpress.com/approved-article/",
                "status": "future",
            },
        )

    repo = _EditorialRepo(platform="wordpress_com", credentials={})
    service = _service(repo, httpx.MockTransport(handler))
    _verified_profile(service, repo)

    scheduled_at = datetime.now(UTC) + timedelta(days=2)
    queued = service.enqueue_publication(
        7,
        3,
        repo.profile.id,
        requested_status="schedule",
        available_at=scheduled_at,
        dispatch=False,
    )
    completed = service.execute_job(queued.job.id)

    request = next(request for request in observed if request.url.path.endswith("/posts"))
    payload = json.loads(request.content)
    assert completed.status == "completed"
    assert payload["status"] == "future"
    assert payload["date_gmt"] == scheduled_at.astimezone(UTC).replace(
        tzinfo=None, microsecond=0
    ).isoformat(timespec="seconds")
    assert request.headers["authorization"] == "Bearer mock-wordpress-token"
    assert repo.records[0].status == "scheduled"
    assert repo.records[0].external_id == "321"
    assert repo.records[0].published_at is None
    assert repo.article.status == "scheduled"


def test_wordpress_com_does_not_mark_publish_when_remote_status_is_unconfirmed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/rest/v1.1/me"):
            return httpx.Response(200, json={"ID": 3, "username": "editor"})
        if request.url.path.endswith("/wp/v2/sites/123456789/"):
            return httpx.Response(200, json={"ID": 123456789})
        return httpx.Response(
            201,
            json={"id": 322, "link": "https://example.wordpress.com/draft/", "status": "draft"},
        )

    repo = _EditorialRepo(platform="wordpress_com", credentials={})
    service = _service(repo, httpx.MockTransport(handler))
    _verified_profile(service, repo)

    queued = service.enqueue_publication(
        7, 3, repo.profile.id, requested_status="publish", dispatch=False
    )
    completed = service.execute_job(queued.job.id)

    assert completed.status == "verification_required"
    assert repo.records[0].status == "reconciliation_required"
    assert repo.article.status == "approved"


def test_wordpress_com_sync_waits_for_remote_publication_confirmation() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        return httpx.Response(
            200,
            json={
                "id": 323,
                "link": "https://example.wordpress.com/confirmed/",
                "status": "publish",
                "date_gmt": "2026-12-14T03:04:05",
            },
        )

    repo = _EditorialRepo(platform="wordpress_com", credentials={})
    service = _service(repo, httpx.MockTransport(handler))
    repo.records.append(
        SimpleNamespace(
            id=1,
            article_id=3,
            medium_id=None,
            profile_id=12,
            platform="wordpress_com",
            external_id="323",
            published_url=None,
            status="scheduled",
            api_verified=True,
            published_at=None,
            scheduled_at=utc_now_naive() - timedelta(minutes=1),
            response_json={},
        )
    )

    assert service.sync_wordpress_com_publications() == 1
    assert repo.records[0].status == "published"
    assert repo.records[0].published_url == "https://example.wordpress.com/confirmed/"
    assert repo.article.status == "published"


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


def test_medium_enqueue_auto_schedules_future_reserved_slot_and_blocks_early_execution() -> None:
    repo = _EditorialRepo(platform="telegraph", credentials={})
    repo.profile.medium_id = 2
    repo.profile.enabled = True
    repo.profile.connection_status = "connected"
    future_at = (utc_now_naive() + timedelta(hours=3)).replace(microsecond=0)
    repo.topic.medium_id = 2
    repo.topic.reservation_id = 44
    repo.topic.target_publish_at = future_at
    repo.topic.brief_json = {}
    repo.topic_reference_is_current = lambda *_args, **_kwargs: True

    reservation = SimpleNamespace(
        id=44,
        medium_id=2,
        website_id=7,
        status="reserved",
        scheduled_at=future_at,
    )

    class _MediumServiceStub:
        def __init__(self) -> None:
            self.repo = SimpleNamespace(
                reservation=lambda medium_id, reservation_id: (
                    reservation if medium_id == 2 and reservation_id == 44 else None
                )
            )
            self.validate_calls: list[bool] = []

        def ensure_website_assigned(self, _medium_id: int, _website_id: int) -> None:
            return None

        def validate_reservation_for_publication(
            self,
            medium_id: int,
            reservation_id: int,
            website_id: int,
            *,
            publish_at: datetime | None = None,
            require_due: bool = True,
        ):
            self.validate_calls.append(require_due)
            now = publish_at or utc_now_naive()
            if require_due and reservation.scheduled_at > now:
                raise ConflictError(
                    "Publication cannot run before its reserved schedule time.",
                    code="MEDIUM_SLOT_NOT_DUE",
                )
            return reservation

    dispatched: list[int] = []
    medium_stub = _MediumServiceStub()
    service = _service(
        repo,
        httpx.MockTransport(lambda _req: pytest.fail("Should not publish before planned time")),
    )
    service.medium_service = medium_stub
    service.dispatcher = dispatched.append
    service._assigned_medium = lambda _website_id, _medium_id: None

    queued = service.enqueue_publication(
        7,
        3,
        repo.profile.id,
        requested_status="publish",
        available_at=None,
        dispatch=True,
    )

    assert dispatched == []
    assert queued.job.status == "queued"
    assert queued.job.available_at == future_at
    assert queued.job.result_json["stage"] == "scheduled"
    assert queued.job.result_json["scheduled_at"] == future_at.isoformat()
    assert repo.records[0].publication_type == "scheduled"
    assert repo.records[0].scheduled_at == future_at
    assert "planned post date" in queued.notice.lower()
    assert medium_stub.validate_calls == [False]

    # Executing early still enforces require_due=True and refuses early publish.
    early = service.execute_job(queued.job.id)
    assert early.status == "failed"
    assert "reserved schedule time" in (early.error_message or "")
    assert medium_stub.validate_calls == [False, True]


def _planned_draft(platform, *, website=False):
    repo = _EditorialRepo(platform=platform, credentials={})
    repo.article.status = "pending_review"
    repo.article.topic = repo.topic
    repo.article.featured_media_id = None
    repo.article.seo_title = repo.article.title
    repo.article.body_markdown = "Safe content."
    repo.article.focus_keyphrase = "Safe content"
    repo.article.secondary_keywords_json = []
    repo.topic.medium_id = None if website else 2
    repo.topic.brief_json = {}
    repo.topic.target_publish_at = (utc_now_naive() + timedelta(hours=2)).replace(microsecond=0)
    repo.profile.medium_id = repo.topic.medium_id
    repo.profile.enabled = True
    repo.profile.auto_publish_enabled = False
    repo.profile.connection_status = "connected"
    repo.profile.last_verified_at = utc_now_naive()
    repo.topic_reference_is_current = Mock(return_value=True)
    repo.get_profile_for_medium = Mock(return_value=repo.profile)
    repo.latest_article_revision_id = Mock(return_value=17)
    repo.website_blog_profile_id = Mock(return_value=repo.profile.id)
    repo.list_publication_jobs_for_article = lambda _: list(repo.jobs.values())
    publisher = _service(repo, httpx.MockTransport(lambda _: pytest.fail("Unexpected API call")))
    publisher.dispatcher = Mock(side_effect=AssertionError("Bypassed the scheduled worker"))
    publisher.website_repo.get_by_id = lambda _: SimpleNamespace(
        id=7, domain="cms.example.com", status="active",
    )
    publisher.medium_service = Mock()
    publisher.medium_service.repo.reservation.return_value = SimpleNamespace(
        status="planned", scheduled_at=repo.topic.target_publish_at,
    )
    publisher.medium_service.validate_reservation_for_publication.return_value = None
    service = EditorialService(
        settings=publisher.settings, website_repo=publisher.website_repo, content_repo=Mock(),
        keyword_repo=Mock(), editorial_repo=repo, fetcher=Mock(),
        article_publishing_service=publisher,
    )
    return repo, service, publisher


@pytest.mark.parametrize("platform", ["telegraph", "wordpress", "wordpress_com", "blogger"])
def test_approval_schedules_assigned_editorial_medium_and_only_publishes_once(platform):
    repo, service, publisher = _planned_draft(platform)
    reserved_at = repo.topic.target_publish_at + timedelta(minutes=10)
    publisher.medium_service.repo.reservation.return_value.scheduled_at = reserved_at
    saved = service.approve_article(7, 3, user_id=11)
    assert saved.status == "scheduled"
    job, = repo.jobs.values()
    assert job.status == "queued" and job.requested_status == "publish"
    assert job.available_at == reserved_at
    assert job.result_json["approved_revision_id"] == 17
    assert repo.records[0].scheduled_at == reserved_at
    assert repo.records[0].publication_type == "scheduled"
    publisher.dispatcher.assert_not_called()
    with pytest.raises(ConflictError):
        service.approve_article(7, 3, user_id=11)
    assert len(repo.jobs) == 1

    publisher._publish_article = Mock(return_value={
        "status": "publish", "external_id": "test-id", "wordpress_site_id": None,
        "published_url": "https://cms.example.com/approved-article", "response": {},
        "scheduled_at": job.result_json["scheduled_at"],
    })
    # Simulate a worker reaching the reserved time. Claims in production use MySQL.
    job.available_at = utc_now_naive()
    assert publisher.execute_job(job.id).status == "completed"
    assert publisher.execute_job(job.id).status == "completed"
    publisher._publish_article.assert_called_once()
    assert saved.status == "published"
    assert repo.records[0].status == "published"


def test_approved_medium_draft_edit_cancels_queued_revision_and_requires_reapproval():
    repo, service, publisher = _planned_draft("telegraph")
    service.approve_article(7, 3, user_id=11)
    job, = repo.jobs.values()
    edited = service.save_article(
        7, 3, {"title": "Edited article", "body_html": "<p>Changed body</p>"}, user_id=11,
    )
    assert edited.status == "draft"
    assert repo.records[0].status == job.status == "cancelled"
    with pytest.raises(ConflictError):
        publisher.retry_job(job.id)
    repo.latest_article_revision_id.return_value = 19
    service.approve_article(7, 3, user_id=11)
    assert len(repo.jobs) == 2
    assert repo.jobs[2].result_json["approved_revision_id"] == 19


def test_planned_website_article_uses_only_configured_verified_site_and_checks_it_again():
    repo, service, publisher = _planned_draft("wordpress", website=True)
    saved = service.approve_article(7, 3, user_id=11)
    assert saved.status == "scheduled"
    job, = repo.jobs.values()
    assert job.profile_id == repo.profile.id
    assert job.available_at == repo.topic.target_publish_at
    repo.get_profile_for_medium.assert_not_called()
    assert job.result_json["website_cms"]
    with pytest.raises(ConflictError):
        publisher.execute_job(job.id)
    repo.website_blog_profile_id.return_value = None
    job.available_at = utc_now_naive()
    assert publisher.execute_job(job.id, website_blog_id=7).status == "failed"
    assert "destination" in job.error_message


def test_manual_or_undated_article_approval_does_not_guess_a_destination_or_publish_time():
    repo, service, _ = _planned_draft("wordpress", website=True)
    repo.website_blog_profile_id.return_value = None
    assert service.approve_article(7, 3, user_id=11).status == "approved"
    assert not repo.jobs
    repo, service, _ = _planned_draft("telegraph")
    repo.topic.target_publish_at = None
    assert service.approve_article(7, 3, user_id=11).status == "approved"
    assert not repo.jobs


def test_website_cms_profile_stays_website_scoped():
    from app.repositories.editorial_repo import SQLAlchemyEditorialRepository

    db = Mock()
    profile = SQLAlchemyEditorialRepository(db).create_profile({
        "website_id": 7, "platform": "wordpress", "name": "My own website",
    })
    assert profile.medium_id is None
    db.add.assert_called_once_with(profile)


@pytest.mark.parametrize("hours", [-2, 3])
def test_weekly_website_blog_queues_approved_slot_including_late_approval(monkeypatch, hours):
    from app.services.editorial import website_blog_publication as weekly

    repo, service, publisher = _planned_draft("wordpress", website=True)
    repo.db = Mock()
    repo.topic.brief_json = {"website_blog": True}
    repo.article.blog_generation_json = {}
    service.settings.automation_managed_schedules = True
    before = utc_now_naive().replace(microsecond=0)
    slot = SimpleNamespace(
        id=2, article_id=3, website_id=7, planned_at=before + timedelta(hours=hours),
        scheduled_at=None, actual_published_at=None, approved_revision_id=None,
        active_keyword_hash="test", publication_job_id=None,
    )
    blogs = Mock()
    blogs.settings.return_value = SimpleNamespace(
        publishing_profile_id=12, posts=3, frequency="weekly",
    )
    blogs.website.return_value = publisher.website_repo.get_by_id(7)
    blogs.slot_for_article.return_value = slot
    blogs.latest_revision_id.return_value = 19
    blogs.ai_job.return_value = None
    blogs.active_slots.return_value = [slot]
    blogs.existing_topics.return_value = []
    blogs.visible_publication_times.return_value = []
    monkeypatch.setattr(weekly, "SQLAlchemyBlogGenerationRepository", lambda _db: blogs)
    validation = Mock()
    monkeypatch.setattr(weekly, "validate_website_blog", validation)
    saved = service.approve_article(7, 3, user_id=11)
    assert saved.status == "scheduled"
    job, = repo.jobs.values()
    assert slot.publication_job_id == job.id
    assert job.result_json["website_blog"] is True
    assert job.result_json["approved_revision_id"] == 19
    assert job.available_at == slot.scheduled_at
    if hours > 0:
        assert slot.scheduled_at == slot.planned_at
    else:
        assert before <= slot.scheduled_at <= utc_now_naive()
    validation.assert_called_once()
    publisher.dispatcher.assert_not_called()
    with pytest.raises(ConflictError):
        service.approve_article(7, 3, user_id=11)
    assert len(repo.jobs) == 1
