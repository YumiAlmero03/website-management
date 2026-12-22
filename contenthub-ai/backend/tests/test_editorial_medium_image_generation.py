from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from PIL import Image

from app.config import Settings
from app.core.dependencies import get_editorial_service, require_admin, require_csrf
from app.core.exceptions import AppError
from app.core.security import encrypt_secret
from app.models.base import utc_now_naive
from app.routers import editorial as editorial_router
from app.services.ai.exceptions import AiProviderNotConfiguredError
from app.services.editorial import blog_generation
from app.services.editorial.article_publishing_service import (
    ArticlePublisherHttpClient,
    ArticlePublishingService,
)
from app.services.editorial.blog_research import BlogResearchResult
from app.services.editorial.editorial_images import is_editorial_medium_article
from app.services.editorial.editorial_service import EditorialService
from app.services.social_image_generation_service import SocialImageGenerationService
from tests.test_blog_generation_workflow import GENERATION_LINKS, LINKS, MARKDOWN
from tests.test_phase5_article_generation import _enqueue, _service
from tests.test_phase5_article_publishing import _EditorialRepo as _PubRepo
from tests.test_phase5_article_publishing import _verified_profile


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), color=(15, 118, 110)).save(buf, format="PNG")
    return buf.getvalue()


class _FakeMemoryMediaRepo:
    def __init__(self) -> None:
        self.items: dict[int, Any] = {}
        self.next_id = 1

    def create(self, **kwargs: Any) -> Any:
        row = SimpleNamespace(id=self.next_id, created_at=utc_now_naive(), **kwargs)
        self.items[row.id] = row
        self.next_id += 1
        return row

    def get_by_id(self, media_id: int) -> Any | None:
        return self.items.get(media_id)


def _editorial_settings(tmp_path: Path) -> Settings:
    return Settings(
        app_url="https://contenthub.example.test",
        public_media_base_url="https://contenthub.example.test",
        app_secret_key="0" * 64,
        app_encryption_key=Fernet.generate_key().decode(),
        db_password="test-password",
        storage_root=str(tmp_path),
    )


def _setup_editorial_generation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    category: str = "editorial",
    article_type: str = "article",
    medium_id: int | None = 21,
):
    service, ai_repo, editorial_repo, provider = _service()
    key = Fernet.generate_key().decode()
    service.settings = _editorial_settings(tmp_path)
    key = service.settings.app_encryption_key
    ai_repo.get_default_provider = lambda: SimpleNamespace(  # type: ignore[attr-defined]
        id=5,
        provider_type="gemini",
        generation_enabled=True,
        encrypted_api_key=encrypt_secret("fake-gemini-key", key),
    )
    media_repo = _FakeMemoryMediaRepo()
    img_bytes = _png_bytes()
    prompts_called: list[str] = []

    class _ImageClient:
        def generate_image(self, *, prompt: str, **_kwargs: Any) -> bytes:
            prompts_called.append(prompt)
            return img_bytes

    image_service = SocialImageGenerationService(
        settings=service.settings,
        ai_repo=ai_repo,
        media_repo=media_repo,
        provider_client=_ImageClient(),
    )
    service.image_generation_service = image_service

    editorial_repo.topic.medium_id = medium_id
    editorial_repo.topic.post_type = "random_post" if medium_id else None
    editorial_repo.topic.article_type = article_type
    editorial_repo.topic.content_source_id = None
    editorial_repo.topic.source_item_id = None

    monkeypatch.setattr(
        editorial_repo,
        "destination_instructions",
        lambda _topic: {
            "medium_notes": "Keep sections crisp.",
            "platform": "wordpress_com",
            "category": category,
        },
        raising=False,
    )
    monkeypatch.setattr(
        editorial_repo, "topic_reference_is_current", lambda _topic: True, raising=False
    )

    if medium_id is None:
        editorial_repo.article.title = "Test topic"
        editorial_repo.topic.brief_json = {"outline": ["Choose a starting point", "Conclusion"]}
        link_service = SimpleNamespace(
            select=lambda *_a, **_kw: GENERATION_LINKS,
            homepage=lambda _site: LINKS[0],
            candidates=lambda _site, **_kw: LINKS[1:],
        )
        monkeypatch.setattr(
            blog_generation, "BlogLinkService", lambda *_args, **_kw: link_service
        )
        monkeypatch.setattr(
            blog_generation,
            "BlogResearchService",
            lambda *_args, **_kw: SimpleNamespace(
                prepare=lambda *_a, **_kw: BlogResearchResult(required=False, sports=False)
            ),
        )
        provider.response = {
            "seo_title": "Test topic",
            "blog_title": "Test topic",
            "meta_description": "A practical walk-through with related resources.",
            "suggested_slug": "test-topic",
            "body_markdown": MARKDOWN,
            "references_used": [],
        }
    else:
        body_words_1 = " ".join(["analysis"] * 170)
        body_words_2 = " ".join(["strategy"] * 160)
        provider.response = {
            "title": "Sports Odds Guide for Beginners",
            "seo_title": "Sports Odds Guide for Beginners",
            "meta_description": (
                "Learn how fractional and decimal odds work before placing a wager."
            ),
            "body_html": (
                f"<h2>Understanding Decimal Odds</h2><p>{body_words_1}</p>"
                f"<h2>Comparing Payout Margins</h2><p>{body_words_2}</p>"
                "<h2>Conclusion</h2><p>Compare lines carefully before wagering.</p>"
            ),
        }
    return service, ai_repo, editorial_repo, media_repo, prompts_called


def test_medium_blog_generator_creates_featured_and_inline_images_for_editorial_article(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    service, ai_repo, editorial_repo, media_repo, prompts = _setup_editorial_generation(
        monkeypatch, tmp_path, category="editorial", article_type="article", medium_id=21
    )

    result = service.execute_job(_enqueue(service).id)

    assert result.status == "completed", result.error_message
    assert result.result_summary["image_requests"] == 3
    assert len(prompts) == 3
    assert len(media_repo.items) == 3
    assert editorial_repo.article.featured_media_id == 1
    assert editorial_repo.article.body_html.count("<img") == 2
    assert editorial_repo.article.body_markdown.count("![Illustration for ") == 2
    assert "/api/v1/media/public/2/" in editorial_repo.article.body_html
    assert "/api/v1/media/public/3/" in editorial_repo.article.body_html
    assert "Understanding Decimal Odds" in prompts[1]
    assert "Comparing Payout Margins" in prompts[2]
    image_logs = [log for log in ai_repo.logs if log["task_type"] == "editorial_image_generation"]
    assert len(image_logs) == 3


@pytest.mark.parametrize(
    ("topic_kwargs", "medium_kwargs", "destination_ctx", "expected"),
    [
        (
            {"medium_id": 21, "article_type": "article"},
            {"category": "editorial", "is_archived": False},
            None,
            True,
        ),
        (
            {"medium_id": 21, "article_type": "article"},
            None,
            {"category": "editorial"},
            True,
        ),
        (
            {"medium_id": None, "article_type": "article"},
            {"category": "editorial", "is_archived": False},
            None,
            False,
        ),
        (
            {"medium_id": 21, "article_type": "article", "brief_json": {"website_blog": True}},
            {"category": "editorial", "is_archived": False},
            None,
            False,
        ),
        (
            {"medium_id": 21, "article_type": "content_update"},
            {"category": "editorial", "is_archived": False},
            None,
            False,
        ),
        (
            {"medium_id": 21, "article_type": "article"},
            {"category": "social", "is_archived": False},
            None,
            False,
        ),
        (
            {"medium_id": 21, "article_type": "article"},
            {"category": "manual", "is_archived": False},
            None,
            False,
        ),
        (
            {"medium_id": 21, "article_type": "article"},
            {"category": "editorial", "is_archived": True},
            None,
            False,
        ),
    ],
)
def test_is_editorial_medium_article_eligibility_rules(
    topic_kwargs: dict[str, Any],
    medium_kwargs: dict[str, Any] | None,
    destination_ctx: dict[str, Any] | None,
    expected: bool,
) -> None:
    topic = SimpleNamespace(**{"brief_json": {}, **topic_kwargs})
    medium = SimpleNamespace(**medium_kwargs) if medium_kwargs else None
    assert (
        is_editorial_medium_article(topic, medium=medium, destination_context=destination_ctx)
        is expected
    )


@pytest.mark.parametrize(
    ("category", "article_type", "medium_id"),
    [
        ("social", "article", 21),
        ("manual", "article", 21),
        ("editorial", "content_update", 21),
    ],
)
def test_medium_blog_generator_skips_images_outside_editorial_medium_articles(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    category: str,
    article_type: str,
    medium_id: int | None,
) -> None:
    service, _ai_repo, editorial_repo, media_repo, prompts = _setup_editorial_generation(
        monkeypatch, tmp_path, category=category, article_type=article_type, medium_id=medium_id
    )

    result = service.execute_job(_enqueue(service).id)

    assert result.status == "completed", result.error_message
    assert result.result_summary["image_requests"] == 0
    assert prompts == []
    assert media_repo.items == {}
    assert editorial_repo.article.featured_media_id is None
    assert "<img" not in editorial_repo.article.body_html


def test_medium_blog_generator_never_runs_editorial_medium_image_step_without_medium(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    service, ai_repo, editorial_repo, _media_repo, _prompts = _setup_editorial_generation(
        monkeypatch, tmp_path, category="editorial", article_type="article", medium_id=None
    )

    result = service.execute_job(_enqueue(service).id)

    assert result.status == "completed", result.error_message
    assert editorial_repo.article.featured_media_id is None
    assert [log for log in ai_repo.logs if log["task_type"] == "editorial_image_generation"] == []


def test_medium_blog_generator_keeps_copy_for_review_when_image_generation_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    service, _ai_repo, editorial_repo, _media_repo, _prompts = _setup_editorial_generation(
        monkeypatch, tmp_path
    )
    service.image_generation_service = SimpleNamespace(  # type: ignore[assignment]
        generate_for_website=lambda **_kw: (_ for _ in ()).throw(
            AiProviderNotConfiguredError("Gemini image quota unavailable.")
        )
    )

    result = service.execute_job(_enqueue(service).id)

    assert result.status == "failed"
    assert editorial_repo.article.status == "needs_review"
    assert "Understanding Decimal Odds" in editorial_repo.article.body_html
    assert (
        "Article image generation needs review"
        in editorial_repo.article.blog_generation_json["issues"][0]
    )


def _route_app(
    tmp_path: Path,
    *,
    category: str = "editorial",
    article_type: str = "article",
    medium_id: int | None = 15,
    status_value: str = "approved",
    website_blog: bool = False,
):
    settings = _editorial_settings(tmp_path)
    media_repo = _FakeMemoryMediaRepo()
    ai_logs: list[dict[str, Any]] = []
    ai_repo = SimpleNamespace(
        get_default_provider=lambda: SimpleNamespace(
            id=8,
            provider_type="gemini",
            generation_enabled=True,
            encrypted_api_key=encrypt_secret("gemini-secret", settings.app_encryption_key),
        ),
        create_log=lambda data, commit=True: (
            ai_logs.append(data) or SimpleNamespace(id=len(ai_logs), **data)
        ),
    )
    image_service = SocialImageGenerationService(
        settings=settings,
        ai_repo=ai_repo,  # type: ignore[arg-type]
        media_repo=media_repo,  # type: ignore[arg-type]
        provider_client=SimpleNamespace(generate_image=lambda **_kw: _png_bytes()),
    )
    topic = SimpleNamespace(
        id=9,
        website_id=7,
        medium_id=medium_id,
        article_type=article_type,
        title="Guide to LiveOdds",
        focus_keyphrase="liveodds guide",
        brief_json={"website_blog": True} if website_blog else {},
    )
    article = SimpleNamespace(
        id=3,
        website_id=7,
        topic_id=9,
        topic=topic,
        medium_id=medium_id,
        article_scope="medium" if medium_id is not None else "website",
        article_type=article_type,
        featured_media_id=None,
        title="Guide to LiveOdds",
        slug="guide-to-liveodds",
        focus_keyphrase="liveodds guide",
        secondary_keywords_json=[],
        seo_title="Guide to LiveOdds",
        meta_description="Editorial walkthrough of LiveOdds features.",
        body_html="<p>Article body</p>",
        body_markdown="Article body",
        status=status_value,
        created_at=utc_now_naive(),
        updated_at=utc_now_naive(),
        blog_planner=False,
        website_blog=None,
        generation_issues=[],
        generation_missing_information=[],
        generation_ending_section="conclusion",
        banned_word_violations=[],
    )
    saved_notes: list[str] = []

    class _Repo:
        def get_article(self, website_id: int, article_id: int, **_kw: Any):
            return article if website_id == 7 and article_id == 3 else None

        def get_topic(self, website_id: int, topic_id: int, **_kw: Any):
            return topic if website_id == 7 and topic_id == 9 else None

        def save_article(
            self, art: Any, data: dict[str, Any], *, change_note: str = "", **_kw: Any
        ):
            saved_notes.append(change_note)
            for k, v in data.items():
                setattr(art, k, v)
            return art

    medium_service = SimpleNamespace(
        get_medium=lambda mid: SimpleNamespace(
            id=mid, category=category, is_archived=False, is_active=True
        )
    )
    editorial_svc = EditorialService(
        settings=settings,
        website_repo=SimpleNamespace(
            get_by_id=lambda wid: SimpleNamespace(id=wid) if wid == 7 else None
        ),
        content_repo=SimpleNamespace(),
        keyword_repo=SimpleNamespace(),
        editorial_repo=_Repo(),  # type: ignore[arg-type]
        fetcher=SimpleNamespace(),  # type: ignore[arg-type]
        medium_service=medium_service,  # type: ignore[arg-type]
        image_generation_service=image_service,
    )
    app = FastAPI()

    @app.exception_handler(AppError)
    async def _app_error_handler(_request: Any, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "code": exc.code},
            headers=exc.headers,
        )

    app.include_router(editorial_router.router, prefix="/api/v1")
    admin = SimpleNamespace(user=SimpleNamespace(id=1))
    app.dependency_overrides[require_admin] = lambda: admin
    app.dependency_overrides[require_csrf] = lambda: admin
    app.dependency_overrides[get_editorial_service] = lambda: editorial_svc
    return TestClient(app), article, media_repo, ai_logs, saved_notes


def test_posting_image_endpoint_generates_featured_and_inline_for_editorial_article(
    tmp_path: Path,
) -> None:
    client, article, media_repo, ai_logs, saved_notes = _route_app(tmp_path)

    res = client.post(
        "/api/v1/editorial/websites/7/articles/3/generate-image",
        json={"target": "featured"},
    )
    assert res.status_code == 201, res.text
    data = res.json()
    assert data["target"] == "featured"
    assert data["featured_media_id"] == 1
    assert data["public_url"].startswith("https://contenthub.example.test/api/v1/media/public/1/")
    assert article.featured_media_id == 1
    assert article.status == "approved"
    assert saved_notes == ["Generated featured image for posting"]
    assert ai_logs[0]["task_type"] == "editorial_image_generation"

    inline_res = client.post(
        "/api/v1/editorial/websites/7/articles/3/generate-image",
        json={"target": "inline", "prompt": "Stadium analytics dashboard editorial illustration"},
    )
    assert inline_res.status_code == 201, inline_res.text
    inline_data = inline_res.json()
    assert inline_data["target"] == "inline"
    assert inline_data["media"]["id"] == 2
    # Generating an inline image must keep existing featured_media_id untouched.
    assert inline_data["featured_media_id"] == 1
    assert article.featured_media_id == 1
    assert len(media_repo.items) == 2


@pytest.mark.parametrize(
    "kwargs",
    [
        {"category": "social", "medium_id": 15},
        {"category": "manual", "medium_id": 15},
        {"category": "editorial", "medium_id": None},
        {"category": "editorial", "medium_id": 15, "website_blog": True},
        {"category": "editorial", "medium_id": 15, "article_type": "content_update"},
        {"category": "editorial", "medium_id": 15, "status_value": "published"},
    ],
)
def test_posting_image_endpoint_rejects_non_editorial_or_non_article_targets(
    tmp_path: Path, kwargs: dict[str, Any]
) -> None:
    client, _article, media_repo, ai_logs, _ = _route_app(tmp_path, **kwargs)

    res = client.post(
        "/api/v1/editorial/websites/7/articles/3/generate-image",
        json={"target": "featured"},
    )

    assert res.status_code == 409
    assert media_repo.items == {}
    assert ai_logs == []


def test_wordpress_and_wordpress_com_publish_upload_generated_featured_media(
    tmp_path: Path,
) -> None:
    img_path = tmp_path / "images" / "editorial_7_test.png"
    img_path.parent.mkdir(parents=True, exist_ok=True)
    img_path.write_bytes(_png_bytes())
    media_repo = SimpleNamespace(
        get_by_id=lambda mid: SimpleNamespace(
            id=mid,
            file_name="editorial_7_test.png",
            file_path="images/editorial_7_test.png",
            mime_type="image/png",
        )
        if mid == 55
        else None
    )

    for platform in ("wordpress", "wordpress_com"):
        seen_media_upload: list[str] = []
        seen_post_body: list[dict[str, Any]] = []

        def handler(
            request: httpx.Request,
            uploads: list[str] = seen_media_upload,
            bodies: list[dict[str, Any]] = seen_post_body,
        ) -> httpx.Response:
            if request.method == "GET":
                return httpx.Response(200, json={"id": 1, "name": "Demo"})
            if request.url.path.endswith("/media"):
                uploads.append(request.url.path)
                return httpx.Response(
                    201,
                    json={"id": 909, "source_url": "https://cdn.example.test/909.png"},
                )
            bodies.append(json.loads(request.content.decode()))
            return httpx.Response(
                201,
                json={
                    "id": 77,
                    "link": "https://example.wordpress.com/post-77",
                    "status": "publish",
                },
            )

        creds = (
            {"username": "u", "application_password": "p"}
            if platform == "wordpress"
            else {"access_token": "tok"}
        )
        repo = _PubRepo(platform=platform, credentials=creds)
        repo.article.featured_media_id = 55
        settings = _editorial_settings(tmp_path)
        repo.profile.encrypted_credentials = encrypt_secret(
            json.dumps(creds), settings.app_encryption_key
        )
        website_repo = SimpleNamespace(
            get_by_id=lambda wid: SimpleNamespace(id=wid, status="active", domain="example.com")
        )
        http_client = ArticlePublisherHttpClient(
            settings=settings,
            transport=httpx.MockTransport(handler),
        )
        service = ArticlePublishingService(
            settings=settings,
            website_repo=website_repo,
            editorial_repo=repo,
            http_client=http_client,
            dispatcher=lambda _job_id: None,
            media_repo=media_repo,  # type: ignore[arg-type]
        )
        _verified_profile(service, repo)
        queued = service.enqueue_publication(7, 3, 12, requested_status="publish", dispatch=False)
        finished = service.execute_job(queued.job.id)

        assert finished.status == "completed"
        assert len(seen_media_upload) == 1
        assert seen_post_body[0]["featured_media"] == 909


def test_telegraph_embeds_generated_featured_image_when_public_https_configured(
    tmp_path: Path,
) -> None:
    payloads: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        form = parse_qs(request.content.decode())
        if request.url.path == "/getAccountInfo":
            return httpx.Response(200, json={"ok": True, "result": {"short_name": "ED"}})
        payloads.append(form["content"][0])
        return httpx.Response(
            200, json={"ok": True, "result": {"path": "ed-1", "url": "https://telegra.ph/ed-1"}}
        )

    creds = {"access_token": "mock-telegraph-token"}
    repo = _PubRepo(platform="telegraph", credentials=creds)
    repo.article.featured_media_id = 88
    settings = _editorial_settings(tmp_path)
    repo.profile.encrypted_credentials = encrypt_secret(
        json.dumps(creds), settings.app_encryption_key
    )
    website_repo = SimpleNamespace(
        get_by_id=lambda wid: SimpleNamespace(id=wid, status="active")
    )
    http_client = ArticlePublisherHttpClient(
        settings=settings,
        transport=httpx.MockTransport(handler),
    )
    service = ArticlePublishingService(
        settings=settings,
        website_repo=website_repo,
        editorial_repo=repo,
        http_client=http_client,
        dispatcher=lambda _job_id: None,
    )
    _verified_profile(service, repo)
    queued = service.enqueue_publication(7, 3, 12, requested_status="publish", dispatch=False)
    finished = service.execute_job(queued.job.id)

    assert finished.status == "completed"
    nodes = json.loads(payloads[0])
    assert nodes[0]["tag"] == "figure"
    assert nodes[0]["children"][0]["tag"] == "img"
    assert "/api/v1/media/public/88/" in nodes[0]["children"][0]["attrs"]["src"]
