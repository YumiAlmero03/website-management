import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet

from app.core.exceptions import ConflictError
from app.core.security import encrypt_secret
from app.services.editorial.article_publishing_service import ArticlePublisherHttpClient
from app.services.wordpress_com_service import WordPressComService


class _Database:
    def __init__(self, record) -> None:
        self.record = record
        self.commits = 0

    def scalar(self, _statement):
        return self.record

    def commit(self):
        self.commits += 1

    def rollback(self):
        return None


class _EditorialRepository:
    def __init__(self, profile) -> None:
        self.profile = profile
        self.article = SimpleNamespace(
            id=5,
            website_id=7,
            topic_id=9,
            status="scheduled",
        )
        self.topic = SimpleNamespace(reservation_id=44, target_publish_at=None)

    def get_profile_for_medium(self, _medium_id: int):
        return self.profile

    def get_article_by_id(self, _article_id: int):
        return self.article

    def save_article(self, article, data, **_kwargs):
        for key, value in data.items():
            setattr(article, key, value)
        return article

    def get_topic(self, _website_id: int, _topic_id: int):
        return self.topic

    def update_topic(self, topic, data, *, commit: bool = True):
        for key, value in data.items():
            setattr(topic, key, value)
        return topic


class _MediumService:
    def __init__(self, *, reschedule_error: Exception | None = None) -> None:
        self.reservation = SimpleNamespace(status="reserved")
        self.reschedule_error = reschedule_error
        self.rescheduled: list[tuple[int, int, datetime]] = []
        self.transitions: list[tuple[int, int, str]] = []
        self.repo = SimpleNamespace(reservation=lambda *_args: self.reservation)

    def get_medium(self, _medium_id: int):
        return SimpleNamespace(
            category="editorial",
            platform_key="wordpress_com",
            is_archived=False,
            is_active=True,
            profile_url="https://example.wordpress.com",
        )

    def validate_assignment(self, *_args, **_kwargs):
        return None

    def reschedule_reservation(
        self, medium_id: int, reservation_id: int, scheduled_at: datetime, *, commit: bool
    ):
        if self.reschedule_error:
            raise self.reschedule_error
        self.rescheduled.append((medium_id, reservation_id, scheduled_at))

    def transition_reservation(self, medium_id: int, reservation_id: int, status: str):
        self.transitions.append((medium_id, reservation_id, status))
        self.reservation.status = status


def _service(transport: httpx.MockTransport, *, reschedule_error: Exception | None = None):
    key = Fernet.generate_key().decode()
    profile = SimpleNamespace(
        id=12,
        medium_id=6,
        platform="wordpress_com",
        account_id="123456789",
        encrypted_credentials=encrypt_secret(json.dumps({"access_token": "test-token"}), key),
    )
    record = SimpleNamespace(
        id=1,
        article_id=5,
        medium_id=6,
        profile_id=12,
        external_id="321",
        status="scheduled",
        scheduled_at=None,
        error_message=None,
        response_json={},
    )
    settings = SimpleNamespace(
        app_encryption_key=key,
        trusted_internal_host_set=frozenset(),
        scanner_user_agent="ContentHubAI-Test/1.0",
    )
    database = _Database(record)
    editorial_repo = _EditorialRepository(profile)
    medium_service = _MediumService(reschedule_error=reschedule_error)
    http = ArticlePublisherHttpClient(settings=settings, transport=transport)
    service = WordPressComService(
        db=database,
        settings=settings,
        settings_repo=SimpleNamespace(),
        editorial_repo=editorial_repo,
        medium_service=medium_service,
        http_client=http,
    )
    return service, database, editorial_repo, medium_service, record


def test_cancel_updates_local_article_and_releases_posting_reservation() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"id": 321, "status": "future"})
        return httpx.Response(200, json={"id": 321, "status": "draft"})

    service, database, editorial_repo, medium_service, record = _service(
        httpx.MockTransport(handler)
    )

    result = service.cancel_scheduled_post(6, 321)

    assert result["status"] == "draft"
    assert record.status == "cancelled"
    assert editorial_repo.article.status == "approved"
    assert medium_service.transitions == [(6, 44, "cancelled")]
    assert database.commits == 1


def test_reschedule_updates_remote_utc_time_and_local_reservation() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"id": 321, "status": "future"})
        return httpx.Response(200, json={"id": 321, "status": "future"})

    service, database, editorial_repo, medium_service, record = _service(
        httpx.MockTransport(handler)
    )
    scheduled_at = datetime.now(UTC) + timedelta(days=2)

    result = service.reschedule_post(6, 321, scheduled_at)

    expected_utc = scheduled_at.replace(microsecond=0)
    payload = json.loads(seen[1].content)
    assert result["status"] == "future"
    assert payload["date_gmt"] == expected_utc.replace(tzinfo=None).isoformat(
        timespec="seconds"
    )
    assert medium_service.rescheduled == [
        (6, 44, expected_utc.replace(tzinfo=None))
    ]
    assert record.scheduled_at == expected_utc.replace(tzinfo=None)
    assert editorial_repo.topic.target_publish_at == expected_utc.replace(tzinfo=None)
    assert database.commits == 1


def test_reschedule_checks_posting_limits_before_remote_mutation() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"id": 321, "status": "future"})

    service, _database, _editorial_repo, _medium_service, _record = _service(
        httpx.MockTransport(handler),
        reschedule_error=ConflictError("Posting limit reached."),
    )

    with pytest.raises(ConflictError, match="Posting limit"):
        service.reschedule_post(6, 321, datetime.now(UTC) + timedelta(days=2))

    assert [request.method for request in requests] == ["GET"]
