from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urlsplit

from markdownify import markdownify
from pydantic import ValidationError

from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.core.logging import get_logger
from app.models.base import utc_now_naive
from app.models.editorial import is_blog_planner_topic, is_website_blog_topic
from app.services.ai.banned_word_matching import BannedWordViolation
from app.services.ai.banned_word_policy import banned_prompt, banned_word_messages, check_article
from app.services.ai.cache import compute_sha256_json
from app.services.ai.context_builder import format_knowledge_summary, sanitize_untrusted_text
from app.services.ai.exceptions import (
    AiError,
    AiProviderNotConfiguredError,
    AiQuotaExhaustedError,
)
from app.services.ai.model_registry import normalize_model_name
from app.services.ai.prompt_log import (
    redact_ai_log_text,
    start_ai_prompt_log,
)
from app.services.ai.provider_runtime import PROVIDER_NAMES, generate_structured
from app.services.ai.token_tracker import estimate_tokens_from_text, resolve_usage_fields
from app.services.editorial.blog_article import (
    BLOG_SYSTEM_PROMPT,
    ENDING_HEADINGS,
    WEBSITE_BLOG_SYSTEM_PROMPT,
    BlogArticleOutput,
    WebsiteBlogArticleOutput,
    render_blog_body,
    selected_blog_titles,
)
from app.services.editorial.blog_links import (
    MAX_ADDITIONAL_BLOG_LINKS,
    MAX_BLOG_INTERNAL_LINKS,
    MIN_ADDITIONAL_BLOG_LINKS,
    MIN_BLOG_INTERNAL_LINKS,
    WEBSITE_BLOG_INTERNAL_LINKS,
    WEBSITE_BLOG_LINKS_PER_TYPE,
    BlogLinkReviewError,
    BlogLinkService,
    valid_article_url,
)
from app.services.editorial.blog_research import BlogResearchService
from app.services.editorial.blog_validation import (
    MARKDOWN_LINK,
    markdown_link_parts,
    validate_blog_article,
    validate_blog_titles,
)
from app.services.match_eligibility import MATCH_REVIEW_MESSAGE
from app.services.publishers.media import editorial_media_url
from app.services.scanner.url_normalizer import is_same_site

logger = get_logger("editorial.blog_generation")

if TYPE_CHECKING:
    from app.models.ai_generation_job import AiGenerationJob
    from app.models.editorial import EditorialArticle, EditorialTopic
    from app.models.website import Website
    from app.schemas.ai import AiGenerationJobResponse, BlogEndingSection
    from app.services.ai.generation_service import AiGenerationService


@dataclass(frozen=True)
class BlogJobClaim:
    id: int
    worker_id: str | None
    attempt_count: int
    created_by: int | None
    ai_provider_id: int | None
    job_payload_json: dict[str, Any]
    result_summary_json: dict[str, Any]


class BlogGenerationWorkflow:
    def __init__(self, service: AiGenerationService) -> None:
        self.service = service
        self.ai_repo = service.ai_repo
        assert service.editorial_repo is not None
        self.editorial_repo = service.editorial_repo
        self.settings = service.settings

    @staticmethod
    def fingerprint(article: EditorialArticle, topic: EditorialTopic) -> str:
        return compute_sha256_json(
            {
                "article": [
                    article.title,
                    article.slug,
                    article.focus_keyphrase,
                    article.secondary_keywords_json,
                    article.seo_title,
                    article.meta_description,
                    article.body_markdown,
                    article.body_html,
                    article.status,
                    article.featured_media_id,
                    getattr(article, "blog_generation_json", None),
                ],
                "topic": [
                    topic.title,
                    topic.focus_keyphrase,
                    topic.secondary_keywords_json,
                    topic.status,
                    topic.search_intent,
                    topic.article_type,
                    topic.brief_json,
                    topic.estimated_word_count,
                    getattr(topic, "target_content_id", None),
                    getattr(topic, "target_url", None),
                    str(getattr(topic, "target_publish_at", None)),
                ],
            }
        )

    @classmethod
    def idempotency_key(
        cls,
        article: EditorialArticle,
        topic: EditorialTopic,
        ending: BlogEndingSection | None,
        prior_job: AiGenerationJob | None,
    ) -> str:
        key = compute_sha256_json(
            [
                cls.fingerprint(article, topic),
                ending or "conclusion",
                prior_job.id if prior_job else None,
            ]
        )
        return f"blog:{article.id}:{key}"

    @staticmethod
    def link_context(article: EditorialArticle, topic: EditorialTopic) -> dict[str, Any]:
        _, title, primary, supporting = selected_blog_titles(article, topic)
        content_update = topic.article_type == "content_update"
        return {
            "title": title,
            "primary_keyword": primary,
            "supporting_keywords": supporting,
            "excluded_content_ids": [topic.target_content_id]
            if content_update and getattr(topic, "target_content_id", None)
            else [],
            "excluded_urls": [topic.target_url]
            if content_update and getattr(topic, "target_url", None)
            else [],
            "suggested_slug": article.slug,
        }

    def link_service(self) -> BlogLinkService:
        return BlogLinkService(
            getattr(self.editorial_repo, "db", None),
            self.settings,
            ai_repo=self.ai_repo,
        )

    def link_selection(
        self,
        website_id: int,
        article_id: int,
        *,
        selection: tuple[list[int], list[int]] | None = None,
        user_id: int | None = None,
    ) -> dict[str, Any]:
        site = self.service.website_repo.get_by_id(website_id)
        article = self.editorial_repo.get_article(
            website_id, article_id, for_update=selection is not None
        )
        if site is None or article is None:
            raise NotFoundError(f"Editorial article #{article_id} not found.")
        topic = self.editorial_repo.get_topic(website_id, article.topic_id)
        if topic is None or not is_blog_planner_topic(topic):
            raise ConflictError("Internal link selection is available for Blog Planner articles.")
        link_service = self.link_service()
        website_blog = is_website_blog_topic(topic)
        candidates = link_service.candidates(site, **self.link_context(article, topic))
        homepage = link_service.homepage(site)
        state = dict(getattr(article, "blog_generation_json", None) or {})
        links = state.get("links", [])
        manual_ids = state.get("manual_content_ids")
        if selection is not None:
            if article.status not in {"draft", "pending_review", "needs_review"}:
                raise ConflictError("Reopen the draft before changing its internal links.")
            job = self.ai_repo.get_latest_article_job(website_id, article_id, for_update=True)
            if job is not None and job.status in {"queued", "processing", "deferred"}:
                raise ConflictError("Wait for the current generation job to finish.")
            page_ids, blog_ids = selection
            by_id = {candidate.content_id: candidate for candidate in candidates}
            combined_ids = page_ids + blog_ids
            valid_count = (
                len(page_ids) == len(blog_ids) == WEBSITE_BLOG_LINKS_PER_TYPE
                if website_blog
                else MIN_ADDITIONAL_BLOG_LINKS <= len(combined_ids) <= MAX_ADDITIONAL_BLOG_LINKS
            )
            if (
                not valid_count
                or len(set(combined_ids)) != len(combined_ids)
                or any(
                    item not in by_id or by_id[item].content_type not in {"page", "game_page"}
                    for item in page_ids
                )
                or any(
                    item not in by_id or by_id[item].content_type != "blog_post"
                    for item in blog_ids
                )
            ):
                raise ValidationAppError(
                    "Select 2 distinct regular or game pages and 2 distinct blog posts."
                    if website_blog
                    else "Select 1 to 2 distinct pages or blog posts, in addition to the homepage."
                )
            manual_ids = combined_ids
            previous_selection = state.get("manual_content_ids")
            state["manual_content_ids"] = manual_ids
            state["link_policy_version"] = 3 if website_blog else 2
            if self.service._article_has_body(article) and (
                previous_selection != manual_ids
                and set(manual_ids)
                != {row["content_id"] for row in links if row["content_type"] != "homepage"}
            ):
                state["issues"] = list(
                    dict.fromkeys(
                        [
                            *state.get("issues", []),
                            "Apply and validate the replacement links in the draft, "
                            "or use Fix with AI.",
                        ]
                    )
                )
                self.editorial_repo.save_article(
                    article,
                    {"blog_generation_json": state, "status": "needs_review"},
                    user_id=user_id,
                )
            else:
                self.editorial_repo.save_article(
                    article,
                    {"blog_generation_json": state},
                    user_id=user_id,
                )
            logger.info(
                "Saved manual blog link selection for article #%s (%s additional links)",
                article_id,
                len(manual_ids),
                extra={
                    "structured_extra": {
                        "website_id": website_id,
                        "article_id": article_id,
                        "page_count": len(page_ids),
                        "blog_count": len(blog_ids),
                        "total_internal_links": len(manual_ids) + (1 if homepage else 0),
                    }
                },
            )
        if manual_ids is None:
            manual_ids = [row["content_id"] for row in links if row.get("content_id")]
        allowed_types = {candidate.content_id: candidate.content_type for candidate in candidates}
        return {
            "homepage_url": homepage.url if homepage else "",
            "candidates": [
                {
                    "website_content_id": item.content_id,
                    "url": item.url,
                    "title": item.title,
                    "content_type": item.content_type,
                }
                for item in candidates
            ],
            "links": [
                {
                    **row,
                    "website_content_id": row["content_id"],
                    "reason": row["relevance_reason"],
                }
                for row in links
            ],
            "page_ids": [
                item for item in manual_ids if allowed_types.get(item) in {"page", "game_page"}
            ],
            "blog_ids": [item for item in manual_ids if allowed_types.get(item) == "blog_post"],
            "required_link_count": WEBSITE_BLOG_INTERNAL_LINKS - 1
            if website_blog else MAX_ADDITIONAL_BLOG_LINKS,
        }

    def validate_saved(
        self,
        site: Website,
        article: EditorialArticle,
        topic: EditorialTopic,
        state: dict[str, Any],
    ) -> list[str]:
        link_service = self.link_service()
        homepage = link_service.homepage(site)
        candidates = {
            item.content_id: item
            for item in link_service.candidates(site, **self.link_context(article, topic))
        }
        links = state.get("links", [])
        manual = state.get("manual_content_ids")
        by_id = {item["content_id"]: item for item in links if item["content_type"] != "homepage"}
        selected = []
        issues = []
        if homepage is None:
            issues.append(
                "The registered homepage URL is no longer available in the Content Library."
            )
        else:
            selected.append(homepage.to_dict())
        for content_id in manual if manual is not None else by_id:
            candidate = candidates.get(content_id)
            link = by_id.get(content_id)
            if candidate is None or (manual is None and link and candidate.url != link["url"]):
                issues.append(f"Selected Content Library link #{content_id} is no longer eligible.")
            else:
                selected.append(candidate.to_dict())
        website_blog = is_website_blog_topic(topic)
        if website_blog and manual is not None and set(manual) != set(by_id):
            issues.append("Verify the relevance of the replacement links with Fix with AI.")
        legacy_internal_links = not website_blog and state.get("link_policy_version") is None
        minimum = 3 if legacy_internal_links else MIN_BLOG_INTERNAL_LINKS
        maximum = 5 if legacy_internal_links else MAX_BLOG_INTERNAL_LINKS
        if website_blog:
            minimum = maximum = WEBSITE_BLOG_INTERNAL_LINKS
        if not minimum <= len(selected) <= maximum:
            issues.append(
                "Select two regular or game pages and two blog posts, plus the homepage."
                if website_blog else
                f"Select {minimum - 1} to {maximum - 1} eligible pages or blog posts "
                f"({minimum} to {maximum} internal links total including the homepage)."
            )
        issues.extend(
            validate_blog_article(
                seo_title=article.seo_title,
                blog_title=article.title,
                markdown=article.body_markdown,
                primary_keyword=article.focus_keyphrase,
                supporting_keywords=article.secondary_keywords_json or [],
                website_domain=site.domain,
                approved_links=selected,
                ending_section=state.get("ending_section", "conclusion"),
                verified_reference_urls=[item["url"] for item in state.get("references", [])],
                legacy_internal_links=legacy_internal_links,
                minimum_word_count=300,
                website_blog=website_blog,
            )
        )
        deduped_issues = list(dict.fromkeys(issues))
        logger.info(
            "Validated saved blog article #%s: %s selected internal links, %s issue(s)",
            article.id,
            len(selected),
            len(deduped_issues),
            extra={
                "structured_extra": {
                    "website_id": site.id,
                    "article_id": article.id,
                    "selected_internal_links": len(selected),
                    "issue_count": len(deduped_issues),
                }
            },
        )
        return deduped_issues

    def execute(
        self,
        claimed: AiGenerationJob,
        site: Website,
        article: EditorialArticle,
        topic: EditorialTopic,
    ) -> AiGenerationJobResponse:
        job = BlogJobClaim(
            id=claimed.id,
            worker_id=claimed.worker_id,
            attempt_count=claimed.attempt_count,
            created_by=claimed.created_by,
            ai_provider_id=claimed.ai_provider_id,
            job_payload_json=dict(claimed.job_payload_json or {}),
            result_summary_json=dict(claimed.result_summary_json or {}),
        )
        payload = job.job_payload_json
        logger.info(
            "Executing Blog Planner %s job #%s for article #%s (website #%s)",
            "regeneration" if payload.get("force_regenerate") else "generation",
            job.id,
            article.id,
            site.id,
            extra={
                "structured_extra": {
                    "job_id": job.id,
                    "website_id": site.id,
                    "article_id": article.id,
                    "force_regenerate": bool(payload.get("force_regenerate")),
                    "fix_with_ai": bool(payload.get("fix_with_ai")),
                }
            },
        )
        if not self._matches(job, article, topic):
            return self._changed(job)
        website_blog = is_website_blog_topic(topic)
        state = dict(getattr(article, "blog_generation_json", None) or {})
        ending = payload.get("ending_section") or state.get("ending_section") or "conclusion"
        state.update({"attempted": True, "ending_section": ending})
        summary = job.result_summary_json or {}
        requests = summary.get("generation_requests", summary.get("gemini_requests", 0))
        if requests:
            return self._finish(
                job,
                article,
                topic,
                state,
                [
                    "The generation request was interrupted. Review the draft or use Fix with AI.",
                ],
                requests=requests,
                provider_type=summary.get("provider_type", "gemini"),
            )

        seo_title, title, primary, supporting = selected_blog_titles(article, topic)
        banned_words = self.service.banned_words()
        primary_conflicts = banned_words.check_keyword(primary)
        title_conflicts = banned_words.check_fields({"SEO title": seo_title, "Blog title": title})
        issues = validate_blog_titles(
            seo_title=seo_title, blog_title=title, primary_keyword=primary
        )
        if primary_conflicts:
            issues.insert(0, "Change the primary keyword before generating this article.")
        if title_conflicts:
            issues.append("Edit the selected titles to remove banned wording before generating.")
        if issues:
            return self._finish(
                job, article, topic, state, issues, preflight=True,
                violations=(primary_conflicts + title_conflicts) or None,
            )
        self.ai_repo.update_job(
            job.id,
            {
                "heartbeat_at": utc_now_naive(),
                "result_summary_json": {
                    "stage": "preparing",
                    "progress": 15,
                    "gemini_requests": 0,
                },
            },
        )
        manual_ids = state.get("manual_content_ids")
        if manual_ids is not None and not website_blog:
            manual_ids = manual_ids[:MAX_ADDITIONAL_BLOG_LINKS]
        try:
            links = self.link_service().select(
                site,
                **self.link_context(article, topic),
                search_intent=topic.search_intent,
                manual_content_ids=manual_ids,
                **({"website_blog": True} if website_blog else {}),
            )
        except BlogLinkReviewError as exc:
            return self._finish(job, article, topic, state, exc.issues, preflight=True)
        state["links"] = [link.to_dict() for link in links]
        state["link_policy_version"] = 3 if website_blog else 2
        if manual_ids is not None:
            state["manual_content_ids"] = manual_ids
        slot = getattr(article, "website_blog_slot", None) if website_blog else None
        research = BlogResearchService(
            getattr(self.editorial_repo, "db", None),
            self.settings,
            self.ai_repo,
        ).prepare(
            website_id=site.id,
            title=title,
            primary_keyword=primary,
            supporting_keywords=supporting,
            search_intent=topic.search_intent,
            article_type=topic.article_type,
            article_sources=self.editorial_repo.list_sources(article.id),
            localai_provider=self.service._localai_fallback_provider(),
            publication_at=(
                (slot.scheduled_at or slot.planned_at) if slot
                else getattr(topic, "target_publish_at", None)
            ),
            article_id=article.id,
        )
        state["references"] = research.references
        state["missing_information"] = research.missing_information
        if research.issues:
            return self._finish(
                job, article, topic, state, research.issues, preflight=True,
                awaiting_source_update=research.awaiting_source_update,
            )

        try:
            provider, api_key = self.service._resolve_provider_and_key(job.ai_provider_id)
        except AiError as exc:
            return self._finish(job, article, topic, state, [str(exc)])

        knowledge = self.ai_repo.get_knowledge_profile(site.id)
        editorial = self.editorial_repo.get_settings(site.id)
        preferences = (editorial.settings_json or {}) if editorial else {}
        brief = topic.brief_json or {}
        target_words = min(max(int(topic.estimated_word_count or 1200), 300), 3000)
        output_tokens = min(6800, max(1800, int(target_words * 2.1) + 650))
        for model in getattr(provider, "available_models_json", None) or []:
            limit = model.get("output_token_limit")
            if (
                isinstance(limit, int)
                and limit > 0
                and normalize_model_name(model.get("name") or "") == provider.selected_model
            ):
                output_tokens = min(output_tokens, limit)
                break
        context = {
            "seo_title": seo_title,
            "blog_title": title,
            "primary_keyword": primary,
            "supporting_keywords": supporting,
            "search_intent": topic.search_intent,
            "language": brief.get("article_language") or site.primary_language
            if website_blog else site.primary_language,
            "tone": site.tone,
            "target_words": target_words,
            "website_knowledge": format_knowledge_summary(site, knowledge)[:2800],
            "website_guidelines": sanitize_untrusted_text(site.writing_guidelines or "")[:1200],
            "website_ai_instructions": sanitize_untrusted_text(site.ai_instructions or "")[:1200],
            "editorial_preferences": {
                key: preferences[key]
                for key in (
                    "required_disclaimers",
                    "editorial_guidelines",
                    "article_structure_preferences",
                    "writing_tone",
                )
                if preferences.get(key)
            },
            "topic_angle": sanitize_untrusted_text(str(brief.get("angle") or ""))[:500],
            "selected_ending": ENDING_HEADINGS[ending],
            "approved_internal_links": state["links"],
            "research_references": research.references,
            "source_generation_instructions": research.generation_instructions,
            "missing_research_information": research.missing_information,
        }
        if website_blog:
            context["writing_instructions"] = sanitize_untrusted_text(
                str(brief.get("writing_instructions") or "")
            )[:4000]
        system_prompt = (
            WEBSITE_BLOG_SYSTEM_PROMPT if website_blog else BLOG_SYSTEM_PROMPT
        ) + banned_prompt(banned_words.phrases)
        output_model = WebsiteBlogArticleOutput if website_blog else BlogArticleOutput
        if payload.get("fix_with_ai") and self.service._article_has_body(article):
            system_prompt += (
                " Correct only the listed problems and update approved links as needed. "
                "Preserve accurate sections and the administrator's wording wherever possible."
            )
            context["draft_to_correct"] = article.body_markdown or markdownify(
                article.body_html,
                heading_style="ATX",
            )
            if len(context["draft_to_correct"]) > 32_000:
                return self._finish(
                    job,
                    article,
                    topic,
                    state,
                    [
                        "The draft exceeds 32,000 characters. Edit it before retrying.",
                    ],
                )
            context["validation_issues"] = state.get("issues", [])
            context["banned_word_violations"] = (
                getattr(article, "banned_word_violations_json", None) or []
            )
        user_prompt = json.dumps(context, ensure_ascii=False)
        estimated = estimate_tokens_from_text(system_prompt + user_prompt)
        try:
            self.service.quota_manager.ensure_available(provider, planned_input_tokens=estimated)
        except AiQuotaExhaustedError as exc:
            current = self._owned(job)
            if current is None or current.status != "processing":
                return self._return_current(job)
            deferred = self.ai_repo.update_job(
                job.id,
                {
                    "status": "deferred",
                    "defer_reason": str(exc)[:255],
                    "next_retry_at": utc_now_naive() + timedelta(minutes=15),
                    "error_code": exc.code,
                    "error_message": str(exc)[:500],
                    "result_summary_json": {
                        "stage": "deferred",
                        "progress": 15,
                        "gemini_requests": 0,
                    },
                },
            )
            assert deferred is not None
            return self.service._to_job_response(deferred)

        current_topic = self.editorial_repo.get_topic(topic.website_id, topic.id, for_update=True)
        current_article = self.editorial_repo.get_article(
            article.website_id,
            article.id,
            for_update=True,
        )
        current = self._owned(job)
        if current is None or current.status != "processing":
            return self._return_current(job)
        if (
            current_topic is None
            or current_article is None
            or not self._matches(job, current_article, current_topic)
        ):
            return self._changed(job)
        request_info = {
            "provider_type": provider.provider_type,
            "generation_requests": 1,
            "gemini_requests": int(provider.provider_type == "gemini"),
        }
        self.ai_repo.update_job(
            job.id,
            {
                "heartbeat_at": utc_now_naive(),
                "result_summary_json": {
                    "stage": "generating",
                    "progress": 35,
                    **request_info,
                },
            },
        )
        generated = None
        result = None
        code = None
        image_requests = 0
        violations: list[BannedWordViolation] | None = None
        exc_caught: Exception | None = None
        log_session = start_ai_prompt_log(
            ai_repo=self.ai_repo,
            encryption_key=self.settings.app_encryption_key,
            task_type="article_generation",
            model_name=provider.selected_model,
            job_id=job.id,
            ai_provider_id=provider.id,
            website_id=site.id,
            system_instruction=system_prompt,
            user_prompt=user_prompt,
            estimated_input_tokens=estimated,
            api_key=api_key,
            initial_message=(
                f"Started {'website blog' if website_blog else 'blog'} generation "
                f"for '{title[:80]}' using {provider.selected_model}."
            ),
            initial_detail=f"Estimated input: {estimated:,} tokens",
        )
        try:
            log_session.step(
                "request_sent",
                f"Sending article generation request to {provider.selected_model} "
                f"(timeout {provider.request_timeout_seconds}s).",
            )
            result = generate_structured(
                self.settings, provider, self.service.provider_client,
                api_key=api_key,
                system_instruction=system_prompt,
                user_prompt=user_prompt,
                response_schema=output_model.model_json_schema(),
                temperature=provider.default_temperature,
                max_output_tokens=output_tokens,
                allow_retries=False,
            )
            log_session.step(
                "response_received",
                f"Received response ({len(result.raw_text):,} chars). Validating article...",
            )
            generated, issues = self._parse(result.raw_text, output_model)
            if result.completion_status not in {None, "completed"}:
                issues.append(
                    f"{PROVIDER_NAMES[provider.provider_type]} returned an incomplete "
                    f"article ({result.completion_status})."
                )
            if generated is not None:
                issues.extend(
                    self._validate(generated, site, title, seo_title, primary, supporting, state)
                )
                violations = check_article(
                    self.service.banned_words(), title=title,
                    seo_title=seo_title, meta_description=generated.meta_description,
                    body_markdown=generated.body_markdown,
                )
        except AiError as exc:
            exc_caught = exc
            result = getattr(exc, "provider_result", None)
            code = exc.code
            issues = [redact_ai_log_text(str(exc), api_key)[:500]]
        if generated is not None and not issues and not violations and not website_blog:
            image_service = self.service.image_generation_service
            if image_service is not None:
                placements = self._inline_image_placements(generated.body_markdown)
                self.ai_repo.update_job(
                    job.id,
                    {
                        "heartbeat_at": utc_now_naive(),
                        "result_summary_json": {
                            "stage": "generating_images",
                            "progress": 80,
                            **request_info,
                            "image_requests": image_requests,
                        },
                    },
                )
                try:
                    if not self.settings.app_encryption_key.strip():
                        raise AiProviderNotConfiguredError(
                            "Configure APP_ENCRYPTION_KEY before generating public article images."
                        )
                    for heading, paragraph_number in placements:
                        alt_text = f"Illustration for {heading}"[:255]
                        asset = image_service.generate_for_website(
                            website_id=site.id,
                            prompt=(
                                f"Create an original, text-free editorial illustration for the "
                                f"article section '{heading}' in '{title}'. Keep it conceptual, "
                                "accurate to the topic, and free of logos or watermarks."
                            ),
                            image_context="inline editorial article image",
                            task_type="blog_image_generation",
                            alt_text=alt_text,
                        )
                        generated = generated.model_copy(
                            update={
                                "body_markdown": self._insert_inline_image(
                                    generated.body_markdown,
                                    heading,
                                    paragraph_number,
                                    editorial_media_url(self.settings, asset.id),
                                    alt_text,
                                )
                            }
                        )
                        image_requests += 1
                        self.ai_repo.update_job(
                            job.id,
                            {
                                "heartbeat_at": utc_now_naive(),
                                "result_summary_json": {
                                    "stage": "generating_images",
                                    "progress": 80 + image_requests * 5,
                                    **request_info,
                                    "image_requests": image_requests,
                                },
                            },
                        )
                except AiError as exc:
                    issues.append(
                        "Article image generation needs review: "
                        f"{redact_ai_log_text(str(exc))[:400]}"
                    )
                    code = exc.code
        review_messages = issues + banned_word_messages(violations or [])
        if review_messages and code is None:
            code = "ARTICLE_VALIDATION_FAILED"
        usage = resolve_usage_fields(estimated_input_tokens=estimated, provider_result=result)
        final_status = (
            "invalid_response"
            if review_messages and result
            else "failed"
            if review_messages
            else "succeeded"
        )
        log_session.finish(
            status=final_status,
            model_name=result.model_name if result else provider.selected_model,
            response_text=result.raw_text if result else None,
            provider_result=result,
            latency_ms=result.latency_ms if result else None,
            error_code=code,
            error_message=" ".join(review_messages)[:500] if review_messages else None,
            exception=exc_caught,
            final_detail=(
                f"Generated {image_requests} image(s)" if image_requests else None
            ),
        )
        return self._finish(
            job,
            article,
            topic,
            state,
            issues,
            generated=generated,
            requests=1,
            provider_type=provider.provider_type,
            usage=usage,
            seo_title=seo_title,
            blog_title=title,
            violations=violations,
            image_requests=image_requests,
        )

    @staticmethod
    def _inline_image_placements(markdown: str) -> list[tuple[str, int]]:
        lines = markdown.splitlines()
        sections: list[tuple[str, list[int]]] = []
        current_heading: str | None = None
        paragraphs: list[int] = []
        in_paragraph = False

        def finish_paragraph() -> None:
            nonlocal in_paragraph
            if in_paragraph:
                paragraphs.append(len(paragraphs) + 1)
                in_paragraph = False

        def finish_section() -> None:
            nonlocal current_heading, paragraphs
            if current_heading and paragraphs:
                sections.append((current_heading, paragraphs))
            current_heading = None
            paragraphs = []

        for line in lines:
            heading = re.fullmatch(r"##\s+(.+?)\s*#*", line.strip())
            if heading:
                finish_paragraph()
                finish_section()
                current_heading = heading.group(1).strip()
                continue
            if re.match(r"#{1,6}\s+", line.strip()):
                finish_paragraph()
                continue
            if current_heading is None:
                continue
            if not line.strip():
                finish_paragraph()
            elif not re.match(r"^(?:[-+*]|\d+[.)])\s+", line.strip()):
                in_paragraph = True
        finish_paragraph()
        finish_section()
        non_ending = [
            section
            for section in sections
            if section[0].strip().casefold()
            not in {"call to action", "faqs", "conclusion", "final thoughts"}
        ]
        candidates = non_ending or sections
        placements = [
            (heading, paragraph_number)
            for heading, paragraph_numbers in candidates
            for paragraph_number in paragraph_numbers
        ]
        return placements[:2]

    @staticmethod
    def _insert_inline_image(
        markdown: str,
        heading: str,
        paragraph_number: int,
        url: str,
        alt_text: str,
    ) -> str:
        lines = markdown.splitlines()
        heading_line = f"## {heading}"
        try:
            start = lines.index(heading_line) + 1
        except ValueError:
            return markdown
        paragraph_count = 0
        paragraph_end: int | None = None
        in_paragraph = False
        for index in range(start, len(lines)):
            line = lines[index]
            if line.startswith("#"):
                break
            if not line.strip():
                if in_paragraph:
                    paragraph_count += 1
                    if paragraph_count == paragraph_number:
                        paragraph_end = index
                        break
                    in_paragraph = False
                continue
            if line.startswith("!["):
                continue
            in_paragraph = True
            if index == len(lines) - 1:
                paragraph_count += 1
                if paragraph_count == paragraph_number:
                    paragraph_end = index + 1
        if paragraph_end is None:
            return markdown
        lines[paragraph_end:paragraph_end] = [
            "",
            f"![{alt_text}]({url})",
            "",
        ]
        return "\n".join(lines)

    @staticmethod
    def _parse(
        raw_text: str, output_model: type[BlogArticleOutput] = BlogArticleOutput
    ) -> tuple[BlogArticleOutput | None, list[str]]:
        try:
            cleaned = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", raw_text.strip())
            output = json.loads(cleaned)
        except json.JSONDecodeError:
            return None, ["The model returned incomplete or invalid structured JSON."]
        if not isinstance(output, dict):
            return None, ["The model did not return the required article JSON object."]
        try:
            return output_model.model_validate(output), []
        except ValidationError as exc:
            issues = [
                f"Model response field {'.'.join(map(str, issue['loc']))}: {issue['msg']}."
                for issue in exc.errors()
            ]
            fields = {
                key: output[key] if isinstance(output.get(key), str) else ""
                for key in (
                    "seo_title",
                    "blog_title",
                    "meta_description",
                    "suggested_slug",
                    "body_markdown",
                )
            }
            if fields["body_markdown"] and len(fields["body_markdown"]) <= 500_000:
                return BlogArticleOutput.model_construct(**fields, references_used=[]), issues
            return None, issues

    @staticmethod
    def _validate(
        generated: BlogArticleOutput,
        site: Website,
        title: str,
        seo_title: str,
        primary: str,
        supporting: list[str],
        state: dict[str, Any],
    ) -> list[str]:
        reference_urls = [reference["url"] for reference in state["references"]]
        issues = validate_blog_article(
            seo_title=generated.seo_title,
            blog_title=generated.blog_title,
            markdown=generated.body_markdown,
            primary_keyword=primary,
            supporting_keywords=supporting,
            website_domain=site.domain,
            approved_links=state["links"],
            ending_section=state["ending_section"],
            verified_reference_urls=reference_urls,
            minimum_word_count=300,
            website_blog=state.get("link_policy_version") == 3,
        )
        if isinstance(generated, WebsiteBlogArticleOutput) and (
            set(generated.internal_links) != {link["url"] for link in state["links"]}
        ):
            issues.append("The internal_links list must contain all five approved URLs once.")
        if generated.blog_title != title:
            issues.append("The generated blog title differs from the selected blog title.")
        if generated.seo_title != seo_title:
            issues.append("The generated SEO title differs from the selected SEO title.")
        if not generated.meta_description.strip():
            issues.append("The generated meta description is empty.")
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", generated.suggested_slug):
            issues.append("The generated slug must contain lowercase words separated by hyphens.")
        elif any(
            generated.suggested_slug
            == unquote(urlsplit(link["url"]).path).rstrip("/").split("/")[-1]
            for link in state["links"]
            if link["content_type"] == "blog_post"
        ):
            issues.append("The generated slug matches a selected related blog post.")
        invalid_refs = set(generated.references_used) - set(reference_urls)
        if invalid_refs:
            issues.append(
                f"The model listed unverified research URLs: {', '.join(sorted(invalid_refs))}."
            )
        if reference_urls and not generated.references_used:
            issues.append(
                "The article does not identify any of the supplied research references used."
            )
        cited_urls = {
            markdown_link_parts(match)[1]
            for match in MARKDOWN_LINK.finditer(generated.body_markdown)
        }
        cited_external = {
            url
            for url in cited_urls
            if valid_article_url(url) and not is_same_site(url, site.domain)
        }
        used_urls = set(generated.references_used)
        if cited_external - used_urls:
            issues.append("Add every external Markdown citation to the references used list.")
        if any(
            not is_same_site(url, site.domain)
            for url in (used_urls & set(reference_urls)) - cited_urls
        ):
            issues.append("Cite the external references used in the article body.")
        return list(dict.fromkeys(issues))

    def _matches(self, job: BlogJobClaim, article: EditorialArticle, topic: EditorialTopic) -> bool:
        payload = job.job_payload_json or {}
        if not is_blog_planner_topic(topic):
            return False
        if payload.get("fix_with_ai"):
            eligible = article.status == "needs_review" and topic.status in {
                "approved",
                "needs_review",
            }
        elif payload.get("force_regenerate"):
            eligible = article.status in {
                "draft",
                "pending_review",
                "needs_review",
                "approved",
            } and topic.status in {"approved", "needs_review"}
        else:
            eligible = (
                (article.status, topic.status) in {
                    ("draft", "approved"), ("awaiting_source_update", "awaiting_source_update")
                }
                and not self.service._article_has_body(article)
            )
        if not eligible:
            return False
        if payload.get("blog_fingerprint"):
            return self.fingerprint(article, topic) == payload["blog_fingerprint"]
        return compute_sha256_json(
            self.service._article_generation_snapshot(article)
        ) == payload.get("article_fingerprint")

    def _owned(self, job: BlogJobClaim) -> AiGenerationJob | None:
        current = self.ai_repo.get_job_by_id(job.id, for_update=True)
        if current is None or (current.worker_id, current.attempt_count) != (
            job.worker_id,
            job.attempt_count,
        ):
            return None
        return current

    def _return_current(self, job: BlogJobClaim) -> AiGenerationJobResponse:
        self.ai_repo.rollback()
        current = self.ai_repo.get_job_by_id(job.id)
        if current is None:
            raise NotFoundError(f"AI job #{job.id} not found.")
        return self.service._to_job_response(current)

    def _changed(self, job: BlogJobClaim) -> AiGenerationJobResponse:
        current = self._owned(job)
        if current is None or current.status != "processing":
            return self._return_current(job)
        failed = self.ai_repo.update_job(
            job.id,
            {
                "status": "failed",
                "completed_at": utc_now_naive(),
                "error_code": "ARTICLE_CHANGED",
                "error_message": "The article or topic changed before generation could finish.",
            },
        )
        assert failed is not None
        return self.service._to_job_response(failed)

    def _finish(
        self,
        job: BlogJobClaim,
        article: EditorialArticle,
        topic: EditorialTopic,
        state: dict[str, Any],
        issues: list[str],
        *,
        preflight: bool = False,
        awaiting_source_update: bool = False,
        requests: int = 0,
        provider_type: str | None = None,
        generated: BlogArticleOutput | None = None,
        usage: dict[str, Any] | None = None,
        seo_title: str | None = None,
        blog_title: str | None = None,
        violations: list[BannedWordViolation] | None = None,
        image_requests: int = 0,
    ) -> AiGenerationJobResponse:
        current_topic = self.editorial_repo.get_topic(topic.website_id, topic.id, for_update=True)
        current_article = self.editorial_repo.get_article(
            article.website_id, article.id, for_update=True
        )
        current_job = self._owned(job)
        if current_job is None or current_job.status != "processing":
            return self._return_current(job)
        if (
            current_topic is None
            or current_article is None
            or not self._matches(job, current_article, current_topic)
        ):
            return self._changed(job)

        if generated is not None and any(
            row.get("source_kind") == "sports_schedule" for row in state.get("references", [])
        ):
            from app.services.editorial.website_blog_publication import reference_issues

            slot = getattr(current_article, "website_blog_slot", None)
            when = (
                (slot.scheduled_at or slot.planned_at) if slot else current_topic.target_publish_at
            )
            if not when or reference_issues(
                current_article, state, as_of=when, repository=self.editorial_repo
            ):
                issues.append(MATCH_REVIEW_MESSAGE)
        issues = list(dict.fromkeys(issues))
        review_messages = issues + banned_word_messages(violations or [])
        state["issues"] = issues
        # An existing article needs human review, never an automatic replacement.
        waiting = awaiting_source_update and not self.service._article_has_body(current_article)
        review_status = "awaiting_source_update" if waiting else "needs_review"
        updates = {
            "blog_generation_json": state,
            "status": review_status if review_messages else "draft",
        }
        slot = getattr(current_article, "website_blog_slot", None)
        if slot and is_website_blog_topic(current_topic):
            slot.error_message = review_messages[0][:500] if review_messages else None
            slot.reservation_status = "needs_review" if review_messages else "in_progress"
        prior_body = self.service._article_has_body(current_article)
        if (
            generated is not None
            and generated.body_markdown.strip()
            and (not review_messages or not prior_body)
        ):
            markdown = generated.body_markdown.strip()
            _, _, primary, supporting = selected_blog_titles(current_article, current_topic)
            updates.update(
                {
                    "title": blog_title or current_article.title,
                    "focus_keyphrase": primary,
                    "secondary_keywords_json": supporting,
                    "seo_title": seo_title or current_article.seo_title,
                    "meta_description": generated.meta_description[:500].strip(),
                    "body_markdown": markdown,
                    "body_html": render_blog_body(
                        markdown, website_blog=is_website_blog_topic(current_topic)
                    ),
                }
            )
            if not review_messages:
                updates["slug"] = generated.suggested_slug[:255]
            state["references_used"] = [
                url
                for url in dict.fromkeys(generated.references_used)
                if url in {reference["url"] for reference in state["references"]}
            ]
        elif prior_body:
            # Never bind retained text to new research from an unsuccessful regeneration.
            original = current_article.blog_generation_json or {}
            state["references"] = original.get("references", [])
            state["references_used"] = original.get("references_used", [])
        if violations is not None:
            if generated is None or "body_markdown" in updates:
                updates["banned_word_violations_json"] = violations
            else:
                updates["banned_word_violations_json"] = check_article(
                    self.service.banned_words(), title=current_article.title,
                    seo_title=current_article.seo_title,
                    meta_description=current_article.meta_description,
                    body_markdown=current_article.body_markdown,
                    body_html=current_article.body_html,
                )
        regenerating = bool((job.job_payload_json or {}).get("force_regenerate"))
        self.editorial_repo.save_article(
            current_article,
            updates,
            user_id=job.created_by,
            commit=False,
            change_note=(
                "Blog Planner needs review"
                if review_messages
                else (
                    "Blog Planner draft regenerated"
                    if regenerating
                    else "Blog Planner draft updated"
                )
            ),
        )
        logger.info(
            "Finished Blog Planner %s job #%s for article #%s (%s review message(s))",
            "regeneration" if regenerating else "generation",
            job.id,
            article.id,
            len(review_messages),
            extra={
                "structured_extra": {
                    "job_id": job.id,
                    "website_id": article.website_id,
                    "article_id": article.id,
                    "force_regenerate": regenerating,
                    "review_message_count": len(review_messages),
                    "status": updates["status"],
                }
            },
        )
        brief = dict(current_topic.brief_json or {})
        had_preflight_issues = "blog_generation_issues" in brief
        if preflight or had_preflight_issues:
            if preflight:
                brief["blog_generation_issues"] = review_messages
            else:
                brief.pop("blog_generation_issues", None)
            self.editorial_repo.update_topic(
                current_topic,
                {
                    "status": review_status if preflight else "approved",
                    "brief_json": brief,
                },
                commit=False,
            )
        finished = self.ai_repo.update_job(
            job.id,
            {
                "status": "failed" if review_messages else "completed",
                "completed_at": utc_now_naive(),
                "error_code": "AWAITING_SOURCE_UPDATE" if waiting else (
                    "BLOG_NEEDS_REVIEW" if review_messages else None
                ),
                "error_message": review_messages[0][:500] if review_messages else None,
                "result_summary_json": {
                    "stage": review_status if review_messages else "completed",
                    "progress": 100,
                    "provider_type": provider_type,
                    "generation_requests": requests,
                    "gemini_requests": requests if provider_type == "gemini" else 0,
                    "image_requests": image_requests,
                    "validation_issues": issues,
                    "banned_word_violations": violations or [],
                    "research_missing_information": state.get("missing_information", []),
                    **(usage or {}),
                },
            },
        )
        assert finished is not None
        return self.service._to_job_response(finished)
