from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.dependencies import get_editorial_service
from app.core.exceptions import ConflictError, ValidationAppError
from app.services.ai.banned_word_matching import BannedWordMatcher
from app.services.editorial import editorial_service
from app.services.editorial.editorial_service import EditorialService


class _EditorialRepo:
    def __init__(self) -> None:
        self.article = SimpleNamespace(
            id=3,
            website_id=7,
            topic_id=9,
            featured_media_id=None,
            title="A test article",
            slug="a-test-article",
            focus_keyphrase="test topic",
            secondary_keywords_json=[],
            seo_title="A test article",
            meta_description="",
            body_html="<p>Article body</p>",
            body_markdown="Article body",
            status="draft",
            created_at=datetime(2026, 1, 1),
            updated_at=datetime(2026, 1, 1),
        )
        self.records: list[SimpleNamespace] = []
        self.saved_article_data: dict | None = None

    def get_topic(self, website_id: int, topic_id: int) -> SimpleNamespace | None:
        if website_id == self.article.website_id and topic_id == self.article.topic_id:
            return SimpleNamespace(id=topic_id, medium_id=None)
        return None

    def get_article(self, website_id: int, article_id: int, *, for_update: bool = False):
        return self.article if website_id == 7 and article_id == 3 else None

    def list_publication_records(self, _article_id: int):
        return self.records

    def create_publication_record(self, data: dict):
        record = SimpleNamespace(
            **data,
            id=1,
            created_at=datetime(2026, 1, 1),
            updated_at=datetime(2026, 1, 1),
        )
        self.records.append(record)
        return record

    def save_article(self, _article, data: dict, **_kwargs):
        self.saved_article_data = data
        self.article = SimpleNamespace(**{**vars(self.article), **data})
        return self.article


def _service(repo: _EditorialRepo) -> EditorialService:
    return EditorialService(
        settings=SimpleNamespace(),
        website_repo=SimpleNamespace(),
        content_repo=SimpleNamespace(),
        keyword_repo=SimpleNamespace(),
        editorial_repo=repo,
        fetcher=SimpleNamespace(),
    )


def test_manual_publication_is_explicitly_unverified_and_idempotent() -> None:
    repo = _EditorialRepo()
    service = _service(repo)

    record = service.record_manual_publication(7, 3, "https://example.test/article", user_id=11)

    assert record.platform == "manual"
    assert record.administrator_reported is True
    assert record.api_verified is False
    assert record.response_json["verification"] == "administrator_reported"
    assert repo.saved_article_data is not None
    assert repo.saved_article_data["status"] == "published"

    with pytest.raises(ConflictError):
        service.record_manual_publication(7, 3, "https://example.test/article", user_id=11)


def test_article_workspace_requires_approved_topic() -> None:
    topic = SimpleNamespace(id=9, status="idea")
    repo = SimpleNamespace(get_topic=lambda _website_id, _topic_id: topic)
    service = EditorialService(
        settings=SimpleNamespace(),
        website_repo=SimpleNamespace(),
        content_repo=SimpleNamespace(),
        keyword_repo=SimpleNamespace(),
        editorial_repo=repo,
        fetcher=SimpleNamespace(),
    )

    with pytest.raises(ConflictError, match="Approve the editorial topic"):
        service.create_article(7, 9, user_id=11)


def test_article_editor_save_and_reopen_preserves_document_and_metadata(
    app: Any, auth_client: tuple[Any, str],
) -> None:
    repo = _EditorialRepo()
    repo.article.status = "approved"
    app.dependency_overrides[get_editorial_service] = lambda: _service(repo)
    client, csrf = auth_client
    endpoint = "/api/v1/editorial/websites/7/articles/3"
    body = (
        '<h2>Updated section</h2><p><a href="https://example.test/guide">Read the guide</a></p>'
        '<img src="https://example.test/guide.png" alt="Guide image">'
    )
    saved = client.put(endpoint, headers={"X-CSRF-Token": csrf}, json={
        "title": "Edited title",
        "slug": "a-test-article",
        "focus_keyphrase": "guide",
        "secondary_keywords": ["editorial example"],
        "seo_title": "Updated SEO title",
        "meta_description": "Updated meta description.",
        "body_html": body,
        "body_markdown": "Old Markdown from earlier revision",
        "status": "draft",
        "featured_media_id": 24,
    })
    assert saved.status_code == 200

    reopened = client.get(endpoint)
    assert reopened.status_code == 200
    article = reopened.json()
    assert article == saved.json()
    assert article["status"] == "draft"
    assert article["seo_title"] == "Updated SEO title"
    assert article["meta_description"] == "Updated meta description."
    assert article["secondary_keywords_json"] == ["editorial example"]
    assert article["featured_media_id"] == 24
    assert "<h2>Updated section</h2>" in article["body_html"]
    assert 'href="https://example.test/guide"' in article["body_html"]
    assert 'alt="Guide image"' in article["body_html"]
    assert "## Updated section" in article["body_markdown"]
    assert "[Read the guide](https://example.test/guide)" in article["body_markdown"]
    assert "![Guide image](https://example.test/guide.png)" in article["body_markdown"]


def test_article_manual_edit_rechecks_banned_words_and_allows_approval(monkeypatch) -> None:
    repo = _EditorialRepo()
    service = _service(repo)
    matcher = BannedWordMatcher(["limited offer"])
    monkeypatch.setattr(editorial_service, "banned_words_for_repository", lambda _repo: matcher)
    draft = {
        "title": "A test article",
        "body_html": (
            '<h2>Conclusion</h2><p>A <strong>limited</strong> offer appears here.</p>'
            '<p><a href="https://example.test/limited-offer">Reference link</a></p>'
        ),
        "status": "draft",
    }

    saved = service.save_article(7, 3, draft, user_id=11)

    assert saved.status == "needs_review"
    assert saved.banned_word_violations_json == [
        {"phrase": "limited offer", "section": "Ending (Conclusion)", "count": 1},
    ]
    with pytest.raises(ValidationAppError, match="Banned wording"):
        service.approve_article(7, 3, user_id=11)

    draft["body_html"] = draft["body_html"].replace("<strong>limited</strong> offer", "new example")
    draft["status"] = "needs_review"
    saved = service.save_article(7, 3, draft, user_id=11)

    assert saved.status == "draft"
    assert saved.banned_word_violations_json == []
    assert service.approve_article(7, 3, user_id=11).status == "approved"
