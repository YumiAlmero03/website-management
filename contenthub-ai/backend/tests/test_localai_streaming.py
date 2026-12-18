import json
import time
from datetime import datetime
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.core.dependencies import get_app_settings, get_db_session
from app.models.automation import AutomationJob, AutomationRule
from app.models.blog_generation import WebsiteBlogCategory
from app.models.website import Website
from app.services.ai.exceptions import AiTransientError
from app.services.ai.localai import LocalAiProvider, _read_chat_stream
from app.services.editorial import blog_keyword_research as research

TARGET = {
    "base_url": "http://localai:8080/v1",
    "api_key": "",
    "model_name": "qwen3-4b",
    "system_instruction": "Return JSON",
    "user_prompt": "Check readiness",
    "timeout_seconds": 150,
}


def _sse(*events: dict | str) -> httpx.Response:
    return httpx.Response(
        200,
        content="".join(
            f"data: {json.dumps(item) if isinstance(item, dict) else item}\n\n" for item in events
        ),
        headers={"Content-Type": "text/event-stream; charset=utf-8"},
        request=httpx.Request("POST", TARGET["base_url"] + "/chat/completions"),
    )


def test_slow_generation_stream_preserves_usage_and_json(monkeypatch: pytest.MonkeyPatch) -> None:
    def send(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["stream"] and body["stream_options"]["include_usage"]
        assert body["chat_template_kwargs"] == {"enable_thinking": False}
        assert request.extensions["timeout"]["read"] == 150
        assert request.extensions["timeout"]["connect"] == 3
        return _sse(
            {"choices": [{"delta": {"role": "assistant"}}], "model": "qwen3-4b"},
            {"choices": [{"delta": {"content": '{"status":'}}]},
            {"choices": [{"delta": {"content": '"ok"}'}, "finish_reason": "stop"}]},
            {
                "choices": [],
                "usage": {
                    "prompt_tokens": 3000,
                    "completion_tokens": 12,
                    "total_tokens": 3012,
                },
            },
            "[DONE]",
        )

    client = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(send), **kw)
    )
    result = LocalAiProvider().evaluate_blog_context(**TARGET)
    assert json.loads(result.raw_text) == {"status": "ok"}
    assert result.total_measured_tokens == 3012


@pytest.mark.parametrize("mode", ["reject", "ignore"])
def test_stream_compatibility_with_json_only_servers(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    sent = []

    def send(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        if mode == "reject" and sent[-1].get("stream"):
            return httpx.Response(422, json={"error": "stream_options unsupported"})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok":true}'}}]})

    client = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(send), **kw)
    )
    assert LocalAiProvider().evaluate_blog_context(**TARGET).raw_text == '{"ok":true}'
    assert len(sent) == (2 if mode == "reject" else 1)
    if mode == "reject":
        assert "stream" not in sent[-1]


def test_stalled_empty_or_interrupted_stream_never_returns_partial_json() -> None:
    delta = {"choices": [{"delta": {"content": '{"a":1}'}}]}
    for response in (_sse(delta), _sse("[DONE]"), _sse({"error": "load failed"})):
        with pytest.raises(AiTransientError):
            _read_chat_stream(response, deadline=time.monotonic() + 60)
    with pytest.raises(AiTransientError) as error:
        _read_chat_stream(_sse(delta, "[DONE]"), deadline=time.monotonic() - 1)
    assert error.value.code == "LOCALAI_TIMEOUT"


def test_keyword_read_timeout_is_not_immediately_replayed(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = LocalAiProvider()
    send = Mock(side_effect=httpx.ReadTimeout("timed out"))
    monkeypatch.setattr(provider, "_request", send)
    with pytest.raises(AiTransientError) as error:
        provider.select_keywords(**TARGET, max_retries=2)
    assert error.value.code == "LOCALAI_TIMEOUT"
    send.assert_called_once()


def test_planned_batch_stops_on_first_timeout(
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = Mock()
    db.get.return_value = Website(
        id=1,
        name="Example",
        domain="example.org",
        primary_language="en",
        planned_keyword_bank=[],
        restricted_keywords=[],
    )
    service = research.BlogKeywordResearchService(db, test_settings)
    categories = [
        WebsiteBlogCategory(id=i, website_id=1, name=f"Category {i}") for i in range(1, 7)
    ]
    monkeypatch.setattr(
        research.BlogCategoryService, "list_active_approved", Mock(return_value=categories)
    )
    monkeypatch.setattr(
        research.SQLAlchemyBannedWordRepository, "list_active_phrases", Mock(return_value=[])
    )
    monkeypatch.setattr(
        research,
        "build_website_keyword_inventory",
        Mock(return_value=research.WebsiteKeywordInventory(website_id=1)),
    )
    monkeypatch.setattr(
        service, "_resolve_localai_config", lambda: ("http://localai", "", "m", 300)
    )
    monkeypatch.setattr(
        service,
        "_gather_python_context",
        Mock(
            return_value={
                "research_references": [],
                "knowledge_summary": "",
                "gsc_queries": [],
                "relevant_summaries": [],
            }
        ),
    )
    monkeypatch.setattr(research, "start_ai_prompt_log", Mock())
    send = Mock(side_effect=AiTransientError("timed out", code="LOCALAI_TIMEOUT"))
    monkeypatch.setattr(LocalAiProvider, "evaluate_blog_context", send)
    with pytest.raises(AiTransientError, match="timed out"):
        service.generate_planned_keywords(1, count=10)
    send.assert_called_once()
    assert json.loads(send.call_args.kwargs["user_prompt"])["requested_candidates"] == 4
    assert send.call_args.kwargs["timeout_seconds"] == 300
    db.commit.assert_not_called()


def test_planned_keywords_can_run_on_managed_worker(
    auth_client: tuple[TestClient, str],
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, csrf = auth_client
    overrides = client.app.dependency_overrides
    settings = test_settings.model_copy(update={"automation_managed_schedules": True})
    monkeypatch.setitem(overrides, get_app_settings, lambda: settings)
    monkeypatch.setitem(overrides, get_db_session, lambda: Mock())
    now = datetime(2026, 12, 18)
    repo = Mock()
    repo.control.return_value.paused = False
    repo.website_exists.return_value = True
    repo.rule.return_value = AutomationRule(
        id=2, kind="planned_keywords_generate", priority=4, max_attempts=3,
    )
    repo.prerequisite_jobs.return_value = []
    queued: dict[str, AutomationJob] = {}

    def add_job(job: AutomationJob) -> None:
        job.id = 17
        job.created_at = job.updated_at = now
        job.progress = job.attempt_count = 0
        assert job.active_key
        queued[job.active_key] = job

    repo.active_job.side_effect = queued.get
    repo.add_job.side_effect = add_job
    monkeypatch.setattr("app.services.automation.AutomationRepository", lambda db: repo)
    url = "/api/v1/websites/3/planned-keywords/generate?background=true"
    assert client.post(url, json={"count": 10}).status_code == 403
    response = client.post(url, json={"count": 10}, headers={"X-CSRF-Token": csrf})
    assert response.status_code == 200, response.text
    assert response.json()["id"] == 17
    assert response.json()["website_id"] == 3
    again = client.post(url, json={"count": 10}, headers={"X-CSRF-Token": csrf})
    assert again.json()["id"] == 17
    repo.add_job.assert_called_once()
    job = queued["3:live:planned_keywords_generate"]
    assert job.parameters["count"] == 10
    assert job.parameters["user_id"] > 0
