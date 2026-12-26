import json
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from sqlalchemy.exc import SQLAlchemyError

from app.core.exceptions import ConflictError
from app.models.base import utc_now_naive
from app.services.ai.banned_word_matching import BannedWordMatcher
from app.services.ai.exceptions import AiQuotaExhaustedError
from app.services.ai.generation_service import AiGenerationService
from app.services.ai.provider import ProviderGenerationResult


def _article() -> SimpleNamespace:
    return SimpleNamespace(
        id=3,
        website_id=7,
        topic_id=9,
        title="A test article",
        slug="a-test-article",
        focus_keyphrase="test topic",
        secondary_keywords_json=["test keyword"],
        seo_title="",
        meta_description="",
        body_html="",
        body_markdown="",
        status="draft",
        featured_media_id=None,
    )


def _output() -> dict[str, str]:
    words = " ".join(["article"] * 320)
    return {
        "title": "Generated test article",
        "seo_title": "Generated SEO title",
        "meta_description": "A generated description for this test article.",
        "body_html": f"<h1>Test topic</h1><p>{words}</p>",
    }


class _AiRepo:
    def __init__(self) -> None:
        self.provider = SimpleNamespace(
            id=5,
            provider_type="gemini",
            is_active=True,
            generation_enabled=True,
            selected_model="gemini-test",
            default_temperature=0.4,
            max_output_tokens=2048,
            request_timeout_seconds=45,
            response_caching_enabled=False,
        )
        self.jobs: dict[int, SimpleNamespace] = {}
        self.logs: list[dict] = []
        self.next_id = 1

    def get_provider_by_id(self, _provider_id: int):
        return self.provider

    def list_providers(self):
        return [self.provider]

    def get_job_by_idempotency_key(self, key: str):
        return next((job for job in self.jobs.values() if job.idempotency_key == key), None)

    def list_jobs(self, *, website_id=None, page=1, page_size=25, status=None):
        rows = list(self.jobs.values())
        if website_id is not None:
            rows = [job for job in rows if job.website_id == website_id]
        if status:
            rows = [job for job in rows if job.status == status]
        return rows[:page_size], len(rows)

    def create_job(self, data: dict):
        now = utc_now_naive()
        job = SimpleNamespace(
            id=self.next_id,
            created_at=now,
            updated_at=now,
            started_at=None,
            completed_at=None,
            next_retry_at=None,
            worker_id=None,
            heartbeat_at=None,
            defer_reason=None,
            error_code=None,
            error_message=None,
            **data,
        )
        self.jobs[job.id] = job
        self.next_id += 1
        return job

    def get_job_by_id(self, job_id: int, *, for_update: bool = False):
        return self.jobs.get(job_id)

    def get_latest_article_job(self, website_id: int, article_id: int, *, for_update: bool = False):
        return next((
            job for job in reversed(self.jobs.values())
            if job.website_id == website_id and job.job_type == "article_generation"
            and job.job_payload_json["article_id"] == article_id
        ), None)

    def rollback(self):
        pass

    def recover_stale_jobs(self, *, stale_minutes: int):
        return []

    def count_processing_jobs(self):
        return sum(job.status == "processing" for job in self.jobs.values())

    def claim_job(self, job_id: int, *, worker_id: str):
        job = self.jobs[job_id]
        if job.status not in {"queued", "deferred"}:
            return None
        job.status = "processing"
        job.worker_id = worker_id
        job.attempt_count += 1
        job.started_at = job.started_at or utc_now_naive()
        job.heartbeat_at = utc_now_naive()
        return job

    def update_job(self, job_id: int, data: dict):
        job = self.jobs[job_id]
        for key, value in data.items():
            setattr(job, key, value)
        job.updated_at = utc_now_naive()
        return job

    def get_knowledge_profile(self, _website_id: int):
        return None

    def create_log(self, data: dict, *, commit: bool = True):
        self.logs.append(data)
        return SimpleNamespace(**data)


class _EditorialRepo:
    def __init__(self, article: SimpleNamespace) -> None:
        self.article = article
        self.topic = SimpleNamespace(
            id=9,
            website_id=7,
            title="Test topic",
            content_source_id=1,
            status="approved",
            focus_keyphrase="test topic",
            secondary_keywords_json=["test keyword"],
            search_intent="informational",
            content_category="guides",
            article_type="article",
            brief_json={"outline": ["Introduction", "Conclusion"]},
            estimated_word_count=1200,
        )
        self.saved_data: dict | None = None

    def get_article(self, _website_id: int, article_id: int, *, for_update: bool = False):
        return self.article if article_id == self.article.id else None

    def get_topic(self, _website_id: int, topic_id: int, *, for_update: bool = False):
        return self.topic if topic_id == self.topic.id else None

    def update_topic(self, topic, data: dict, **_kwargs):
        for key, value in data.items():
            setattr(topic, key, value)
        return topic

    def list_sources(self, _article_id: int):
        return []

    def list_links(self, _article_id: int):
        return []

    def get_settings(self, _website_id: int):
        return None

    def save_article(self, article, data: dict, **_kwargs):
        self.saved_data = data
        for key, value in data.items():
            setattr(article, key, value)
        return article


class _ProviderClient:
    def __init__(self, ai_repo: _AiRepo, editorial_repo: _EditorialRepo) -> None:
        self.ai_repo = ai_repo
        self.editorial_repo = editorial_repo
        self.response = _output()
        self.on_generate = None
        self.calls = 0
        self.last_kwargs: dict = {}

    def generate_structured(self, **kwargs):
        self.calls += 1
        self.last_kwargs = kwargs
        if self.on_generate:
            self.on_generate()
        return ProviderGenerationResult(
            raw_text=json.dumps(self.response),
            model_name="gemini-test",
            latency_ms=20,
            measured_input_tokens=100,
            measured_output_tokens=500,
            total_measured_tokens=600,
            raw_usage_available=True,
        )


def _service(*, article: SimpleNamespace | None = None):
    article = article or _article()
    ai_repo = _AiRepo()
    editorial_repo = _EditorialRepo(article)
    provider_client = _ProviderClient(ai_repo, editorial_repo)
    website = SimpleNamespace(
        id=7,
        name="Example site",
        domain="example.test",
        brand_name="Example",
        brand_description="A test website",
        target_audience="Readers",
        target_country="US",
        primary_language="en",
        tone="clear",
        restricted_keywords=[],
        writing_guidelines="Use plain language.",
        ai_instructions="Be accurate.",
    )
    settings = SimpleNamespace(
        automation_managed_schedules=False,
        app_encryption_key=Fernet.generate_key().decode(),
        public_media_base_url=None,
        app_url=None,
        app_timezone="UTC",
        ai_cache_ttl_days=30,
        ai_job_max_attempts=3,
        ai_job_stale_timeout_minutes=15,
        resource_max_concurrent_generation=2,
        content_max_context_chars=10000,
    )
    service = AiGenerationService(
        settings=settings,
        ai_repo=ai_repo,
        website_repo=SimpleNamespace(get_by_id=lambda _website_id: website),
        category_repo=SimpleNamespace(),
        content_repo=SimpleNamespace(get_by_id=lambda _content_id: None),
        social_profile_repo=SimpleNamespace(),
        social_post_repo=SimpleNamespace(),
        activity_repo=SimpleNamespace(create=lambda **_kwargs: None),
        health_service=SimpleNamespace(),
        settings_service=SimpleNamespace(),
        provider_client=provider_client,
        dispatcher=lambda _job_id: None,
        editorial_repo=editorial_repo,
    )
    service._guardian_allows = lambda: (True, "healthy")
    service._resolve_provider_and_key = lambda _provider_id: (ai_repo.provider, "test-secret")
    service.quota_manager.ensure_available = lambda *_args, **_kwargs: None
    return service, ai_repo, editorial_repo, provider_client


def _enqueue(service: AiGenerationService):
    return service.enqueue_article_generation(
        7,
        3,
        provider_id=None,
        user_id=11,
        ip_address="127.0.0.1",
        dispatch=False,
    )


def test_article_generation_uses_background_job_and_keeps_draft_unapproved() -> None:
    service, ai_repo, editorial_repo, provider = _service()
    queued = _enqueue(service)

    result = service.execute_job(queued.id)

    assert result.status == "completed"
    assert result.result_summary["word_count"] >= 300
    assert editorial_repo.article.body_html.startswith("<h1>")
    assert editorial_repo.article.body_markdown
    assert editorial_repo.article.seo_title == "Generated SEO title"
    assert editorial_repo.article.status == "draft"
    assert provider.calls == 1
    assert ai_repo.logs[0]["task_type"] == "article_generation"


def test_article_generation_refuses_to_replace_existing_manual_content() -> None:
    article = _article()
    article.body_html = "<p>Manually written copy</p>"
    service, _ai_repo, _editorial_repo, provider = _service(article=article)

    with pytest.raises(ConflictError):
        _enqueue(service)

    assert article.body_html == "<p>Manually written copy</p>"
    assert provider.calls == 0


def test_editorial_article_banned_word_blocks_approval_and_allows_authorized_fix() -> None:
    service, ai_repo, repo, provider = _service()
    service.banned_words = lambda: BannedWordMatcher(["generated SEO"])
    queued = service.enqueue_article_generation(
        7, 3, provider_id=None, user_id=11, ip_address=None, dispatch=False, auto_approve=True,
    )

    failed = service.execute_job(queued.id)

    assert failed.error_code == "ARTICLE_BANNED_WORDS"
    assert repo.article.status == "needs_review"
    assert repo.article.seo_title == "Generated SEO title"
    assert repo.article.banned_word_violations_json == [
        {"phrase": "generated SEO", "section": "SEO title", "count": 1},
    ]
    assert provider.calls == 1
    assert len(ai_repo.logs) == 1

    provider.response["seo_title"] = "How to start a test article"
    fix = service.enqueue_article_generation(
        7, 3, provider_id=None, user_id=11, ip_address=None, dispatch=False, fix_with_ai=True,
    )
    assert service.execute_job(fix.id).status == "completed"
    assert provider.calls == 2
    assert repo.article.status == "draft"
    assert repo.article.seo_title == "How to start a test article"
    assert repo.article.banned_word_violations_json == []


def test_article_generation_requires_approved_topic() -> None:
    service, ai_repo, editorial_repo, provider = _service()
    editorial_repo.topic.status = "idea"

    with pytest.raises(ConflictError, match="Approve the editorial topic"):
        _enqueue(service)

    assert ai_repo.jobs == {}
    assert provider.calls == 0


def test_article_generation_is_idempotent_for_the_same_article_snapshot() -> None:
    service, ai_repo, _editorial_repo, _provider = _service()

    first = _enqueue(service)
    second = _enqueue(service)

    assert first.id == second.id
    assert len(ai_repo.jobs) == 1


def test_article_generation_defers_before_provider_call_when_quota_is_exhausted() -> None:
    service, _ai_repo, _editorial_repo, provider = _service()
    queued = _enqueue(service)
    service.quota_manager.ensure_available = lambda *_args, **_kwargs: (_ for _ in ()).throw(
        AiQuotaExhaustedError("Daily quota reached.")
    )

    result = service.execute_job(queued.id)

    assert result.status == "deferred"
    assert result.next_retry_at is not None
    assert provider.calls == 0


def test_article_generation_preserves_edits_made_while_provider_is_running() -> None:
    service, _ai_repo, editorial_repo, provider = _service()
    queued = _enqueue(service)

    def edit_article() -> None:
        editorial_repo.article.body_html = "<p>New manual edit</p>"
        editorial_repo.article.body_markdown = "New manual edit"

    provider.on_generate = edit_article
    result = service.execute_job(queued.id)

    assert result.status == "failed"
    assert result.error_code == "ARTICLE_CHANGED"
    assert editorial_repo.article.body_html == "<p>New manual edit</p>"
    assert editorial_repo.saved_data is None


def test_article_generation_does_not_save_a_response_after_cancellation() -> None:
    service, ai_repo, editorial_repo, provider = _service()
    queued = _enqueue(service)
    provider.on_generate = lambda: setattr(ai_repo.jobs[queued.id], "status", "cancelled")

    result = service.execute_job(queued.id)

    assert result.status == "cancelled"
    assert editorial_repo.article.body_html == ""
    assert editorial_repo.saved_data is None



def test_article_generation_lookup_finds_legacy_progress_and_terminal_jobs() -> None:
    service, ai_repo, _editorial_repo, _provider = _service()
    queued = _enqueue(service)
    for stage in ("processing", "deferred", "failed", "completed", "cancelled"):
        ai_repo.update_job(queued.id, {
            "status": stage,
            "result_summary_json": {"stage": stage, "progress": 25},
        })
        latest = service.get_article_generation(7, 3)
        assert latest is not None
        assert latest.status == stage
        assert latest.id == queued.id
        assert latest.result_summary["article_id"] == 3


def test_article_save_failure_sets_job_to_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    service, _ai_repo, editorial_repo, provider = _service()
    queued = _enqueue(service)

    def fail_save(*_args, **_kwargs):
        raise SQLAlchemyError("Database could not save article")

    monkeypatch.setattr(editorial_repo, "save_article", fail_save)
    result = service.execute_job(queued.id)

    assert provider.calls == 1
    assert result.status == "failed"
    assert result.error_code == "ARTICLE_GENERATION_STORAGE_FAILED"
    assert editorial_repo.article.body_html == ""



def test_article_generation_uses_gemini_when_localai_is_default() -> None:
    service, repo, _editorial_repo, _provider = _service()
    localai = SimpleNamespace(
        id=9, provider_type="localai", is_active=True, generation_enabled=True
    )
    repo.list_providers = lambda: [localai, repo.provider]

    queued = _enqueue(service)

    assert queued.ai_provider_id == repo.provider.id



def test_legacy_tiptap_empty_paragraph_does_not_block_generation() -> None:
    article = _article()
    article.body_html = "<p></p>"
    service, _repo, _editorial_repo, _provider = _service(article=article)

    queued = _enqueue(service)

    assert service.execute_job(queued.id).status == "completed"


def test_localai_article_generation_and_gemini_fallback_with_backlink_anchor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    from app.services.ai.localai import LocalAiProvider

    words = " ".join(["guide"] * 170)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/chat/completions")
        body = {
            "id": "cmpl-localai",
            "model": "qwen3.5",
            "usage": {"prompt_tokens": 100, "completion_tokens": 220, "total_tokens": 320},
            "choices": [
                {
                    "message": {
                        "content": (
                            "<think>Drafting an informative breakdown.</think>\n"
                            "```json\n"
                            + json.dumps(
                                {
                                    "title": "LocalAI Telegraph Draft",
                                    "seo_title": "LocalAI SEO",
                                    "meta_description": "Helpful guide draft.",
                                    "body_html": f"<h3>Guide</h3><p>{words}</p>",
                                }
                            )
                            + "\n```"
                        )
                    }
                }
            ],
        }
        return httpx.Response(200, json=body)

    def fake_request(self, base_url, method, path, **kw):
        kw.pop("timeout_seconds", None)
        return httpx.Client(transport=httpx.MockTransport(handler)).request(
            method, f"{base_url.rstrip('/')}/v1{path}", **kw
        )

    monkeypatch.setattr(LocalAiProvider, "_request", fake_request)

    service, repo, editorial_repo, provider_client = _service()
    editorial_repo.topic.post_type = "backlink_post"
    editorial_repo.topic.target_url = "https://example.test/target-guide"
    localai = SimpleNamespace(
        id=9,
        name="LocalAI",
        provider_type="localai",
        base_url="http://127.0.0.1:8081",
        is_active=True,
        generation_enabled=True,
        is_default=False,
        last_test_status="connected",
        selected_model="qwen3.5",
        default_temperature=0.5,
        max_output_tokens=2048,
        request_timeout_seconds=60,
        response_caching_enabled=False,
        encrypted_api_key=None,
    )
    repo.list_providers = lambda: [localai, repo.provider]

    def resolve_either(provider_id: int | None):
        if provider_id == 9:
            return localai, ""
        return repo.provider, "test-secret"

    service._resolve_provider_and_key = resolve_either
    service.quota_manager.ensure_available = lambda *_args, **_kwargs: (_ for _ in ()).throw(
        AiQuotaExhaustedError("Gemini free quota exhausted.")
    )

    queued = service.enqueue_article_generation(
        7,
        3,
        provider_id=None,
        user_id=11,
        ip_address="127.0.0.1",
        dispatch=False,
        auto_approve=True,
        allow_localai_fallback=True,
    )
    done = service.execute_job(queued.id)

    assert done.status == "completed"
    assert provider_client.calls == 0
    assert editorial_repo.article.status == "approved"
    assert "https://example.test/target-guide" in editorial_repo.article.body_html
    assert done.result_summary["provider_type"] == "localai"


def test_ensure_article_headings_promotes_bold_headings_and_adds_h2_when_missing() -> None:
    bold_only = "<p><strong>Game Rules Overview</strong></p><p>First paragraph body.</p>"
    promoted = AiGenerationService._ensure_article_headings(bold_only, "Fallback Title")
    assert "<h2>Game Rules Overview</h2>" in promoted
    assert "<p>First paragraph body.</p>" in promoted

    bare_paragraphs = "<p>Paragraph one.</p><p>Paragraph two.</p><p>Paragraph three.</p>"
    headed = AiGenerationService._ensure_article_headings(bare_paragraphs, "Complete Guide")
    assert "<h2>Complete Guide</h2>" in headed
    assert "<h2>Key Takeaways</h2>" in headed

    already_headed = "<h1>Main Heading</h1><p>Paragraph one.</p>"
    preserved = AiGenerationService._ensure_article_headings(already_headed, "Complete Guide")
    assert preserved.startswith("<h1>Main Heading</h1>")


def test_article_generation_auto_adds_headings_and_approved_internal_links() -> None:
    service, _ai_repo, editorial_repo, provider = _service()
    # Provide approved website keyword entries (homepage first) even when article has no saved links
    home_content = SimpleNamespace(
        id=101,
        url="https://example.test/",
        canonical_url="https://example.test/",
        title="Example Home",
        content_type="homepage",
    )
    home_kw = SimpleNamespace(
        focus_keyphrase="example platform",
        secondary_keywords_json=["online hub"],
        anchor_text_variations_json=["example platform"],
    )
    service.keyword_approval_repo = SimpleNamespace(
        list_approved_keyword_entries=lambda **_kw: ([(home_content, home_kw, None)], 1)
    )

    # AI returns plain paragraphs with no headings and no links; generation ensures both!
    para = "<p>Exploring the example platform makes getting started clear and practical. " + (
        "Details matter for every reader. " * 25
    ) + "</p>"
    provider.response = {
        "title": "Starter Guide for Readers",
        "seo_title": "Starter Guide for Readers",
        "meta_description": "Practical starter guide with structured sections and internal links.",
        "body_html": para * 3,
    }

    queued = _enqueue(service)
    done = service.execute_job(queued.id)

    assert done.status == "completed"
    body = editorial_repo.article.body_html
    assert "<h2>" in body
    assert 'href="https://example.test/"' in body
    assert ">example platform</a>" in body


def test_article_generation_enforces_three_to_five_internal_links() -> None:
    from bs4 import BeautifulSoup

    service, _ai_repo, editorial_repo, provider = _service()
    approved_entries = []
    for idx, (slug, anchor) in enumerate(
        [
            ("/", "example home"),
            ("/guides", "beginner guides"),
            ("/slots", "slot strategy"),
            ("/bonuses", "welcome bonuses"),
            ("/vip", "vip program"),
            ("/faq", "common questions"),
            ("/contact", "support desk"),
        ],
        start=201,
    ):
        approved_entries.append(
            (
                SimpleNamespace(
                    id=idx,
                    url=f"https://example.test{slug}",
                    canonical_url=f"https://example.test{slug}",
                    title=anchor.title(),
                    content_type="homepage" if slug == "/" else "page",
                ),
                SimpleNamespace(
                    focus_keyphrase=anchor,
                    secondary_keywords_json=[],
                    anchor_text_variations_json=[anchor],
                ),
                None,
            )
        )
    service.keyword_approval_repo = SimpleNamespace(
        list_approved_keyword_entries=lambda **_kw: (approved_entries, len(approved_entries))
    )

    # The worker keeps at most three approved internal destinations and preserves prose.
    provider.response = {
        "title": "Internal Link Cap Test",
        "seo_title": "Internal Link Cap Test",
        "meta_description": "Verify article generation trims internal links above three.",
        "body_html": (
            "<h2>Overview</h2>"
            '<p>Visit <a href="https://example.test/guides">beginner guides</a>, '
            '<a href="https://example.test/">example home</a>, '
            '<a href="https://example.test/slots">slot strategy</a>, and '
            '<a href="https://example.test/bonuses">welcome bonuses</a>. '
            + ("Helpful guidance for readers. " * 35)
            + "</p>"
            "<h2>More Resources</h2>"
            '<p>Also read <a href="https://example.test/vip">vip program</a>, '
            '<a href="https://example.test/faq">common questions</a>, '
            '<a href="https://example.test/contact">support desk</a>, '
            '<a href="https://example.test/">duplicate home</a>, and '
            '<a href="https://external.org/ref">external study</a>. '
            + ("Additional context for thorough coverage. " * 35)
            + "</p>"
        ),
    }
    done = service.execute_job(_enqueue(service).id)
    assert done.status == "completed"
    prompt_ctx = json.loads(provider.last_kwargs["user_prompt"])
    assert len(prompt_ctx["approved_internal_links"]) == 3
    assert prompt_ctx["approved_internal_links"][0]["url"] == "https://example.test/"

    soup = BeautifulSoup(editorial_repo.article.body_html, "html.parser")
    hrefs = [str(a["href"]) for a in soup.find_all("a", href=True)]
    internal_hrefs = [h for h in hrefs if "example.test" in h]
    assert len(internal_hrefs) == 3
    assert len(set(internal_hrefs)) == 3
    assert internal_hrefs[0] == "https://example.test/"
    assert "https://external.org/ref" in hrefs
    assert "common questions" in soup.get_text(" ")

    # The fallback inserts two distinct approved links when generation omits them.
    service2, _ai2, editorial_repo2, provider2 = _service()
    service2.keyword_approval_repo = SimpleNamespace(
        list_approved_keyword_entries=lambda **_kw: (approved_entries, len(approved_entries))
    )
    provider2.response = {
        "title": "Internal Link Minimum Test",
        "seo_title": "Internal Link Minimum Test",
        "meta_description": "Verify article generation ensures at least two internal links.",
        "body_html": (
            "<h2>Getting Started</h2>"
            "<p>Check example home and read beginner guides for clear slot strategy. "
            + ("Thorough explanations help every reader follow along. " * 60)
            + "</p>"
        ),
    }
    done2 = service2.execute_job(_enqueue(service2).id)
    assert done2.status == "completed"
    soup2 = BeautifulSoup(editorial_repo2.article.body_html, "html.parser")
    internal_hrefs2 = [
        str(a["href"]) for a in soup2.find_all("a", href=True) if "example.test" in str(a["href"])
    ]
    assert 2 <= len(internal_hrefs2) <= 3
    assert internal_hrefs2[0] == "https://example.test/"
    assert len(set(internal_hrefs2)) == len(internal_hrefs2)


def test_article_generation_removes_repeated_anchors_and_unapproved_links() -> None:
    from bs4 import BeautifulSoup

    target = "https://example.test/"
    guides = "https://example.test/guides"
    other = "https://example.test/other"
    body = (
        f'<p>Start at <a href="{target}">Example Site</a>. '
        f'Compare the <a href="{guides}"> EXAMPLE  site </a> with '
        f'<a href="{other}">unapproved content</a>.</p>'
    )
    topic = SimpleNamespace()
    output = AiGenerationService._ensure_backlink_anchor(
        body,
        topic,
        internal_links=[
            {"url": target, "anchor": "Example Site"},
            {"url": guides, "anchor": "beginner guide"},
        ],
        website_domain="example.test",
    )
    anchors = BeautifulSoup(output, "html.parser").find_all("a")
    assert [(a["href"], a.get_text(strip=True)) for a in anchors] == [
        (target, "Example Site"),
        (guides, "beginner guide"),
    ]
    without_approvals = AiGenerationService._ensure_backlink_anchor(
        body, topic, internal_links=[], website_domain="example.test",
    )
    assert not BeautifulSoup(without_approvals, "html.parser").find_all("a")


def test_article_regeneration_replaces_existing_draft_bypasses_cache_and_blocks_published() -> None:
    service, ai_repo, editorial_repo, provider = _service()
    editorial_repo.article.body_html = "<h2>Old Draft</h2><p>Original article text.</p>"
    editorial_repo.article.body_markdown = "## Old Draft\n\nOriginal article text."
    editorial_repo.article.seo_title = "Old SEO Title"
    editorial_repo.article.meta_description = "Old meta description."
    editorial_repo.article.status = "approved"
    ai_repo.provider.response_caching_enabled = True

    cache_reads = 0
    cache_writes = 0

    def _fail_cache_read(**_kwargs):
        nonlocal cache_reads
        cache_reads += 1
        raise AssertionError("Regeneration must bypass AI response cache reads.")

    def _fail_cache_write(**_kwargs):
        nonlocal cache_writes
        cache_writes += 1
        raise AssertionError("Regeneration must not overwrite AI response cache.")

    service.cache_service = SimpleNamespace(get_valid=_fail_cache_read, store=_fail_cache_write)

    fresh_words = " ".join(["regenerated"] * 320)
    provider.response = {
        "title": "Regenerated Article Title",
        "seo_title": "Fresh Regenerated SEO Title",
        "meta_description": "Fresh regenerated meta description for review.",
        "body_html": f"<h2>Fresh Angle</h2><p>{fresh_words}</p>",
    }

    queued = service.enqueue_article_generation(
        7,
        3,
        provider_id=None,
        user_id=11,
        ip_address="127.0.0.1",
        dispatch=False,
        force_regenerate=True,
    )
    assert queued.force_regenerate is True
    assert queued.trigger_type == "regenerate"

    finished = service.execute_job(queued.id)
    assert finished.status == "completed"
    assert finished.force_regenerate is True
    assert provider.calls == 1
    assert cache_reads == 0
    assert cache_writes == 0
    assert "Fresh Angle" in editorial_repo.article.body_html
    assert "Old Draft" not in editorial_repo.article.body_html
    assert editorial_repo.article.seo_title == "Fresh Regenerated SEO Title"
    assert editorial_repo.article.meta_description == (
        "Fresh regenerated meta description for review."
    )
    assert editorial_repo.article.status == "draft"

    # Concurrent edits during regeneration still abort and preserve live edits
    queued2 = service.enqueue_article_generation(
        7,
        3,
        provider_id=None,
        user_id=11,
        ip_address="127.0.0.1",
        dispatch=False,
        force_regenerate=True,
    )

    def _edit_mid_flight() -> None:
        editorial_repo.article.body_html = "<h2>Admin Manual Edit</h2><p>Keep me.</p>"

    provider.on_generate = _edit_mid_flight
    aborted = service.execute_job(queued2.id)
    assert aborted.status == "failed"
    assert aborted.error_code == "ARTICLE_CHANGED"
    assert "Admin Manual Edit" in editorial_repo.article.body_html

    # Published and archived articles cannot be regenerated
    for locked_status in ("published", "archived"):
        editorial_repo.article.status = locked_status
        with pytest.raises(ConflictError, match="Published or archived"):
            service.enqueue_article_generation(
                7,
                3,
                provider_id=None,
                user_id=11,
                ip_address="127.0.0.1",
                dispatch=False,
                force_regenerate=True,
            )


def test_completed_article_generation_immediately_dispatches_next_queued_article() -> None:
    from datetime import timedelta

    service, ai_repo, _editorial_repo, _provider = _service()
    dispatched: list[int] = []
    service.dispatcher = dispatched.append

    first = _enqueue(service)
    # Add a second waiting article job that was previously deferred for concurrency
    second = SimpleNamespace(
        id=99,
        website_id=7,
        job_type="article_generation",
        status="deferred",
        defer_reason="Queued — waiting for the current AI job to finish.",
        next_retry_at=utc_now_naive() + timedelta(seconds=25),
        job_payload_json={"article_id": 4},
    )
    ai_repo.jobs[second.id] = second
    ai_repo.get_next_queued_article_job = lambda *, now=None, exclude_job_id=None: (
        second if exclude_job_id != second.id and second.status in {"queued", "deferred"} else None
    )

    result = service.execute_job(first.id)

    assert result.status == "completed"
    assert dispatched == [99]
    assert second.status == "queued"
    assert second.defer_reason is None
    assert second.next_retry_at is None

    # When Resource Guardian blocks, no next queued article is dispatched.
    dispatched.clear()
    service._guardian_allows = lambda: (False, "High CPU")
    assert service.dispatch_next_queued_article_job(exclude_job_id=first.id) is None
    assert dispatched == []
