from __future__ import annotations

import json
from typing import Any
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.services.ai.exceptions import AiProviderNotConfiguredError
from app.services.ai.function_routing import FUNCTIONS, assigned_provider
from app.services.ai.localai import LocalAiProvider
from app.services.ai.provider import ProviderGenerationResult
from app.services.automation_handlers import HandlerRegistry
from app.services.editorial.blog_category_service import BlogCategoryService
from app.services.editorial.blog_keyword_research import BlogKeywordResearchService
from app.services.editorial.blog_links import BlogLinkService
from app.services.editorial.editorial_service import EditorialService
from app.services.social_image_generation_service import SocialImageGenerationService
from app.services.web_fetch_service import resolve_localai_runtime_config
from tests.ai_memory_fakes import InMemoryAiRepository
from tests.test_phase3_ai import (
    _create_provider,
    _create_website,
    _run_job_direct,
    _seed_extracted_content,
)

PATH = "/api/v1/ai/functions"


@pytest.fixture
def configs(auth_client: tuple[TestClient, str]) -> dict[str, int]:
    client, csrf = auth_client
    ids = {"gemini": _create_provider(client, csrf)["id"]}
    for kind, model in (("openrouter", "example/chat"), ("localai", "local-test")):
        result = client.post(
            "/api/v1/ai/providers",
            headers={"X-CSRF-Token": csrf},
            json={
                "name": f"Test {kind}", "provider_type": kind, "selected_model": model,
                "api_key": f"secret-{kind}", "is_default": False,
                "base_url": f"https://{kind}.example/v1",
            },
        )
        assert result.status_code == 201
        ids[kind] = result.json()["id"]
    return ids


def test_functions_require_admin(client: TestClient) -> None:
    assert client.get(PATH).status_code == 401


def test_catalog_filters_and_only_saves_valid_changes(
    auth_client: tuple[TestClient, str], configs: dict[str, int], memory_repos: dict[str, Any]
) -> None:
    client, csrf = auth_client
    repo = memory_repos["ai"]
    headers = {"X-CSRF-Token": csrf}
    response = client.get(PATH)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert "secret-" not in response.text and "api_key" not in response.text
    rows = {row["key"]: row for row in response.json()}
    assert len(rows) == len(FUNCTIONS) == 25
    assert all(row["provider_id"] is None for row in rows.values())
    assert {item["provider_type"] for item in rows["article_generation"]["options"]} == set(configs)
    assert {item["provider_type"] for item in rows["blog_keyword_research"]["options"]} == {
        "openrouter", "localai",
    }
    images = rows["social_image_generation"]["options"]
    assert len(images) == 1 and images[0]["model"] == "imagen-4.0-generate-001"
    assert rows["blog_image_generation"]["options"] == images
    assert rows["editorial_image_generation"]["options"] == images

    one = {"social_generation": configs["openrouter"]}
    assert client.patch(PATH, json={"assignments": one}).status_code == 403
    for bad in (
        {"unknown": None}, {"web_fetch_analysis": configs["gemini"]},
        {"social_image_generation": configs["localai"]}, {"knowledge_analysis": 2000},
        {"article_generation": True},
    ):
        response = client.patch(PATH, headers=headers, json={"assignments": {**one, **bad}})
        assert response.status_code == 422
        assert repo.get_function_assignments() == {}

    both = {**one, "blog_research": configs["localai"]}
    assert client.patch(PATH, headers=headers, json={"assignments": both}).status_code == 200
    saved = {r["key"]: r["provider_id"] for r in client.get(PATH).json() if r["provider_id"]}
    assert saved == both
    assert repo.get_default_provider().id == configs["gemini"]
    endpoint = f"/api/v1/ai/providers/{configs['localai']}"
    assert client.delete(endpoint, headers=headers).status_code == 409
    client.patch(endpoint, headers=headers, json={"generation_enabled": False})
    with pytest.raises(AiProviderNotConfiguredError):
        assigned_provider(repo, "blog_research")
    blocked = client.patch(PATH, headers=headers, json={"assignments": both})
    assert blocked.status_code == 422
    reset = client.patch(PATH, headers=headers, json={"assignments": {"blog_research": None}})
    assert reset.status_code == 200
    assert repo.get_function_assignments() == one
    assert client.delete(endpoint, headers=headers).status_code == 200


def test_article_images_have_independent_choices_and_cannot_write_text(
    auth_client: tuple[TestClient, str], configs: dict[str, int],
    memory_repos: dict[str, Any], test_settings: Settings,
) -> None:
    client, csrf = auth_client
    headers = {"X-CSRF-Token": csrf}
    image = client.post("/api/v1/ai/providers", headers=headers, json={
        "name": "Illustrations", "api_key": "test-image-key", "is_default": False,
        "selected_model": "gemini-2.5-flash-image",
    }).json()
    choices = {
        "blog_image_generation": image["id"], "editorial_image_generation": configs["gemini"],
    }
    saved = client.patch(PATH, headers=headers, json={"assignments": choices})
    assert saved.status_code == 200
    article = next(row for row in saved.json() if row["key"] == "article_generation")
    assert image["id"] not in [option["provider_id"] for option in article["options"]]
    service = SocialImageGenerationService(
        settings=test_settings, ai_repo=memory_repos["ai"],
        media_repo=Mock(), provider_client=Mock(),
    )
    for task, expected in choices.items():
        assert service._provider_and_api_key(task)[0].id == expected
    assert service._provider_and_api_key("blog_image_generation")[2] == image["selected_model"]


def test_switching_service_cannot_reuse_another_providers_key(
    auth_client: tuple[TestClient, str], configs: dict[str, int], memory_repos: dict[str, Any],
) -> None:
    client, csrf = auth_client
    headers = {"X-CSRF-Token": csrf}
    url = f"/api/v1/ai/providers/{configs['openrouter']}"
    change = {"provider_type": "localai", "selected_model": "local-text"}
    assert client.patch(url, json=change, headers=headers).status_code == 422
    changed = client.patch(url, json={**change, "clear_api_key": True}, headers=headers)
    assert changed.status_code == 200
    provider = memory_repos["ai"].get_provider_by_id(configs["openrouter"])
    assert not provider.encrypted_api_key and not provider.base_url
    assert provider.last_test_status == "untested"


def test_queued_social_and_knowledge_use_selected_clients(
    app: FastAPI, auth_client: tuple[TestClient, str], configs: dict[str, int],
    test_settings: Settings, memory_repos: dict[str, Any], db_diagnostic_ok: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, csrf = auth_client
    headers = {"X-CSRF-Token": csrf}
    wid = _create_website(client, csrf)["id"]
    content = _seed_extracted_content(app, wid)
    profile = client.post(
        f"/api/v1/websites/{wid}/social-profiles", headers=headers,
        json={"platform_key": "facebook", "profile_name": "Public page"},
    ).json()
    update = client.patch(PATH, headers=headers, json={"assignments": {
        "social_generation": configs["openrouter"], "knowledge_analysis": configs["localai"],
    }})
    assert update.status_code == 200
    generate = f"/api/v1/contents/{content.id}/generate-social"
    job = client.post(generate, headers=headers, json={}).json()
    assert job["ai_provider_id"] == configs["openrouter"]
    client.patch(PATH, headers=headers, json={"assignments": {
        "social_generation": configs["localai"],
    }})
    calls = []

    def chat(_self: LocalAiProvider, **kwargs: Any) -> ProviderGenerationResult:
        calls.append((kwargs["base_url"], kwargs["api_key"], kwargs["model_name"]))
        result = (
            {"business_overview": "A verified site summary."}
            if "business_overview" in kwargs["json_schema"]["properties"]
            else {"drafts": [{
                "social_profile_id": profile["id"], "platform": "facebook",
                "caption": "See the tournament schedule for this week.",
            }]}
        )
        return ProviderGenerationResult(json.dumps(result), kwargs["model_name"], 5)

    monkeypatch.setattr(LocalAiProvider, "evaluate_blog_context", chat)
    monkeypatch.setattr("app.services.social_trends.current_trends", lambda *_args: ())
    outcome = _run_job_direct(app, test_settings, memory_repos, db_diagnostic_ok, job["id"])
    assert outcome.status == "completed", outcome.error_message
    profile_response = client.post(
        f"/api/v1/websites/{wid}/knowledge-profile/generate", headers=headers, json={},
    )
    assert profile_response.json()["business_overview"] == "A verified site summary."
    assert calls == [
        ("https://openrouter.example/v1", "secret-openrouter", "example/chat"),
        ("https://localai.example/v1", "secret-localai", "local-test"),
    ]
    assert not memory_repos["ai_client"].calls
    override = client.post(generate, headers=headers, json={"provider_id": configs["gemini"]})
    assert override.json()["ai_provider_id"] == configs["gemini"]
    assert memory_repos["ai"].get_function_assignments()["social_generation"] == configs["localai"]


def test_assigned_helpers_do_not_add_other_providers_or_environment_fallbacks(
    configs: dict[str, int], memory_repos: dict[str, Any], test_settings: Settings,
) -> None:
    repo: InMemoryAiRepository = memory_repos["ai"]
    local = configs["localai"]
    remote = configs["openrouter"]
    repo.save_function_assignments({
        "blog_link_relevance": local,
        "blog_category_classification": local,
        "blog_keyword_research": remote,
        "blog_topic_similarity": local,
        "web_fetch_analysis": local,
        "content_source_extraction": remote,
        "editorial_random_ideas": local,
        "editorial_backlink_copy": remote,
        "weekly_relevance": local,
        "social_generation": remote,
        "social_image_generation": configs["gemini"],
    }, user_id=1)
    links = BlogLinkService(Mock(), test_settings, ai_repo=repo)._configs()
    assert [link.provider_id for link in links] == [local]
    db = Mock()
    db.scalar.return_value = repo.get_function_assignments()
    db.get.side_effect = lambda _model, row_id: repo.get_provider_by_id(row_id)
    assert BlogCategoryService(db, test_settings)._resolve_localai_config()[2] == "local-test"
    research = BlogKeywordResearchService(db, test_settings)
    assert research.config_for("blog_keyword_research")[2] == "example/chat"
    assert research._last_provider_type == "openrouter"
    assert research.config_for("blog_topic_similarity")[2] == "local-test"
    assert research._last_provider_type == "localai"
    for key, expected in (("web_fetch_analysis", local), ("content_source_extraction", remote)):
        cfg = resolve_localai_runtime_config(None, test_settings, ai_repo=repo, function=key)
        assert cfg["provider_id"] == expected
    editorial = EditorialService.__new__(EditorialService)
    editorial.ai_repo = repo
    editorial.settings = test_settings
    for key, expected in (
        ("editorial_random_ideas", local), ("editorial_backlink_copy", remote),
        ("weekly_relevance", local),
    ):
        assert [cfg["provider_id"] for cfg in editorial._providers_for(key)] == [expected]
    images = SocialImageGenerationService(
        ai_repo=repo, settings=test_settings, media_repo=Mock(), provider_client=Mock()
    )
    assert images._provider_and_api_key()[0].id == configs["gemini"]
    registry = HandlerRegistry(test_settings, db)
    registry.ai_repo = repo
    assert registry._writer("social_generation") is None
    repo.update_provider(remote, {"last_test_status": "connected"})
    assert registry._writer("social_generation").id == remote
    assert assigned_provider(repo, "social_regeneration", inherit="social_generation").id == remote
