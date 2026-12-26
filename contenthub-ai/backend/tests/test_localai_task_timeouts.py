from datetime import date
from unittest.mock import Mock

import pytest

from app.config import Settings
from app.models.ai_provider import AiProvider
from app.services.ai.localai import LocalAiProvider
from app.services.ai.provider import ProviderGenerationResult
from app.services.editorial.blog_category_service import BlogCategoryService
from app.services.editorial.blog_keyword_research import (
    BlogKeywordResearchService,
    ExistingPageSnapshot,
    LocalAiKeywordCandidate,
)
from app.services.editorial.blog_links import BlogLinkService
from app.services.editorial.blog_research import BlogResearchService
from app.services.editorial.editorial_service import EditorialService
from app.services.web_fetch_service import (
    get_effective_web_fetch_config,
    resolve_localai_runtime_config,
)


@pytest.fixture
def local_settings(test_settings: Settings) -> Settings:
    return test_settings.model_copy(
        update={
            "openrouter_enabled": False,
            "localai_enabled": True,
            "localai_base_url": "http://localai:8080/v1",
            "localai_model": "local-model",
            "localai_api_key": "",
            "localai_timeout_seconds": 240,
            "web_fetch_timeout": 15,
        }
    )


def _provider(provider_id: int, timeout: int, model: str = "local-model") -> AiProvider:
    return AiProvider(
        id=provider_id,
        provider_type="localai",
        is_active=True,
        generation_enabled=True,
        is_default=False,
        last_test_status="connected",
        selected_model=model,
        base_url="http://localai:8080",
        request_timeout_seconds=timeout,
        response_caching_enabled=False,
        max_output_tokens=1500,
    )


def _editorial(settings: Settings, repo: Mock) -> EditorialService:
    return EditorialService(
        settings=settings,
        ai_repo=repo,
        website_repo=Mock(),
        content_repo=Mock(),
        keyword_repo=Mock(),
        editorial_repo=Mock(),
        fetcher=Mock(),
    )


@pytest.mark.parametrize("saved_timeout", [None, 5, 150, 300])
def test_generation_uses_saved_timeout_or_environment_without_task_caps(
    local_settings: Settings,
    saved_timeout: int | None,
) -> None:
    db, repo = Mock(), Mock()
    provider = _provider(4, saved_timeout) if saved_timeout is not None else None
    repo.list_providers.return_value = [provider] if provider else []
    db.scalar.return_value = provider
    expected = saved_timeout if saved_timeout is not None else 240

    config = resolve_localai_runtime_config(None, local_settings, ai_repo=repo)
    assert config["timeout_seconds"] == expected
    assert get_effective_web_fetch_config(None, local_settings).timeout_seconds == 15
    assert BlogCategoryService(db, local_settings)._resolve_localai_config()[-1] == expected
    assert BlogKeywordResearchService(db, local_settings)._resolve_localai_config()[-1] == expected
    [link] = BlogLinkService(db, local_settings, ai_repo=repo)._configs()
    assert link.timeout_seconds == expected
    [topic] = _editorial(local_settings, repo)._localai_providers()
    assert topic["timeout_seconds"] == expected


def test_duplicate_urls_prefer_the_default_provider_and_allow_distinct_models(
    local_settings: Settings,
) -> None:
    repo = Mock()
    preferred = _provider(5, 240)
    preferred.is_default = True
    preferred.base_url = "http://localai:8080/v1/"
    repo.list_providers.return_value = [_provider(4, 45), preferred, _provider(6, 180, "other")]

    editorial = _editorial(local_settings, repo)._localai_providers()
    assert [(c["provider_id"], c["timeout_seconds"]) for c in editorial] == [(5, 240), (6, 180)]
    links = BlogLinkService(Mock(), local_settings, ai_repo=repo)._configs()
    assert [(c.provider_id, c.timeout_seconds) for c in links] == [(5, 240), (6, 180)]


def test_similarity_and_evidence_checks_pass_the_configured_timeout_to_localai(
    local_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = Mock()
    provider = _provider(4, 240)
    db.scalar.return_value = provider
    evaluate = Mock(
        side_effect=[
            ProviderGenerationResult('{"is_duplicate":false}', "local-model", 10),
            ProviderGenerationResult('{"references":[]}', "local-model", 12),
        ]
    )
    monkeypatch.setattr(LocalAiProvider, "evaluate_blog_context", evaluate)
    for module in ("blog_keyword_research", "blog_research"):
        monkeypatch.setattr(f"app.services.editorial.{module}.start_ai_prompt_log", Mock())

    decision = BlogKeywordResearchService(db, local_settings).verify_semantic_uniqueness(
        candidate=LocalAiKeywordCandidate(
            category_id=1,
            primary_keyword="rain forecast",
            blog_title="Rain forecast",
            topic="Rain forecast",
            seo_title="Rain forecast",
        ),
        borderline_pages=(
            ExistingPageSnapshot(
                content_id=1,
                content_type="page",
                url="https://example.org/weather",
                slug_identity="weather",
                title="Weather",
                title_identity="weather",
                h1_text="",
                h1_identity="",
                meta_description="",
                summary="",
                focus_keyphrase="weather",
                secondary_keywords=(),
            ),
        ),
        language="en",
        website_id=1,
    )
    assert decision.accepted
    BlogResearchService(db, local_settings, Mock())._select_evidence(
        1, "Rain", "rain forecast", [], "informational", date(2026, 12, 18), [], provider
    )
    assert [call.kwargs["timeout_seconds"] for call in evaluate.call_args_list] == [240, 240]
