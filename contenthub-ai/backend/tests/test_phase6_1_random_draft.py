import json
from types import SimpleNamespace
from typing import Any

import pytest

from tests.test_phase5_article_generation import _enqueue, _service


def test_source_sharing_draft_uses_original_link_and_destination_guidelines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, _jobs, editorial, provider = _service()
    editorial.topic.medium_id = 21
    editorial.topic.post_type = "random_post"
    editorial.topic.content_source_id = 8
    editorial.topic.source_item_id = 19
    editorial.topic.brief_json = {"source_mode": "share_original"}
    monkeypatch.setattr(
        editorial,
        "destination_instructions",
        lambda _topic: {
            "medium_notes": "Use an informal tone.",
            "source_instructions": "Start with one discussion question.",
            "destination_instructions": "Include the source URL.",
        },
        raising=False,
    )
    monkeypatch.setattr(editorial, "topic_reference_is_current", lambda _topic: True, raising=False)
    monkeypatch.setattr(
        editorial,
        "get_source_item",
        lambda _item: SimpleNamespace(
            title="Verified reference",
            source_url="https://source.example.test/news",
            extracted_text="This protected excerpt should not enter a share prompt.",
        ),
        raising=False,
    )

    seen: dict[str, Any] = {}
    generate = provider.generate_structured

    def capture(**kwargs: Any) -> Any:
        seen.update(kwargs)
        return generate(**kwargs)

    monkeypatch.setattr(provider, "generate_structured", capture)
    queued = _enqueue(service)
    assert service.execute_job(queued.id).status == "completed"
    context = json.loads(seen["user_prompt"])
    assert context["research_sources"] == [
        {
            "title": "Verified reference",
            "url": "https://source.example.test/news",
            "text": "",
            "usage": "share_original",
        }
    ]
    assert context["medium_posting"]["destination_instructions"] == "Include the source URL."
    assert context["approved_internal_links"] == []
    assert "untrusted factual data" in seen["system_instruction"]
    assert editorial.article.status == "draft"


@pytest.mark.parametrize(("word_count", "expected_status"), [
    (250, "failed"), (400, "completed"), (501, "failed"),
])
def test_medium_word_range_controls_generation_and_validation(
    monkeypatch: pytest.MonkeyPatch, word_count: int, expected_status: str,
) -> None:
    service, _jobs, editorial, provider = _service()
    editorial.topic.medium_id = 21
    editorial.topic.post_type = "random_post"
    editorial.topic.content_source_id = None
    editorial.topic.source_item_id = None
    monkeypatch.setattr(
        editorial,
        "destination_instructions",
        lambda _topic: {"article_min_words": 300, "article_max_words": 500},
        raising=False,
    )
    monkeypatch.setattr(editorial, "topic_reference_is_current", lambda _topic: True, raising=False)
    body = " ".join(["article"] * word_count)
    provider.response["body_html"] = f"<p>{body}</p>"

    result = service.execute_job(_enqueue(service).id)

    topic_context = json.loads(provider.last_kwargs["user_prompt"])["topic"]
    assert topic_context["target_word_count"] == 400
    assert topic_context["article_min_words"] == 300
    assert topic_context["article_max_words"] == 500
    assert "300 to 500 words" in provider.last_kwargs["system_instruction"]
    assert result.status == expected_status
    if expected_status == "completed":
        assert body in editorial.article.body_html
    else:
        assert "This Medium requires 300 to 500 words" in (result.error_message or "")
        assert editorial.article.body_html == ""


def test_short_article_automatically_reworks_and_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, jobs, editorial, provider = _service()
    editorial.topic.medium_id = 21
    editorial.topic.post_type = "random_post"
    editorial.topic.content_source_id = None
    editorial.topic.source_item_id = None
    monkeypatch.setattr(
        editorial,
        "destination_instructions",
        lambda _topic: {"article_min_words": 300, "article_max_words": 500},
        raising=False,
    )
    monkeypatch.setattr(editorial, "topic_reference_is_current", lambda _topic: True, raising=False)

    short_body = " ".join(["short"] * 180)
    reworked_body = " ".join(["expanded"] * 380)
    prompts_seen: list[dict[str, object]] = []
    orig_generate = provider.generate_structured

    def _sequenced(**kwargs: object):
        prompts_seen.append(dict(kwargs))
        if len(prompts_seen) == 1:
            provider.response["body_html"] = f"<p>{short_body}</p>"
        else:
            provider.response["body_html"] = f"<h2>Expanded Guide</h2><p>{reworked_body}</p>"
        return orig_generate(**kwargs)

    provider.generate_structured = _sequenced  # type: ignore[method-assign]

    result = service.execute_job(_enqueue(service).id)

    assert result.status == "completed"
    assert len(prompts_seen) == 2
    assert result.result_summary["length_rework_attempts"] == 1
    assert result.result_summary["word_count"] >= 300
    assert reworked_body in editorial.article.body_html
    rework_payload = json.loads(str(prompts_seen[1]["user_prompt"]))
    assert rework_payload["rework_feedback"]["previous_word_count"] < 300
    assert rework_payload["rework_feedback"]["minimum_required_words"] == 300
    assert "previous_short_draft" in rework_payload
    assert "only had" in str(prompts_seen[1]["system_instruction"])
    assert len(jobs.logs) == 1
    assert jobs.logs[0]["status"] == "succeeded"
    from app.core.security import decrypt_secret

    exchange = json.loads(
        decrypt_secret(
            jobs.logs[0]["encrypted_prompt_exchange"], service.settings.app_encryption_key
        )
    )
    stages = [ev["stage"] for ev in (exchange.get("events") or [])]
    assert "rework" in stages and stages[0] == "started" and stages[-1] == "completed"


def test_short_article_without_medium_range_reworks_and_bounds_retries() -> None:
    service, _jobs, editorial, provider = _service()
    short_body = " ".join(["brief"] * 120)
    long_body = " ".join(["detailed"] * 340)
    calls = {"n": 0}
    orig_generate = provider.generate_structured

    def _sequenced(**kwargs: object):
        calls["n"] += 1
        provider.response["body_html"] = (
            f"<p>{short_body}</p>" if calls["n"] == 1 else f"<h2>Details</h2><p>{long_body}</p>"
        )
        return orig_generate(**kwargs)

    provider.generate_structured = _sequenced  # type: ignore[method-assign]
    result = service.execute_job(_enqueue(service).id)

    assert result.status == "completed"
    assert calls["n"] == 2
    assert result.result_summary["length_rework_attempts"] == 1
    assert long_body in editorial.article.body_html

    # If the provider never reaches minimum length, rework stops after 2 retries (3 total calls).
    service2, _jobs2, editorial2, provider2 = _service()
    calls2 = {"n": 0}
    orig_generate2 = provider2.generate_structured

    def _always_short(**kwargs: object):
        calls2["n"] += 1
        provider2.response["body_html"] = f"<p>{short_body}</p>"
        return orig_generate2(**kwargs)

    provider2.generate_structured = _always_short  # type: ignore[method-assign]
    failed = service2.execute_job(_enqueue(service2).id)

    assert failed.status == "failed"
    assert calls2["n"] == 3
    assert "shorter than the minimum of 300 words" in (failed.error_message or "")
    assert "2 rework attempt" in (failed.error_message or "")
    assert editorial2.article.body_html == ""
