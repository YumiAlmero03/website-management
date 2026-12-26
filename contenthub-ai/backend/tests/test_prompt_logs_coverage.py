from __future__ import annotations

import io
import json
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from cryptography.fernet import Fernet
from PIL import Image

from app.config import Settings
from app.core.security import decrypt_secret, encrypt_secret
from app.services.ai.banned_word_matching import BannedWordMatcher
from app.services.ai.exceptions import AiQuotaExhaustedError, AiTransientError
from app.services.ai.localai import LocalAiProvider
from app.services.ai.prompt_log import (
    classify_ai_log_status,
    record_ai_prompt_log,
    resolve_prompt_log_source_page,
)
from app.services.ai.provider import ProviderGenerationResult
from app.services.content_source_ai import extract_with_localai
from app.services.editorial.blog_category_service import (
    BlogCategoryService,
    ExtractedCategoryCandidate,
)
from app.services.editorial.blog_keyword_research import (
    BlogKeywordResearchService,
    ExistingPageSnapshot,
    WebsiteKeywordInventory,
)
from app.services.editorial.blog_links import BlogLinkCandidate, BlogLinkService
from app.services.editorial.blog_research import BlogResearchService, _Reference
from app.services.editorial.editorial_service import EditorialService
from app.services.scanner.security import FetchedResponse
from app.services.social_image_generation_service import SocialImageGenerationService


class _MemoryAiRepo:
    def __init__(self, providers: list[Any] | None = None) -> None:
        self.providers = list(providers or [])
        self.logs: list[dict[str, Any]] = []
        self.cache_hits: list[int] = []

    def list_providers(self) -> list[Any]:
        return list(self.providers)

    def get_default_provider(self) -> Any | None:
        return self.providers[0] if self.providers else None

    def get_valid_cache_entry(self, **_kwargs: Any) -> Any | None:
        return None

    def upsert_cache_entry(self, _data: dict[str, Any]) -> Any:
        return SimpleNamespace(id=1)

    def record_cache_hit(self, cache_id: int) -> None:
        self.cache_hits.append(cache_id)

    def create_log(self, data: dict[str, Any], *, commit: bool = True) -> SimpleNamespace:
        row = {**data, "_commit": commit}
        self.logs.append(row)
        return SimpleNamespace(id=len(self.logs), **data)


def _settings(key: str) -> Settings:
    return Settings(
        app_url="http://127.0.0.1:3100",
        app_secret_key="0" * 64,
        app_encryption_key=key,
        db_password="test-password",
        localai_enabled=True,
        localai_base_url="http://127.0.0.1:8081/v1",
        localai_model="qwen2.5-3b-instruct",
        localai_api_key="local-secret-token",
    )


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color=(10, 120, 180)).save(buf, format="PNG")
    return buf.getvalue()


def test_record_ai_prompt_log_redacts_secrets_and_classifies_errors() -> None:
    key = Fernet.generate_key().decode()
    repo = _MemoryAiRepo()

    record_ai_prompt_log(
        ai_repo=repo,
        encryption_key=key,
        task_type="blog_keyword_research",
        model_name="qwen2.5-3b-instruct",
        status="succeeded",
        ai_provider_id=4,
        website_id=2,
        system_instruction="Use secret-key-12345 carefully",
        user_prompt="Prompt body",
        response_text='{"ok": true}',
        api_key="secret-key-12345",
        measured_input_tokens=110,
        measured_output_tokens=45,
        latency_ms=320,
    )
    assert len(repo.logs) == 1
    entry = repo.logs[0]
    assert entry["task_type"] == "blog_keyword_research"
    assert entry["total_measured_tokens"] == 155
    assert entry["token_usage_status"] == "measured"
    decrypted = json.loads(decrypt_secret(entry["encrypted_prompt_exchange"], key))
    assert "secret-key-12345" not in decrypted["system_instruction"]
    assert decrypted["response"] == '{"ok": true}'

    assert classify_ai_log_status(AiQuotaExhaustedError("limit")) == "quota_blocked"
    assert classify_ai_log_status(AiTransientError("LocalAI request timed out.")) == "timeout"
    assert classify_ai_log_status(ValueError("bad json")) == "invalid_response"


def test_social_image_generation_logs_success_and_error(tmp_path: Any) -> None:
    key = Fernet.generate_key().decode()
    settings = _settings(key).model_copy(update={"storage_root": str(tmp_path)})
    provider = SimpleNamespace(
        id=11,
        provider_type="gemini",
        generation_enabled=True,
        encrypted_api_key=encrypt_secret("gemini-secret-key", key),
    )
    ai_repo = _MemoryAiRepo([provider])
    media_repo = SimpleNamespace(create=lambda **kw: SimpleNamespace(id=1, **kw))
    img_bytes = _png_bytes()

    svc = SocialImageGenerationService(
        settings=settings,
        ai_repo=ai_repo,
        media_repo=media_repo,
        provider_client=SimpleNamespace(generate_image=lambda **_kw: img_bytes),
    )
    asset = svc.generate_for_website(website_id=5, prompt="Bright stadium night basketball scene")
    assert asset.file_size == len(img_bytes)
    assert len(ai_repo.logs) == 1
    assert ai_repo.logs[0]["task_type"] == "social_image_generation"
    assert ai_repo.logs[0]["status"] == "succeeded"
    assert ai_repo.logs[0]["ai_provider_id"] == 11
    assert ai_repo.logs[0]["website_id"] == 5

    failing = SocialImageGenerationService(
        settings=settings,
        ai_repo=ai_repo,
        media_repo=media_repo,
        provider_client=SimpleNamespace(
            generate_image=lambda **_kw: (_ for _ in ()).throw(AiTransientError("timed out"))
        ),
    )
    with pytest.raises(AiTransientError):
        failing.generate_for_website(website_id=5, prompt="Bright stadium night basketball scene")
    assert len(ai_repo.logs) == 2
    assert ai_repo.logs[1]["status"] == "timeout"


def test_blog_links_and_blog_research_log_to_prompt_logs() -> None:
    key = Fernet.generate_key().decode()
    settings = _settings(key)
    localai_provider = SimpleNamespace(
        id=9,
        provider_type="localai",
        is_active=True,
        is_default=True,
        generation_enabled=True,
        last_test_status="connected",
        base_url="http://127.0.0.1:8081/v1",
        selected_model="qwen2.5-3b-instruct",
        encrypted_api_key=None,
        request_timeout_seconds=30,
        response_caching_enabled=False,
    )
    ai_repo = _MemoryAiRepo([localai_provider])

    # Blog links
    links_raw = (
        '{"selections":[{"content_id":101,"anchor_text":"Live Baccarat",'
        '"placement":"body","relevance_reason":"Directly explains live baccarat rules."}]}'
    )
    fake_localai_links = SimpleNamespace(
        evaluate_blog_context=lambda **_kw: ProviderGenerationResult(
            raw_text=links_raw,
            model_name="qwen2.5-3b-instruct",
            latency_ms=120,
            measured_input_tokens=80,
            measured_output_tokens=20,
            total_measured_tokens=100,
            raw_usage_available=True,
        )
    )
    link_svc = BlogLinkService(
        db=Mock(),
        settings=settings,
        ai_repo=ai_repo,
        localai_provider=fake_localai_links,  # type: ignore[arg-type]
    )
    website = SimpleNamespace(id=3, primary_language="en")
    candidate = BlogLinkCandidate(
        content_id=101,
        url="https://example.com/live-baccarat",
        content_type="page",
        title="Live Baccarat",
        summary="Rules",
        keywords=("live baccarat",),
        approved_anchors=("Live Baccarat",),
        score=90,
    )
    approved = link_svc._evaluate(website, {"topic": "baccarat"}, [candidate])  # type: ignore[arg-type]
    assert len(approved) == 1
    assert any(
        log["task_type"] == "blog_link_relevance"
        and log["status"] == "succeeded"
        and log["website_id"] == 3
        and log["ai_provider_id"] == 9
        for log in ai_repo.logs
    )

    # Blog research
    research_svc = BlogResearchService(db=Mock(), settings=settings, ai_repo=ai_repo)
    research_svc.localai = SimpleNamespace(  # type: ignore[assignment]
        evaluate_blog_context=lambda **_kw: ProviderGenerationResult(
            raw_text='{"references":[{"id":0,"excerpt_indices":[0]}]}',
            model_name="qwen2.5-3b-instruct",
            latency_ms=145,
            measured_input_tokens=90,
            measured_output_tokens=15,
            total_measured_tokens=105,
            raw_usage_available=True,
        )
    )
    candidates = [
        _Reference(
            title="Rule Update",
            url="https://example.com/feed",
            retrieved_at=datetime(2026, 12, 16, tzinfo=UTC),
            published_at=None,
            source_kind="rss_feed",
            excerpts=("Official rule update excerpt.",),
        )
    ]
    selected = research_svc._select_evidence(
        website_id=3,
        title="Rule Guide",
        primary_keyword="rule guide",
        supporting_keywords=[],
        search_intent="informational",
        reference_date=date(2026, 12, 16),
        candidates=candidates,
        provider=localai_provider,
    )
    assert len(selected) == 1
    assert any(
        log["task_type"] == "blog_research"
        and log["status"] == "succeeded"
        and log["website_id"] == 3
        and log["ai_provider_id"] == 9
        for log in ai_repo.logs
    )


def test_content_source_blog_category_keyword_research_and_editorial_log(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = Fernet.generate_key().decode()
    settings = _settings(key)
    captured: list[dict[str, Any]] = []

    orig_record = record_ai_prompt_log

    def _capture(**kwargs: Any) -> Any:
        captured.append(kwargs)
        if kwargs.get("ai_repo") is not None:
            return orig_record(**kwargs)
        return SimpleNamespace(id=len(captured), **kwargs)

    # All services below log via start_ai_prompt_log -> record_ai_prompt_log on finish
    # when given a mocked DB or lightweight repository without update_log.
    monkeypatch.setattr("app.services.ai.prompt_log.record_ai_prompt_log", _capture)

    # 1. Content source extraction
    monkeypatch.setattr(
        "app.services.content_source_ai.SQLAlchemyAiRepository",
        lambda _db: _MemoryAiRepo(),
    )
    source_raw = '{"records":[{"title":"Game A","record_type":"game","extracted_text":"Game A"}]}'
    monkeypatch.setattr(
        LocalAiProvider,
        "_chat_json_with_result",
        lambda self, **_kw: (
            source_raw,
            ProviderGenerationResult(
                raw_text=source_raw,
                model_name="qwen2.5-3b-instruct",
                latency_ms=95,
                measured_input_tokens=60,
                measured_output_tokens=25,
                total_measured_tokens=85,
                raw_usage_available=True,
            ),
        ),
    )
    resp = FetchedResponse(
        "https://example.com/games",
        "https://example.com/games",
        200,
        {"content-type": "text/html"},
        b"<html><body><main><h2>Game A</h2><p>Game A details</p></main></body></html>",
    )
    ext = extract_with_localai(
        resp,
        source_type="website_page",
        instructions="Extract games.",
        db=Mock(),
        settings=settings,
    )
    assert ext.error is None
    assert any(
        entry["task_type"] == "content_source_extraction" and entry["status"] == "succeeded"
        for entry in captured
    )

    # 2. Blog category classification
    cat_raw = json.dumps({"categories": [{
        "name": "Slots", "description": "Slot games", "relevant": True,
        "source_candidates": [f"Slots {i}" for i in range(30)], "reason": "Core",
    }]})
    monkeypatch.setattr(
        LocalAiProvider,
        "evaluate_blog_context",
        lambda self, **_kw: ProviderGenerationResult(
            raw_text=cat_raw,
            model_name="qwen2.5-3b-instruct",
            latency_ms=110,
            measured_input_tokens=70,
            measured_output_tokens=30,
            total_measured_tokens=100,
            raw_usage_available=True,
        ),
    )
    cat_svc = BlogCategoryService(Mock(), settings)
    local_cfg = ("http://127.0.0.1:8081/v1", "", "qwen2.5-3b-instruct", 30)
    monkeypatch.setattr(cat_svc, "_resolve_localai_config", lambda: local_cfg)
    site = SimpleNamespace(
        id=8,
        name="Demo Site",
        brand_name="Demo",
        domain="demo.test",
        brand_description="Games",
        target_audience="Players",
        restricted_keywords=[],
        primary_language="en",
        target_country="PH",
    )
    cats, used = cat_svc._classify_with_localai(
        site,  # type: ignore[arg-type]
        [ExtractedCategoryCandidate(name="Slots", normalized_name="slots")],
        existing_manual=[],
    )
    assert used and len(cats) == 1
    assert any(
        entry["task_type"] == "blog_category_classification" and entry["website_id"] == 8
        for entry in captured
    )

    # 3. Blog keyword research + semantic uniqueness + planned keyword prep
    kw_svc = BlogKeywordResearchService(Mock(), settings)
    monkeypatch.setattr(kw_svc, "_resolve_localai_config", lambda: local_cfg)
    monkeypatch.setattr(
        kw_svc,
        "_gather_python_context",
        lambda *_a, **_kw: {
            "knowledge_summary": "",
            "relevant_summaries": [],
            "gsc_queries": [],
            "research_references": [],
            "authorized_urls": set(),
        },
    )
    monkeypatch.setattr(
        LocalAiProvider,
        "evaluate_blog_context",
        lambda self, **kw: ProviderGenerationResult(
            raw_text=(
                '{"is_duplicate":false,"matched_title":"","reason":"Distinct"}'
                if "is_duplicate" in kw["system_instruction"]
                else (
                    '{"candidates":[{"category_id":1,"primary_keyword":"baccarat rules",'
                    '"supporting_keywords":["banker hand"],"topic":"Baccarat Rules",'
                    '"search_intent":"informational","seo_title":"Baccarat Rules Explained",'
                    '"blog_title":"Baccarat Rules Explained for Beginners",'
                    '"relevance_reason":"Fits casino","research_required":false,'
                    '"reference_urls":[]}]}'
                )
            ),
            model_name="qwen2.5-3b-instruct",
            latency_ms=88,
            measured_input_tokens=50,
            measured_output_tokens=40,
            total_measured_tokens=90,
            raw_usage_available=True,
        ),
    )
    category = SimpleNamespace(id=1, name="Casino", description="Casino games")
    inventory = WebsiteKeywordInventory(website_id=8)
    banned = BannedWordMatcher([])

    cands, err = kw_svc.research_for_category(
        site=site,  # type: ignore[arg-type]
        category=category,  # type: ignore[arg-type]
        inventory=inventory,
        banned=banned,
        language="en",
        count=3,
    )
    assert err is None and len(cands) == 1

    sem = kw_svc.verify_semantic_uniqueness(
        candidate=cands[0],
        borderline_pages=(
            ExistingPageSnapshot(
                content_id=1,
                content_type="blog_post",
                url="https://demo.test/poker",
                slug_identity="poker",
                title="Poker Tips",
                title_identity="poker tips",
                h1_text="Poker Tips",
                h1_identity="poker tips",
                meta_description="",
                summary="",
                focus_keyphrase="poker tips",
                secondary_keywords=(),
            ),
        ),
        language="en",
        website_id=8,
    )
    assert sem.accepted is True

    prepared = kw_svc.prepare_planned_keywords(
        site=site,  # type: ignore[arg-type]
        planned_keywords=["baccarat rules"],
        categories=[category],  # type: ignore[list-item]
        inventory=inventory,
        banned=banned,
        language="en",
    )
    assert len(prepared) == 1

    logged_tasks = {entry["task_type"] for entry in captured}
    assert {
        "content_source_extraction",
        "blog_category_classification",
        "blog_keyword_research",
        "blog_topic_similarity",
        "planned_keyword_preparation",
    }.issubset(logged_tasks)
    for entry in captured:
        stages = [ev["stage"] for ev in (entry.get("events") or [])]
        assert "started" in stages and "completed" in stages

    # 4. Editorial LocalAI topics & random ideas
    ed_ai_repo = _MemoryAiRepo()
    ed_svc = EditorialService.__new__(EditorialService)
    ed_svc.settings = settings
    ed_svc.editorial_repo = SimpleNamespace(db=None)
    ed_svc._ai_repository = lambda: ed_ai_repo  # type: ignore[method-assign]
    ed_svc._localai_providers = lambda: [  # type: ignore[method-assign]
        {
            "provider_id": 12,
            "base_url": "http://127.0.0.1:8081/v1",
            "api_key": "",
            "model_name": "qwen2.5-3b-instruct",
            "timeout_seconds": 30,
            "max_output_tokens": 1500,
        }
    ]
    monkeypatch.setattr(
        "app.services.editorial.editorial_service.banned_words_for_repository",
        lambda _repo: BannedWordMatcher([]),
    )
    topics_raw = (
        '{"topics":[{"title":"Daily Pick","focus_keyphrase":"daily pick",'
        '"caption":"Watch tonight"}]}'
    )
    monkeypatch.setattr(
        LocalAiProvider,
        "_chat_json_with_result",
        lambda self, **_kw: (
            topics_raw,
            ProviderGenerationResult(
                raw_text=topics_raw,
                model_name="qwen2.5-3b-instruct",
                latency_ms=130,
                measured_input_tokens=40,
                measured_output_tokens=20,
                total_measured_tokens=60,
                raw_usage_available=True,
            ),
        ),
    )
    items, model = ed_svc._call_localai_topics(
        system_instruction="Sys",
        user_prompt="Prompt",
        website_id=8,
        task_type="editorial_topic_suggestion",
    )
    assert len(items) == 1 and model == "qwen2.5-3b-instruct"
    assert ed_ai_repo.logs[-1]["task_type"] == "editorial_topic_suggestion"
    assert ed_ai_repo.logs[-1]["website_id"] == 8
    assert ed_ai_repo.logs[-1]["ai_provider_id"] == 12


def test_resolve_prompt_log_source_page_maps_all_ai_routes() -> None:
    assert resolve_prompt_log_source_page("knowledge_analysis", website_id=4) == "/websites/4"
    assert (
        resolve_prompt_log_source_page("blog_category_classification", website_id=4)
        == "/websites/4"
    )
    assert (
        resolve_prompt_log_source_page("planned_keyword_generation", website_id=4) == "/websites/4"
    )
    assert (
        resolve_prompt_log_source_page("keyword_refinement", website_id=4, website_content_id=99)
        == "/content-library/99"
    )
    assert resolve_prompt_log_source_page("keyword_refinement", website_id=4) == "/websites/4"
    assert resolve_prompt_log_source_page("blog_image_generation") == "/website-blogs"
    assert resolve_prompt_log_source_page("planned_keyword_preparation", website_id=4) == (
        "/websites/4"
    )
    assert resolve_prompt_log_source_page("content_source_extraction") == "/content-sources"
    assert resolve_prompt_log_source_page("blog_keyword_research", website_id=4) == (
        "/blog-generation"
    )
    assert resolve_prompt_log_source_page("article_generation", website_id=4) == "/website-blogs"
    assert resolve_prompt_log_source_page("editorial_random_ideas") == "/editorial-planner"
    assert resolve_prompt_log_source_page("social_image_generation", website_id=4) == (
        "/social-media"
    )
    assert resolve_prompt_log_source_page("editorial_image_generation", website_id=4) == (
        "/medium-blogs"
    )
    assert resolve_prompt_log_source_page("connection_probe") == "/ai-management"


def test_localai_error_body_and_prompt_log_error_trace_capture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    from app.services.ai.exceptions import AiPermanentError

    req = httpx.Request("POST", "http://127.0.0.1:8081/v1/chat/completions")
    resp = httpx.Response(
        500,
        request=req,
        json={"error": {"message": "failed to load model: file not found"}},
    )
    monkeypatch.setattr(
        LocalAiProvider,
        "_request",
        lambda *_a, **_kw: (_ for _ in ()).throw(
            httpx.HTTPStatusError("Server error", request=req, response=resp)
        ),
    )

    with pytest.raises(AiPermanentError) as exc_info:
        LocalAiProvider()._chat_json_with_result(
            base_url="http://127.0.0.1:8081/v1",
            api_key="top-secret-key",
            model_name="qwen2.5-3b-instruct",
            system_instruction="sys",
            user_prompt="user",
        )
    assert "failed to load model: file not found" in exc_info.value.detail

    key = Fernet.generate_key().decode()
    repo = _MemoryAiRepo()
    record_ai_prompt_log(
        ai_repo=repo,
        encryption_key=key,
        task_type="content_source_extraction",
        model_name="qwen2.5-3b-instruct",
        status="failed",
        api_key="top-secret-key",
        exception=exc_info.value,
    )
    assert len(repo.logs) == 1
    entry = repo.logs[0]
    assert entry["error_code"] == "LOCALAI_MODEL_LOAD_FAILED"
    assert "failed to load model: file not found" in entry["error_message"]
    decrypted = json.loads(decrypt_secret(entry["encrypted_prompt_exchange"], key))
    assert "Caused by (1) [HTTPStatusError]" in decrypted["error_detail"]
    assert "failed to load model: file not found" in decrypted["error_detail"]




def test_prompt_log_session_tracks_processing_to_finish_and_redacts() -> None:
    from app.services.ai.prompt_log import start_ai_prompt_log
    from tests.ai_memory_fakes import InMemoryAiRepository

    key = Fernet.generate_key().decode()
    repo = InMemoryAiRepository()
    session = start_ai_prompt_log(
        ai_repo=repo,
        encryption_key=key,
        task_type="web_fetch_analysis",
        model_name="qwen3-4b",
        website_id=3,
        system_instruction="Return JSON.",
        user_prompt="Analyze https://example.com",
        api_key="super-secret-token-xyz",
    )
    assert session.log_id is not None
    rows, total = repo.list_logs()
    assert total == 1
    assert rows[0].status == "processing"

    session.step(
        "request_sent",
        "Sending request with Authorization: Bearer super-secret-token-xyz",
        detail="token=super-secret-token-xyz",
    )
    mid = repo.get_log_by_id(session.log_id)
    assert mid is not None and mid.status == "processing"
    mid_payload = json.loads(decrypt_secret(mid.encrypted_prompt_exchange or "", key))
    assert "super-secret-token-xyz" not in json.dumps(mid_payload)
    assert [e["stage"] for e in mid_payload["events"]] == ["started", "request_sent"]
    assert mid_payload["started_at"] is not None
    assert "finished_at" not in mid_payload

    session.finish(
        status="succeeded",
        response_text='{"ok": true}',
        latency_ms=1234,
        measured_input_tokens=40,
        measured_output_tokens=10,
    )
    rows_after, total_after = repo.list_logs()
    assert total_after == 1
    done = rows_after[0]
    assert done.status == "succeeded"
    assert done.latency_ms == 1234
    assert done.total_measured_tokens == 50
    done_payload = json.loads(decrypt_secret(done.encrypted_prompt_exchange or "", key))
    assert [e["stage"] for e in done_payload["events"]] == [
        "started",
        "request_sent",
        "completed",
    ]
    assert done_payload["finished_at"] is not None


def test_prompt_log_detail_api_returns_processing_and_fallback_events(
    auth_client: tuple[Any, str],
    memory_repos: dict[str, Any],
    test_settings: Settings,
) -> None:
    from app.services.ai.prompt_log import encrypt_prompt_exchange, start_ai_prompt_log

    client, _csrf = auth_client
    ai_repo = memory_repos["ai"]

    # 1. Live processing entry
    live = start_ai_prompt_log(
        ai_repo=ai_repo,
        encryption_key=test_settings.app_encryption_key,
        task_type="planned_keyword_generation",
        model_name="qwen3-4b",
        user_prompt="Generate keywords",
    )
    live.step("request_sent", "Waiting on LocalAI")
    res_live = client.get(f"/api/v1/ai/prompt-logs/{live.log_id}")
    assert res_live.status_code == 200
    body_live = res_live.json()
    assert body_live["status"] == "processing"
    assert body_live["is_processing"] is True
    assert body_live["started_at"] is not None
    assert body_live["finished_at"] is None
    assert body_live["elapsed_ms"] is not None
    assert [e["stage"] for e in body_live["events"]] == ["started", "request_sent"]

    # 2. Legacy single-shot entry without explicit events gets synthesized timeline
    legacy = ai_repo.create_log(
        {
            "task_type": "blog_research",
            "model_name": "qwen3-4b",
            "context_mode": "optimized",
            "cache_hit": False,
            "status": "succeeded",
            "latency_ms": 850,
            "token_usage_status": "unknown",
            "encrypted_prompt_exchange": encrypt_prompt_exchange(
                test_settings.app_encryption_key,
                user_prompt="Find sources",
                response='{"references": []}',
            ),
        }
    )
    res_legacy = client.get(f"/api/v1/ai/prompt-logs/{legacy.id}")
    assert res_legacy.status_code == 200
    body_legacy = res_legacy.json()
    assert body_legacy["status"] == "succeeded"
    assert body_legacy["is_processing"] is False
    assert body_legacy["finished_at"] is not None
    stages = [e["stage"] for e in body_legacy["events"]]
    assert stages[0] == "started" and stages[-1] == "completed"


def test_prompt_log_session_context_manager_marks_failure_on_exception() -> None:
    from app.services.ai.prompt_log import start_ai_prompt_log
    from tests.ai_memory_fakes import InMemoryAiRepository

    key = Fernet.generate_key().decode()
    repo = InMemoryAiRepository()
    with pytest.raises(AiTransientError), start_ai_prompt_log(
        ai_repo=repo,
        encryption_key=key,
        task_type="blog_keyword_research",
        model_name="qwen3-4b",
    ):
        raise AiTransientError("ReadTimeout: timed out", code="LOCALAI_TIMEOUT")

    rows, total = repo.list_logs()
    assert total == 1
    assert rows[0].status == "timeout"
    assert rows[0].error_code == "LOCALAI_TIMEOUT"
