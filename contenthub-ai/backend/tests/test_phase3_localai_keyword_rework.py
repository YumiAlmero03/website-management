from app.models.website import Website
from app.models.website_content import WebsiteContent
from app.services.ai.localai import normalize_localai_base_url
from app.services.content.keyword_suggester import (
    build_synced_anchor_texts,
    suggest_keywords_for_content,
)


def test_localai_base_url_normalization():
    assert normalize_localai_base_url("") == "http://127.0.0.1:8081"
    assert normalize_localai_base_url("http://127.0.0.1:8081/v1") == "http://127.0.0.1:8081"
    assert normalize_localai_base_url("http://127.0.0.1:8081/v1/") == "http://127.0.0.1:8081"
    assert normalize_localai_base_url("http://127.0.0.1:8080/v1") == "http://127.0.0.1:8080"
    assert normalize_localai_base_url("http://127.0.0.1:8080/v1/") == "http://127.0.0.1:8080"
    assert normalize_localai_base_url("http://127.0.0.1:8080") == "http://127.0.0.1:8080"


def test_exact_game_template_and_anchor_sync():
    website = Website(
        name="Bygame",
        domain="bygame.ph",
        brand_name="Bygame",
        category_id=1,
        website_type="wordpress",
    )
    content = WebsiteContent(
        website_id=1,
        content_type="game_page",
        url="https://bygame.ph/game/gates-of-olympus",
        canonical_url="https://bygame.ph/game/gates-of-olympus",
        url_hash="game-test",
        title="Gates of Olympus",
        h1_text="Gates of Olympus",
        structured_data_json={"provider": "Pragmatic Play"},
        content_hash="game-content",
    )

    result = suggest_keywords_for_content(content=content, website=website)

    assert result.focus_keyphrase == "Gates of Olympus slots"
    assert result.secondary_keywords == [
        "Gates of Olympus Pragmatic Play slots",
        "Gates of Olympus Pragmatic Play",
        "Gates of Olympus",
        "Gates of Olympus Bygame",
        "Gates of Olympus slot game",
    ]
    assert result.anchor_text_variations == [
        "Gates of Olympus slots",
        *result.secondary_keywords,
    ]


def test_full_scan_sync_refreshes_legacy_approved_game_keywords():
    from types import SimpleNamespace
    from typing import Any

    from app.services.content_approval_service import ContentApprovalService

    website = Website(id=1, name="Bygame", brand_name="Bygame", domain="bygame.ph")
    content = WebsiteContent(
        id=42,
        website_id=1,
        content_type="game_page",
        url="https://bygame.ph/game/gates-of-olympus",
        canonical_url="https://bygame.ph/game/gates-of-olympus",
        url_hash="game-test-sync",
        title="Gates of Olympus",
        h1_text="Gates of Olympus",
        structured_data_json={"provider": "Pragmatic Play"},
        content_hash="same-hash",
        extraction_status="extracted",
    )
    existing_app = SimpleNamespace(
        id=10, status="approved", submitted_content_hash="same-hash"
    )
    existing_kw = SimpleNamespace(
        id=20,
        focus_keyphrase="Gates of Olympus slots",
        secondary_keywords_json=[
            "Gates of Olympus provider",
            "Gates of Olympus Pragmatic Play slots",
            "Pragmatic Play",
            "Gates of Olympus",
            "Gates of Olympus Bygame",
            "Gates of Olympus slot game",
        ],
        approval_status="approved",
        is_admin_locked=False,
        keyword_generation_method="template",
    )
    saved: list[dict[str, Any]] = []

    class _FakeRepo:
        def get_approval_by_content_id(self, _cid: int) -> Any:
            return existing_app

        def get_keyword_by_content_id(self, _cid: int) -> Any:
            return existing_kw

        def upsert_keyword(self, **kwargs: Any) -> Any:
            saved.append(kwargs["data"])
            return SimpleNamespace(**{**existing_kw.__dict__, **kwargs["data"]})

    svc = ContentApprovalService.__new__(ContentApprovalService)
    svc.repo = _FakeRepo()  # type: ignore[assignment]
    svc.ai_repo = None
    svc.media_repo = SimpleNamespace(get_by_id=lambda _mid: None)  # type: ignore[assignment]

    svc.sync_extracted_content(content=content, website=website, changed=False)

    assert len(saved) == 1
    assert saved[0]["secondary_keywords_json"] == [
        "Gates of Olympus Pragmatic Play slots",
        "Gates of Olympus Pragmatic Play",
        "Gates of Olympus",
        "Gates of Olympus Bygame",
        "Gates of Olympus slot game",
    ]
    assert existing_app.status == "approved"


def test_anchor_texts_are_exact_primary_plus_secondary():
    anchors = build_synced_anchor_texts(
        "Fixed Odds vs Dynamic Odds",
        ["Fixed odds", "Dynamic odds", "Fixed odds"],
    )
    assert anchors == [
        "Fixed Odds vs Dynamic Odds",
        "Fixed odds",
        "Dynamic odds",
    ]


def test_blog_focus_keyphrase_excludes_author_attribution():
    content = WebsiteContent(
        website_id=1,
        content_type="blog_post",
        url="https://bygame.ph/blog/article",
        canonical_url="https://bygame.ph/blog/article",
        url_hash="blog-author-test",
        title="Maria Santos: Fixed Odds vs Dynamic Odds",
        author="Maria Santos",
        h1_text="Maria Santos: Fixed Odds vs Dynamic Odds",
        content_hash="blog-author-content",
    )

    result = suggest_keywords_for_content(content=content)

    assert result.focus_keyphrase == "Fixed Odds vs Dynamic Odds"


def test_blog_focus_keyphrase_excludes_author_suffix():
    content = WebsiteContent(
        website_id=1,
        content_type="blog_post",
        url="https://bygame.ph/blog/article",
        canonical_url="https://bygame.ph/blog/article",
        url_hash="blog-author-suffix-test",
        title="Fixed Odds vs Dynamic Odds by Maria Santos",
        author="Maria Santos",
        h1_text="Fixed Odds vs Dynamic Odds",
        content_hash="blog-author-suffix-content",
    )

    result = suggest_keywords_for_content(content=content)

    assert result.focus_keyphrase == "Fixed Odds vs Dynamic Odds"


def test_localai_list_provider_models_refresh_uses_localai_provider(
    monkeypatch: object,
    test_settings: object,
    memory_repos: dict,
) -> None:
    from app.services.ai.localai import LocalAiProvider
    from app.services.ai.management_service import AiManagementService
    from app.services.ai.provider import ProviderModelDescriptor

    class ExplodingGeminiClient:
        def list_models(self, *, api_key: str, timeout_seconds: int = 30):
            raise AssertionError("GeminiSdkProvider/client must not be called for localai refresh")

    monkeypatch.setattr(
        LocalAiProvider,
        "list_models",
        lambda self, *, base_url, api_key=None, timeout_seconds=30: [
            ProviderModelDescriptor(
                name="qwen2.5-7b-instruct",
                display_name="Qwen 2.5 7B Instruct",
                description="LocalAI GGUF chat model",
                is_flash_recommended=False,
            )
        ],
    )

    provider = memory_repos["ai"].create_provider(
        {
            "name": "LocalAI Node",
            "provider_type": "localai",
            "base_url": "http://127.0.0.1:8080/v1",
            "encrypted_api_key": None,
            "selected_model": "qwen2.5-7b-instruct",
            "is_active": True,
            "is_default": False,
        }
    )

    svc = AiManagementService(
        settings=test_settings,
        ai_repo=memory_repos["ai"],
        website_repo=memory_repos["websites"],
        activity_repo=memory_repos["activities"],
        provider_client=ExplodingGeminiClient(),
    )
    res = svc.list_provider_models(provider.id, refresh=True)
    assert res.fetched_live is True
    assert [m.name for m in res.models] == ["qwen2.5-7b-instruct"]


def test_localai_select_keywords_supports_reasoning_and_fenced_json(monkeypatch: object) -> None:
    import httpx

    from app.services.ai.localai import LocalAiProvider

    def _fake_post(self, base_url: str, method: str, path: str, **kwargs: object) -> httpx.Response:
        assert method == "POST" and path == "/chat/completions"
        payload = {
            "model": "qwen3.8-9b-q4",
            "usage": {"prompt_tokens": 28, "completion_tokens": 18, "total_tokens": 46},
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "reasoning": (
                            '```json\n{"primary_focus_keyphrase": "Fixed Odds vs Dynamic Odds", '
                            '"secondary_keywords": ["Fixed odds explained"]}\n```'
                        ),
                    },
                }
            ]
        }
        return httpx.Response(200, json=payload)

    monkeypatch.setattr(LocalAiProvider, "_request", _fake_post)
    out, result = LocalAiProvider().select_keywords(
        base_url="http://127.0.0.1:8081/v1",
        api_key="",
        model_name="qwen3.5-4b-claude-4.6-opus-reasoning-distilled",
        system_instruction="sys",
        user_prompt="usr",
    )
    assert result.model_name == "qwen3.8-9b-q4"
    assert result.measured_input_tokens == 28
    assert result.measured_output_tokens == 18
    assert result.total_measured_tokens == 46
    assert result.raw_usage_available is True
    assert "Fixed Odds vs Dynamic Odds" in result.raw_text
    assert out.focus_keyphrase == "Fixed Odds vs Dynamic Odds"
    assert out.secondary_keywords == ["Fixed odds explained"]


def test_localai_select_keywords_json_schema_fallback_and_truncated_reasoning_log(
    monkeypatch: object,
) -> None:
    import httpx
    import pytest

    from app.services.ai.localai import LocalAiKeywordResponseError, LocalAiProvider

    sent_payloads: list[dict] = []

    def _fallback_post(
        self, base_url: str, method: str, path: str, **kwargs: object
    ) -> httpx.Response:
        body = kwargs["json"]
        assert isinstance(body, dict)
        sent_payloads.append(body)
        if len(sent_payloads) == 1:
            req = httpx.Request("POST", f"{base_url}{path}")
            resp = httpx.Response(400, json={"error": "json_schema unsupported"}, request=req)
            raise httpx.HTTPStatusError("400", request=req, response=resp)
        return httpx.Response(
            200,
            json={
                "model": "qwen2.5-7b-instruct",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": '{"secondary_keywords": ["privacy notice", "user rules"]}',
                        },
                    }
                ],
            },
        )

    monkeypatch.setattr(LocalAiProvider, "_request", _fallback_post)
    schema = {
        "type": "object",
        "properties": {"secondary_keywords": {"type": "array", "items": {"type": "string"}}},
        "required": ["secondary_keywords"],
        "additionalProperties": False,
    }
    out, _ = LocalAiProvider().select_keywords(
        base_url="http://127.0.0.1:8081/v1",
        api_key="",
        model_name="qwen2.5-7b-instruct",
        system_instruction="sys",
        user_prompt="usr",
        json_schema=schema,
    )
    assert out.secondary_keywords == ["privacy notice", "user rules"]
    assert sent_payloads[0]["response_format"]["type"] == "json_schema"
    assert sent_payloads[0]["chat_template_kwargs"] == {"enable_thinking": False}
    assert sent_payloads[1]["response_format"] == {"type": "json_object"}
    assert "chat_template_kwargs" not in sent_payloads[1]

    def _truncated_reasoning(
        self, base_url: str, method: str, path: str, **kwargs: object
    ) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "qwen3.8-9b-q4",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "length",
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "reasoning": '{"reasoning": "unfinished thoughts',
                        },
                    }
                ],
            },
        )

    monkeypatch.setattr(LocalAiProvider, "_request", _truncated_reasoning)
    with pytest.raises(LocalAiKeywordResponseError) as exc_info:
        LocalAiProvider().select_keywords(
            base_url="http://127.0.0.1:8081/v1",
            api_key="",
            model_name="qwen3.8-9b-q4",
            system_instruction="sys",
            user_prompt="usr",
            json_schema=schema,
        )
    assert "unfinished thoughts" in exc_info.value.result.raw_text


def test_full_scan_generates_localai_keywords_one_by_one_excluding_game_pages(
    auth_client: tuple[object, str],
    app: object,
    test_settings: object,
    memory_repos: dict,
    db_diagnostic_ok: object,
    monkeypatch: object,
) -> None:
    import json

    import httpx

    from app.services.ai.localai import LocalAiProvider
    from tests.test_phase3_keywords_approvals import _build_services_for_scan, _create_website

    client, csrf = auth_client
    headers = {"X-CSRF-Token": csrf}
    site = _create_website(client, csrf, name="LocalAI Scan", domain="localaiscan.ph")

    prov = client.post(
        "/api/v1/ai/providers",
        headers=headers,
        json={
            "name": "LocalAI Keyword Node",
            "provider_type": "localai",
            "base_url": "http://127.0.0.1:8081/v1",
            "selected_model": "qwen3.8-9b-q4",
            "is_active": True,
            "generation_enabled": True,
        },
    )
    assert prov.status_code == 201, prov.text

    content_repo = memory_repos["contents"]
    kw_repo = memory_repos["keyword_approvals"]

    # Seed pre-existing approved, rejected, admin-locked, unapproved game_page, and unapproved blog
    approved_post = content_repo.create(
        {
            "website_id": site["id"],
            "content_type": "blog_post",
            "classification_method": "path",
            "title": "Approved Post",
            "url": "https://localaiscan.ph/blog/approved-post",
            "canonical_url": "https://localaiscan.ph/blog/approved-post",
            "url_hash": "a" * 64,
            "markdown_content": "# Approved Post\n\nAlready approved guide.",
            "optimized_context": "Approved post text",
            "keywords": ["approved guide"],
            "discovery_sources": ["sitemap"],
            "content_hash": "hash-approved",
            "word_count": 5,
            "extraction_status": "extracted",
            "status": "extracted",
        }
    )
    kw_repo.upsert_approval(
        website_id=site["id"],
        website_content_id=approved_post.id,
        data={"status": "approved", "classified_content_type": "blog_post"},
    )
    kw_repo.upsert_keyword(
        website_id=site["id"],
        website_content_id=approved_post.id,
        data={
            "focus_keyphrase": "Approved Focus",
            "secondary_keywords_json": ["Approved Alt"],
            "anchor_text_variations_json": ["Approved Focus", "Approved Alt"],
            "approval_status": "approved",
            "suggestion_source": "manual",
            "is_admin_locked": True,
        },
    )

    locked_pending = content_repo.create(
        {
            "website_id": site["id"],
            "content_type": "page",
            "classification_method": "path",
            "title": "Admin Locked Pending",
            "url": "https://localaiscan.ph/locked-page",
            "canonical_url": "https://localaiscan.ph/locked-page",
            "url_hash": "b" * 64,
            "markdown_content": "# Admin Locked Pending",
            "optimized_context": "Locked page text",
            "keywords": ["locked page"],
            "discovery_sources": ["sitemap"],
            "content_hash": "hash-locked",
            "word_count": 4,
            "extraction_status": "extracted",
            "status": "extracted",
        }
    )
    kw_repo.upsert_approval(
        website_id=site["id"],
        website_content_id=locked_pending.id,
        data={"status": "pending_review", "classified_content_type": "page"},
    )
    kw_repo.upsert_keyword(
        website_id=site["id"],
        website_content_id=locked_pending.id,
        data={
            "focus_keyphrase": "Manual Locked Focus",
            "secondary_keywords_json": ["Manual Locked Secondary"],
            "anchor_text_variations_json": ["Manual Locked Focus", "Manual Locked Secondary"],
            "approval_status": "pending_review",
            "suggestion_source": "manual",
            "is_admin_locked": True,
        },
    )

    rejected_page = content_repo.create(
        {
            "website_id": site["id"],
            "content_type": "page",
            "classification_method": "path",
            "title": "Rejected Promo",
            "url": "https://localaiscan.ph/rejected-promo",
            "canonical_url": "https://localaiscan.ph/rejected-promo",
            "url_hash": "c" * 64,
            "markdown_content": "# Rejected Promo",
            "optimized_context": "Rejected text",
            "keywords": ["rejected promo"],
            "discovery_sources": ["sitemap"],
            "content_hash": "hash-rejected",
            "word_count": 3,
            "extraction_status": "extracted",
            "status": "extracted",
        }
    )
    kw_repo.upsert_approval(
        website_id=site["id"],
        website_content_id=rejected_page.id,
        data={"status": "rejected", "classified_content_type": "page"},
    )

    game_page = content_repo.create(
        {
            "website_id": site["id"],
            "content_type": "game_page",
            "classification_method": "path",
            "title": "Gates of Olympus",
            "url": "https://localaiscan.ph/game/gates-of-olympus",
            "canonical_url": "https://localaiscan.ph/game/gates-of-olympus",
            "url_hash": "d" * 64,
            "h1_text": "Gates of Olympus",
            "structured_data_json": {"provider": "Pragmatic Play"},
            "markdown_content": "# Gates of Olympus",
            "optimized_context": "Game page overview",
            "keywords": ["gates of olympus"],
            "discovery_sources": ["sitemap"],
            "content_hash": "hash-game",
            "word_count": 4,
            "extraction_status": "extracted",
            "status": "extracted",
        }
    )
    kw_repo.upsert_approval(
        website_id=site["id"],
        website_content_id=game_page.id,
        data={"status": "pending_review", "classified_content_type": "game_page"},
    )
    kw_repo.upsert_keyword(
        website_id=site["id"],
        website_content_id=game_page.id,
        data={
            "focus_keyphrase": "Gates of Olympus slots",
            "secondary_keywords_json": ["Gates of Olympus provider"],
            "anchor_text_variations_json": [
                "Gates of Olympus slots",
                "Gates of Olympus provider",
            ],
            "approval_status": "pending_review",
            "suggestion_source": "template_generated",
            "keyword_generation_method": "template",
            "is_admin_locked": False,
        },
    )

    home_page = content_repo.create(
        {
            "website_id": site["id"],
            "content_type": "homepage",
            "classification_method": "path",
            "title": "LocalAI Scan Hub",
            "url": "https://localaiscan.ph/",
            "canonical_url": "https://localaiscan.ph/",
            "url_hash": "e" * 64,
            "h1_text": "Trusted Sports & Odds Portal",
            "meta_description": "Live odds analysis and beginner sports betting guides.",
            "markdown_content": "# Trusted Sports & Odds Portal\n\nMarket analysis.",
            "optimized_context": "Homepage market analysis and guides.",
            "keywords": ["sports portal"],
            "discovery_sources": ["sitemap"],
            "content_hash": "hash-home",
            "word_count": 8,
            "extraction_status": "extracted",
            "status": "extracted",
        }
    )
    broken_page = content_repo.create(
        {
            "website_id": site["id"],
            "content_type": "page",
            "classification_method": "path",
            "title": "Payment FAQ Guide",
            "url": "https://localaiscan.ph/payment-faq",
            "canonical_url": "https://localaiscan.ph/payment-faq",
            "url_hash": "f" * 64,
            "h1_text": "Payment FAQ Guide",
            "markdown_content": "# Payment FAQ Guide\n\nFast deposit methods.",
            "optimized_context": "Deposit and withdrawal FAQ.",
            "keywords": ["payment faq"],
            "discovery_sources": ["sitemap"],
            "content_hash": "hash-faq",
            "word_count": 6,
            "extraction_status": "extracted",
            "status": "extracted",
        }
    )
    blog_page = content_repo.create(
        {
            "website_id": site["id"],
            "content_type": "blog_post",
            "classification_method": "path",
            "title": "Bankroll Management Essentials",
            "url": "https://localaiscan.ph/blog/bankroll-management",
            "canonical_url": "https://localaiscan.ph/blog/bankroll-management",
            "url_hash": "1" * 64,
            "h1_text": "Bankroll Management Essentials",
            "markdown_content": "# Bankroll Management\n\nUnit sizing and stake control.",
            "optimized_context": "Unit sizing and stake discipline.",
            "keywords": ["bankroll management"],
            "discovery_sources": ["sitemap"],
            "content_hash": "hash-blog",
            "word_count": 7,
            "extraction_status": "extracted",
            "status": "extracted",
        }
    )

    prompts_seen: list[str] = []

    def _fake_localai_post(
        _self: object, base_url: str, method: str, path: str, **kwargs: object
    ) -> httpx.Response:
        assert method == "POST" and path == "/chat/completions"
        messages = kwargs["json"]["messages"]  # type: ignore[index]
        user_msg = messages[1]["content"]
        prompts_seen.append(user_msg)
        if "https://localaiscan.ph/payment-faq" in user_msg:
            return httpx.Response(
                200,
                json={
                    "model": "qwen3.8-9b-q4",
                    "choices": [{"message": {"content": "NOT JSON"}}],
                    "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15},
                },
            )
        if "https://localaiscan.ph/blog/bankroll-management" in user_msg:
            body = json.dumps({
                "focus_keyphrase": "Sports Betting Bankroll Strategy",
                "secondary_keywords": [
                    "Unit sizing guide",
                    "Bankroll management tips",
                ],
            })
        else:
            body = json.dumps({
                "focus_keyphrase": "LocalAI Scan Sports Odds Hub",
                "secondary_keywords": [
                    "Live odds analysis",
                    "Beginner sports betting guides",
                ],
            })
        return httpx.Response(
            200,
            json={
                "model": "qwen3.8-9b-q4",
                "choices": [{"message": {"content": body}}],
                "usage": {"prompt_tokens": 30, "completion_tokens": 20, "total_tokens": 50},
            },
        )

    monkeypatch.setattr(LocalAiProvider, "_request", _fake_localai_post)

    executor, _ = _build_services_for_scan(
        app, test_settings, memory_repos, db_diagnostic_ok, routes={}
    )
    monkeypatch.setattr(executor, "_extract_pending_in_batches", lambda *_a, **_kw: False)

    # Incremental scan must NOT trigger bulk LocalAI unapproved-keyword generation.
    inc_scan = executor.enqueue_scan(
        site["id"], scan_mode="incremental", trigger_type="manual", dispatch=False
    )
    executor._finalize_scan_log(
        scan_id=inc_scan.id,
        site=memory_repos["websites"].get_by_id(site["id"]),
        scan_mode="incremental",
        started_monotonic=0.0,
        discovery_output=None,
        paused_mid_run=False,
    )
    assert prompts_seen == []

    # Full scan processes ONLY unapproved non-game pages sequentially one by one.
    full_scan = executor.enqueue_scan(
        site["id"], scan_mode="full", trigger_type="manual", dispatch=False
    )
    executor._finalize_scan_log(
        scan_id=full_scan.id,
        site=memory_repos["websites"].get_by_id(site["id"]),
        scan_mode="full",
        started_monotonic=0.0,
        discovery_output=None,
        paused_mid_run=False,
    )

    assert len(prompts_seen) == 3
    joined_prompts = "\n---\n".join(prompts_seen)
    assert "gates-of-olympus" not in joined_prompts
    assert "approved-post" not in joined_prompts
    assert "locked-page" not in joined_prompts
    assert "rejected-promo" not in joined_prompts
    # Each prompt must contain only its single page URL (one by one).
    assert "https://localaiscan.ph/\n" in prompts_seen[0]
    assert "bankroll-management" not in prompts_seen[0]
    assert "payment-faq" in prompts_seen[1]
    assert "bankroll-management" in prompts_seen[2]

    home_kw = kw_repo.get_keyword_by_content_id(home_page.id)
    assert home_kw is not None
    assert home_kw.focus_keyphrase == "LocalAI Scan Sports Odds Hub"
    assert home_kw.secondary_keywords_json == [
        "Live odds analysis",
        "Beginner sports betting guides",
    ]
    assert home_kw.suggestion_source == "localai_assisted"
    assert home_kw.keyword_generation_method == "localai"
    assert home_kw.is_admin_locked is False

    blog_kw = kw_repo.get_keyword_by_content_id(blog_page.id)
    assert blog_kw is not None
    assert blog_kw.focus_keyphrase == "Sports Betting Bankroll Strategy"
    assert blog_kw.secondary_keywords_json == [
        "Unit sizing guide",
        "Bankroll management tips",
    ]
    assert blog_kw.suggestion_source == "localai_assisted"
    assert blog_kw.keyword_generation_method == "localai"

    # Failed page falls back safely without halting subsequent pages.
    broken_kw = kw_repo.get_keyword_by_content_id(broken_page.id)
    assert broken_kw is not None
    assert broken_kw.suggestion_source == "python_auto"

    # Game page, approved, and admin-locked remain untouched.
    game_kw = kw_repo.get_keyword_by_content_id(game_page.id)
    assert game_kw is not None and game_kw.suggestion_source == "template_generated"
    app_kw = kw_repo.get_keyword_by_content_id(approved_post.id)
    assert app_kw is not None and app_kw.focus_keyphrase == "Approved Focus"
    lock_kw = kw_repo.get_keyword_by_content_id(locked_pending.id)
    assert lock_kw is not None and lock_kw.focus_keyphrase == "Manual Locked Focus"
