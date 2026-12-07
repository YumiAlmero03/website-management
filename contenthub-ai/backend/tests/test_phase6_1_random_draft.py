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
