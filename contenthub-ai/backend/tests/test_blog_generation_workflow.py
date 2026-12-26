import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core.exceptions import ConflictError, ValidationAppError
from app.services.ai.banned_word_matching import BannedWordMatcher
from app.services.ai.exceptions import AiProviderNotConfiguredError
from app.services.ai.generation_service import AiGenerationService
from app.services.ai.localai import LocalAiProvider
from app.services.ai.provider import ProviderGenerationResult
from app.services.editorial import blog_generation
from app.services.editorial.blog_article import render_blog_markdown
from app.services.editorial.blog_generation import BlogGenerationWorkflow
from app.services.editorial.blog_links import BlogLink, BlogLinkReviewError
from app.services.editorial.blog_research import BlogResearchResult
from tests.test_phase5_article_generation import _enqueue, _service

LINKS = [
    BlogLink(None, "https://example.test/", "homepage", "Site homepage", "site handbook",
             "Introduction", "Introduces the site."),
    BlogLink(1, "https://example.test/practice", "page", "Practice guide", "practice guide",
             "Starting point", "Guides initial practice."),
    BlogLink(2, "https://example.test/games/scenarios", "game_page", "Scenario catalog",
             "scenario catalog", "Starting point", "Offers practice scenarios."),
    BlogLink(3, "https://example.test/blog/example", "blog_post", "Worked example",
             "worked example", "Related example", "Shows how to practice."),
    BlogLink(4, "https://example.test/blog/notes", "blog_post", "Planning notes",
             "planning notes", "Related example", "Explains how to plan further practice."),
]
GENERATION_LINKS = [LINKS[0], LINKS[1], LINKS[4]]

MARKDOWN = """A test topic grows clearer with the [site handbook](https://example.test/).
Start with one idea you can explain to someone who has never tried the exercise.
Use an example that takes only a few minutes to complete.
The short session lets you check your understanding before you add another concept.

## Choose a starting point

Compare the [practice guide](https://example.test/practice) and
scenario catalog before choosing an exercise.
Look at the materials and choose an activity you can finish with the tools you already have.
Write the goal in one line and keep that line beside your notes.
A clear goal gives you a useful way to judge the result afterward.

Plan a quiet moment so you can work through the instructions without a break.
Keep the first problem familiar so new instructions do not hide the skill you want to practice.
Remove extra steps that do not help you answer your question.
A small task still teaches you something if you can describe what worked.

### Read a related example

A test keyword appears in the worked example.
Read the [planning notes](https://example.test/blog/notes) for further exercises.
Follow the order shown in the first example and mark any step that needs a second look.
When you read the second example, watch for the detail that changes the answer.
Keep notes about why it matters to the outcome.

Explain the exercise aloud after you finish each attempt.
Begin with the goal, name the action you took, and describe the result.
Check whether another reader can follow those steps without opening the original materials.
Add one concrete detail if your explanation skips a decision.

## Conclusion

Pick one exercise and record what you learn from completing it.
Take a short break, then try the same exercise with a small change in the starting condition.
The change will reveal whether the first outcome depended on something you overlooked.

Compare both attempts and pick one adjustment to carry into your next session.
Save the notes where you can find them before you start again.
Over several sessions, that record helps you choose examples that build on the skills you practice.
"""


@pytest.fixture
def strict_blog(monkeypatch: pytest.MonkeyPatch):
    service, ai_repo, repo, provider = _service()
    repo.article.title = "Test topic"
    repo.topic.content_source_id = None
    select_links = Mock(return_value=GENERATION_LINKS)
    prepare_research = Mock(return_value=BlogResearchResult(required=False, sports=False))
    link_service = SimpleNamespace(
        select=select_links, homepage=lambda _site: LINKS[0],
        candidates=lambda _site, **_kwargs: LINKS[1:],
    )
    monkeypatch.setattr(
        blog_generation, "BlogLinkService", lambda *_args, **_kw: link_service,
    )
    monkeypatch.setattr(
        blog_generation, "BlogResearchService",
        lambda *_args, **_kw: SimpleNamespace(prepare=prepare_research),
    )
    monkeypatch.setattr(provider, "generate_structured", Mock(wraps=provider.generate_structured))
    provider.response = {
        "seo_title": "Test topic",
        "blog_title": "Test topic",
        "meta_description": "A practical walk-through with related resources.",
        "suggested_slug": "test-topic",
        "body_markdown": MARKDOWN,
        "references_used": [],
    }
    return service, ai_repo, repo, provider, select_links, prepare_research


def _enqueue_fix(service: AiGenerationService):
    return service.enqueue_article_generation(
        7, 3, provider_id=None, user_id=11, ip_address="127.0.0.1",
        dispatch=False, fix_with_ai=True,
    )


def test_missing_match_waits_without_gemini_and_allows_explicit_retry(strict_blog) -> None:
    service, _, repo, provider, _, research = strict_blog
    repo.topic.target_publish_at = datetime(2026, 12, 18, 1)
    research.return_value = BlogResearchResult(
        required=True, sports=True, issues=["Refresh schedule."], awaiting_source_update=True,
    )
    first = service.execute_job(_enqueue(service).id)
    assert research.call_args.kwargs["publication_at"] == repo.topic.target_publish_at
    assert repo.article.status == repo.topic.status == "awaiting_source_update"
    assert first.result_summary["stage"] == "awaiting_source_update"
    assert first.result_summary["gemini_requests"] == provider.calls == 0
    with pytest.raises(ConflictError):
        service.enqueue_article_generation(
            7, 3, provider_id=None, user_id=None, ip_address=None, dispatch=False,
            trigger_type="automation",
        )
    research.return_value = BlogResearchResult(required=False, sports=False)
    retry = _enqueue(service)
    assert retry.id != first.id
    assert service.execute_job(retry.id).status == "completed"
    assert provider.calls == 1
    assert repo.article.status == "draft"
    assert repo.topic.status == "approved"


def test_blog_generation_uses_one_complete_request_and_reuses_draft(strict_blog) -> None:
    service, ai_repo, repo, provider, select_links, prepare_research = strict_blog

    def assert_preflight_complete() -> None:
        select_links.assert_called_once()
        prepare_research.assert_called_once()

    provider.on_generate = assert_preflight_complete
    queued = _enqueue(service)
    assert _enqueue(service).id == queued.id

    finished = service.execute_job(queued.id)

    assert finished.status == "completed", finished.error_message
    assert finished.result_summary["gemini_requests"] == 1
    assert finished.result_summary["total_measured_tokens"] == 600
    assert repo.article.status == "draft"
    assert repo.article.body_markdown == MARKDOWN.strip()
    assert repo.article.body_html.count("<a href=") == len(GENERATION_LINKS)
    assert _enqueue(service).id == queued.id
    assert provider.calls == 1
    assert len(ai_repo.logs) == 1
    provider_arguments = provider.generate_structured.call_args.kwargs
    assert provider_arguments["allow_retries"] is False
    prompt = json.loads(provider_arguments["user_prompt"])
    assert prompt["blog_title"] == "Test topic"
    assert prompt["primary_keyword"] == "test topic"
    assert prompt["selected_ending"] == "Conclusion"
    assert [link["url"] for link in prompt["approved_internal_links"]] == [
        link.url for link in GENERATION_LINKS
    ]


def test_assigned_website_writer_uses_chat_model_after_preflight(
    strict_blog, monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, repo, _, gemini, links, research = strict_blog
    writer = SimpleNamespace(
        id=77, provider_type="openrouter", is_active=True, generation_enabled=True,
        allow_paid_fallback=False, selected_model="example/author",
        base_url="https://openrouter.ai/api/v1", default_temperature=0.3,
        request_timeout_seconds=47,
    )
    repo.get_function_assignments = lambda: {"website_blog_generation": writer.id}
    repo.get_provider_by_id = lambda pk: writer if pk == writer.id else repo.provider
    service._resolve_provider_and_key = lambda pk: (repo.get_provider_by_id(pk), "fixture-key")
    generate = Mock(return_value=ProviderGenerationResult(
        raw_text=json.dumps(gemini.response), model_name=writer.selected_model, latency_ms=5,
    ))
    monkeypatch.setattr(LocalAiProvider, "evaluate_blog_context", generate)
    job = _enqueue(service)
    assert job.ai_provider_id == writer.id
    finished = service.execute_job(job.id)
    assert finished.status == "completed", finished.error_message
    assert finished.result_summary["generation_requests"] == 1
    assert finished.result_summary["gemini_requests"] == 0
    links.assert_called_once()
    research.assert_called_once()
    generate.assert_called_once()
    assert generate.call_args.kwargs["model_name"] == writer.selected_model
    assert generate.call_args.kwargs["base_url"] == writer.base_url
    assert generate.call_args.kwargs["timeout_seconds"] == 47
    gemini.generate_structured.assert_not_called()


def test_blog_generation_inserts_two_generated_inline_images(strict_blog) -> None:
    service, _ai_repo, repo, _provider, *_ = strict_blog
    image_service = Mock()
    image_service.generate_for_website.side_effect = [
        SimpleNamespace(id=101),
        SimpleNamespace(id=102),
    ]
    service.image_generation_service = image_service

    finished = service.execute_job(_enqueue(service).id)

    assert finished.status == "completed"
    assert finished.result_summary["image_requests"] == 2
    assert repo.article.body_markdown.count("![Illustration for Choose a starting point](") == 2
    assert repo.article.body_html.count("<figure><img") == 2
    assert image_service.generate_for_website.call_count == 2
    assert all(
        call.kwargs["task_type"] == "blog_image_generation"
        for call in image_service.generate_for_website.call_args_list
    )


def test_blog_generation_keeps_copy_for_review_when_image_generation_fails(strict_blog) -> None:
    service, _ai_repo, repo, _provider, *_ = strict_blog
    image_service = Mock()
    image_service.generate_for_website.side_effect = AiProviderNotConfiguredError(
        "Image provider is unavailable."
    )
    service.image_generation_service = image_service

    finished = service.execute_job(_enqueue(service).id)

    assert finished.status == "failed"
    assert finished.error_code == "BLOG_NEEDS_REVIEW"
    assert repo.article.status == "needs_review"
    assert repo.article.body_markdown.strip() == MARKDOWN.strip()
    assert "Article image generation needs review" in repo.article.blog_generation_json["issues"][0]


def test_blog_markdown_renders_safe_inline_images_only() -> None:
    rendered = render_blog_markdown(
        "## Section\n\n![A useful illustration](/api/v1/media/public/5/abc123)"
        "\n\n![Unsafe](javascript:alert(1))"
    )

    assert '<img src="/api/v1/media/public/5/abc123" alt="A useful illustration">' in rendered
    assert "javascript:" not in rendered


def test_invalid_blog_draft_is_saved_without_automatic_repair(strict_blog) -> None:
    service, ai_repo, repo, provider, *_ = strict_blog
    provider.response["body_markdown"] = MARKDOWN.replace(
        "[planning notes](https://example.test/blog/notes)", "planning notes",
    )
    queued = _enqueue(service)
    finished = service.execute_job(queued.id)

    assert finished.status == "failed"
    assert finished.result_summary["gemini_requests"] == 1
    assert repo.article.status == "needs_review"
    assert repo.article.body_markdown == provider.response["body_markdown"].strip()
    issues = repo.article.blog_generation_json["issues"]
    assert "Include all 3 selected approved internal links once each (missing 1)." in issues
    assert finished.result_summary["validation_issues"] == issues
    with pytest.raises(ConflictError, match="Fix with AI"):
        service.retry_job(queued.id, user_id=11, ip_address="127.0.0.1", dispatch=False)
    assert provider.calls == 1
    assert len(ai_repo.logs) == 1

    provider.response["body_markdown"] = MARKDOWN
    corrected = service.execute_job(_enqueue_fix(service).id)

    assert corrected.status == "completed"
    assert corrected.result_summary["gemini_requests"] == 1
    assert repo.article.status == "draft"
    assert repo.article.blog_generation_json["issues"] == []
    assert provider.calls == 2
    correction_prompt = json.loads(provider.generate_structured.call_args.kwargs["user_prompt"])
    assert correction_prompt["validation_issues"] == issues
    assert "[planning notes]" not in correction_prompt["draft_to_correct"]


@pytest.mark.parametrize("blocked_step", ["title", "links", "research"])
def test_blog_preflight_blocks_gemini_and_marks_topic_for_review(
    strict_blog, blocked_step: str,
) -> None:
    service, ai_repo, repo, provider, select_links, prepare_research = strict_blog
    if blocked_step == "title":
        repo.article.title = "Unrelated title"
        issue = "Blog title must contain the complete primary keyword."
    elif blocked_step == "links":
        issue = "Select two relevant blog links."
        select_links.side_effect = BlogLinkReviewError(issue)
    else:
        issue = "Verify the schedule before generating this match preview."
        prepare_research.return_value = BlogResearchResult(
            required=True, sports=True, issues=[issue],
        )

    finished = service.execute_job(_enqueue(service).id)

    assert finished.result_summary["stage"] == "needs_review"
    assert finished.result_summary["gemini_requests"] == 0
    assert repo.article.status == repo.topic.status == "needs_review"
    assert repo.article.blog_generation_json["issues"] == [issue]
    assert repo.topic.brief_json["blog_generation_issues"] == [issue]
    assert provider.calls == 0
    assert ai_repo.logs == []
    if blocked_step != "research":
        prepare_research.assert_not_called()
    if blocked_step == "title":
        select_links.assert_not_called()


def test_manual_link_selection_unblocks_generation_after_authorized_fix(strict_blog) -> None:
    service, _ai_repo, repo, provider, select_links, _prepare_research = strict_blog
    select_links.side_effect = BlogLinkReviewError("Select two relevant blog links.")
    service.execute_job(_enqueue(service).id)
    workflow = BlogGenerationWorkflow(service)

    with pytest.raises(ValidationAppError):
        workflow.link_selection(7, 3, selection=([1, 3], [2, 4]), user_id=11)
    selected = workflow.link_selection(7, 3, selection=([1], [4]), user_id=11)

    assert selected["page_ids"] == [1]
    assert selected["blog_ids"] == [4]
    assert selected["homepage_url"] == LINKS[0].url
    assert provider.calls == 0
    assert repo.topic.status == "needs_review"

    select_links.side_effect = None
    fixed = service.execute_job(_enqueue_fix(service).id)

    assert select_links.call_args.kwargs["manual_content_ids"] == [1, 4]
    assert fixed.status == "completed"
    assert repo.topic.status == "approved"
    assert "blog_generation_issues" not in repo.topic.brief_json
    assert provider.calls == 1


def test_incomplete_response_enters_review_even_with_parseable_markdown(strict_blog) -> None:
    service, ai_repo, repo, provider, *_ = strict_blog
    provider.generate_structured.return_value = ProviderGenerationResult(
        raw_text=json.dumps(provider.response), model_name="gemini-test", latency_ms=20,
        completion_status="incomplete",
    )

    finished = service.execute_job(_enqueue(service).id)

    provider.generate_structured.assert_called_once()
    assert finished.result_summary["gemini_requests"] == 1
    assert finished.result_summary["total_measured_tokens"] is None
    assert repo.article.status == "needs_review"
    assert repo.article.blog_generation_json["issues"] == [
        "Gemini returned an incomplete article (incomplete).",
    ]
    assert ai_repo.logs[0]["token_usage_status"] == "unknown"


def test_recovered_blog_job_does_not_repeat_a_started_gemini_request(strict_blog) -> None:
    service, ai_repo, repo, provider, *_ = strict_blog
    queued = _enqueue(service)
    ai_repo.update_job(queued.id, {
        "status": "deferred", "result_summary_json": {"gemini_requests": 1},
    })

    finished = service.execute_job(queued.id)

    assert finished.result_summary["gemini_requests"] == 1
    assert repo.article.status == "needs_review"
    assert "interrupted" in repo.article.blog_generation_json["issues"][0]
    provider.generate_structured.assert_not_called()


def test_blog_worker_preserves_draft_edits_and_logs_usage_after_dispatch(strict_blog) -> None:
    service, ai_repo, repo, provider, *_ = strict_blog
    queued = _enqueue(service)

    def edit_during_request() -> None:
        with pytest.raises(ConflictError, match="already started|has started"):
            service.cancel_job(queued.id, user_id=11, ip_address=None)
        repo.article.body_html = "<p>Updated by the administrator.</p>"

    provider.on_generate = edit_during_request
    finished = service.execute_job(queued.id)

    assert finished.error_code == "ARTICLE_CHANGED"
    assert finished.result_summary["gemini_requests"] == 1
    assert repo.article.body_html == "<p>Updated by the administrator.</p>"
    assert ai_repo.logs[0]["total_measured_tokens"] == 600


def test_banned_word_draft_requires_explicit_correction_in_the_same_workflow(strict_blog) -> None:
    service, _ai_repo, repo, provider, *_ = strict_blog
    service.banned_words = lambda: BannedWordMatcher(["quiet moment", "scenarios"])
    queued = _enqueue(service)

    finished = service.execute_job(queued.id)

    assert finished.result_summary["gemini_requests"] == 1
    assert repo.article.status == "needs_review"
    assert repo.article.banned_word_violations_json == [
        {"phrase": "quiet moment", "section": "Body (Choose a starting point)", "count": 1},
    ]
    args = provider.generate_structured.call_args.kwargs
    assert '["quiet moment","scenarios"]' in args["system_instruction"]
    with pytest.raises(ConflictError, match="Fix with AI"):
        service.retry_job(queued.id, user_id=11, ip_address=None, dispatch=False)
    assert provider.calls == 1

    provider.response["body_markdown"] = MARKDOWN.replace("a quiet moment", "a few minutes")
    corrected = service.execute_job(_enqueue_fix(service).id)

    assert corrected.status == "completed"
    assert corrected.result_summary["gemini_requests"] == 1
    assert repo.article.body_html.count("<a href=") == len(GENERATION_LINKS)
    assert repo.article.banned_word_violations_json == []


def test_blog_checks_banned_primary_keyword_before_links_or_research(strict_blog) -> None:
    service, _ai_repo, repo, provider, select_links, prepare_research = strict_blog
    service.banned_words = lambda: BannedWordMatcher(["Test topic"])

    finished = service.execute_job(_enqueue(service).id)

    assert finished.result_summary["gemini_requests"] == 0
    assert repo.article.status == repo.topic.status == "needs_review"
    conflicts = repo.article.banned_word_violations_json
    assert conflicts[0] == {"phrase": "Test topic", "section": "Primary keyword", "count": 1}
    assert {item["section"] for item in conflicts} == {"Primary keyword", "SEO title", "Blog title"}
    select_links.assert_not_called()
    prepare_research.assert_not_called()
    provider.generate_structured.assert_not_called()


def test_blog_planner_regeneration_replaces_existing_draft_and_resets_to_draft(strict_blog) -> None:
    service, _ai_repo, repo, provider, *_ = strict_blog
    first = service.execute_job(_enqueue(service).id)
    assert first.status == "completed"
    assert provider.calls == 1

    repo.article.status = "approved"
    provider.response["meta_description"] = (
        "Freshly regenerated guide metadata for editorial review."
    )
    provider.response["body_markdown"] = MARKDOWN.replace(
        "a quiet moment", "a fresh perspective"
    )

    queued = service.enqueue_article_generation(
        7,
        3,
        provider_id=None,
        user_id=11,
        ip_address="127.0.0.1",
        dispatch=False,
        ending_section="conclusion",
        force_regenerate=True,
    )
    assert queued.force_regenerate is True
    assert queued.trigger_type == "regenerate"

    regenerated = service.execute_job(queued.id)
    assert regenerated.status == "completed"
    assert regenerated.force_regenerate is True
    assert provider.calls == 2
    assert repo.article.status == "draft"
    assert "a fresh perspective" in repo.article.body_html
    assert repo.article.meta_description == (
        "Freshly regenerated guide metadata for editorial review."
    )


def test_website_blog_uses_single_request_for_a_complete_five_link_draft(strict_blog) -> None:
    service, _ai_repo, repo, provider, select_links, _research = strict_blog
    repo.topic.brief_json = {
        "website_blog": True,
        "article_language": "English",
        "writing_instructions": "Use practical examples.",
    }
    markdown = "# Test topic\n\n" + MARKDOWN.replace(
        "scenario catalog before",
        "[scenario catalog](https://example.test/games/scenarios) before",
    ).replace(
        "A test keyword appears in the worked example.",
        "A test keyword appears in the [worked example](https://example.test/blog/example).",
    )
    provider.response.update(body_markdown=markdown, internal_links=[link.url for link in LINKS])
    select_links.return_value = LINKS
    image_service = Mock()
    service.image_generation_service = image_service

    finished = service.execute_job(_enqueue(service).id)

    assert finished.status == "completed", finished.error_message
    assert finished.result_summary["gemini_requests"] == 1
    assert provider.calls == 1
    assert repo.article.body_markdown.startswith("# Test topic\n")
    assert repo.article.body_html.count("<a href=") == 5
    assert "<h1" not in repo.article.body_html
    assert select_links.call_args.kwargs["website_blog"] is True
    assert json.loads(
        provider.generate_structured.call_args.kwargs["user_prompt"]
    )["writing_instructions"] == "Use practical examples."
    image_service.generate_for_website.assert_not_called()


def test_website_blog_requires_five_approved_links_before_gemini(strict_blog) -> None:
    service, _ai_repo, repo, provider, select_links, _research = strict_blog
    repo.topic.brief_json = {"website_blog": True}
    select_links.side_effect = BlogLinkReviewError("Select two relevant blog posts.")

    finished = service.execute_job(_enqueue(service).id)

    assert finished.status == "failed"
    assert finished.result_summary["gemini_requests"] == 0
    assert repo.article.status == "needs_review"
    assert provider.calls == 0
