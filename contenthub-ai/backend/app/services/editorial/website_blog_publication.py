from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import SQLAlchemyError

from app.core.exceptions import AppError, ConflictError, NotFoundError, ValidationAppError
from app.core.logging import get_logger
from app.models.base import ensure_utc, utc_now_naive
from app.models.blog_generation import WebsiteBlogSlot
from app.models.editorial import EditorialArticle, is_website_blog_topic
from app.models.website import Website
from app.models.website_content import WebsiteContent
from app.repositories.blog_generation_repo import SQLAlchemyBlogGenerationRepository
from app.services.ai.banned_word_policy import (
    banned_word_messages,
    banned_words_for_repository,
    check_article,
)
from app.services.content.duplicate import compute_content_hash
from app.services.content.markdown import count_words
from app.services.editorial.blog_generation import BlogGenerationWorkflow
from app.services.editorial.blog_links import valid_article_url
from app.services.editorial.blog_research import research_requirements
from app.services.editorial.weekly_blog_service import (
    as_local_date,
    frequency_period,
    keyword_identity,
    local_utc,
)
from app.services.match_eligibility import (
    ELIGIBLE_STATUSES,
    MATCH_REVIEW_MESSAGE,
    first_eligible_start,
)
from app.services.scanner.url_normalizer import hash_url, is_same_site, normalize_url

if TYPE_CHECKING:
    from app.repositories.editorial_repo import EditorialRepositoryProtocol
    from app.services.ai.generation_service import AiGenerationService
    from app.services.editorial.editorial_service import EditorialService

logger = get_logger("editorial.website_blog_publication")


class WebsiteBlogPublication:
    def __init__(self, editorial: EditorialService) -> None:
        self.editorial = editorial
        self.repo = SQLAlchemyBlogGenerationRepository(editorial.editorial_repo.db)

    def _article_and_slot(
        self, website_id: int, article_id: int, *, allow_archived: bool = False,
    ) -> tuple[EditorialArticle, WebsiteBlogSlot]:
        article = self.editorial.editorial_repo.get_article(website_id, article_id, for_update=True)
        slot = self.repo.slot_for_article(website_id, article_id, lock=True)
        if article is None or slot is None:
            raise NotFoundError("Website blog article not found.")
        if article.status == "published" or slot.actual_published_at is not None:
            raise ConflictError("This website blog has already been published.")
        if not allow_archived and (
            slot.active_keyword_hash is None or article.status == "archived"
        ):
            raise ConflictError("This website blog has already been published or cancelled.")
        return article, slot

    def approve(
        self, website_id: int, article_id: int, *, user_id: int | None,
        scheduled_at: datetime | None = None,
    ) -> EditorialArticle:
        site = self.repo.website(website_id, lock=True)
        if site is None or site.status != "active":
            raise ConflictError("Activate the target website before approving a blog.")
        article, slot = self._article_and_slot(website_id, article_id)
        if slot.approved_revision_id or article.status not in {
            "draft", "pending_review", "needs_review",
        }:
            raise ConflictError("Edit this draft before approving a new revision.")
        generation = self.repo.ai_job(website_id, article_id)
        if generation and generation.status in {"queued", "processing", "deferred"}:
            raise ConflictError("Wait for the current generation job to finish before approving.")
        stamp = self._reserve_time(
            site, slot, scheduled_at or slot.scheduled_at or slot.planned_at, on_approval=True,
        )
        validate_website_blog(
            site, article, slot, self.editorial.ai_generation_service, reference_time=stamp,
        )
        article.topic.target_publish_at = stamp
        config = self.repo.settings(website_id)
        profile_id = config.publishing_profile_id if config else None
        publishing = self.editorial.article_publishing_service
        if profile_id is not None and (
            publishing is None
            or not publishing.is_website_blog_profile_ready(website_id, profile_id)
        ):
            raise ConflictError("Verify the publishing profile or switch to manual posting.")
        if profile_id is not None and not self.editorial.settings.automation_managed_schedules:
            raise ConflictError("Enable managed automation before scheduling publication.")
        self.editorial.editorial_repo.save_article(
            article, {
                "status": "approved", "banned_word_violations_json": [],
                "blog_generation_json": {**(article.blog_generation_json or {}), "issues": []},
            },
            user_id=user_id, commit=False, change_note="Website blog revision approved",
        )
        self.repo.db.flush()
        slot.approved_revision_id = self.repo.latest_revision_id(article.id)
        if slot.approved_revision_id is None:
            raise ConflictError("The approved article revision could not be recorded.")
        slot.reservation_status = "in_progress"
        slot.error_message = None
        if profile_id is None:
            self.repo.db.commit()
        else:
            assert publishing is not None
            publishing.enqueue_publication(
                website_id, article_id, profile_id, requested_status="publish",
                available_at=stamp, dispatch=False, website_blog_slot=slot,
            )
        return article

    def _reserve_time(
        self, site: Website, slot: WebsiteBlogSlot, timestamp: datetime,
        *, on_approval: bool = False,
    ) -> datetime:
        stamp = ensure_utc(timestamp).replace(tzinfo=None, microsecond=0)
        now = utc_now_naive()
        if stamp <= now:
            if not on_approval:
                raise ValidationAppError("Choose a new future publication date and time.")
            # A late approval must pass today's capacity and source checks.
            stamp = now.replace(microsecond=0)
        config = self.repo.settings(site.id)
        start, end = frequency_period(
            as_local_date(stamp), config.frequency if config else "weekly",
        )
        period_start, period_end = local_utc(start), local_utc(end)
        other_slots = [item for item in self.repo.active_slots(site.id) if item.id != slot.id]
        allocated = [
            item.actual_published_at or item.scheduled_at or item.planned_at
            for item in other_slots
        ]
        allocated.extend(self.repo.visible_publication_times(site.id, period_start, period_end))
        allocated.extend(row[-1] for row in self.repo.existing_topics(site.id) if row[-1])
        if stamp in allocated or any(
            item.active_slot_key == stamp.isoformat() for item in other_slots
        ):
            raise ConflictError("Another active article already holds that publishing time.")
        if sum(period_start <= item < period_end for item in allocated) >= (
            config.posts if config else 1
        ):
            raise ConflictError("The website's posting target is already reserved for this period.")
        slot.active_slot_key = stamp.isoformat()
        slot.scheduled_at = stamp
        return stamp

    def reschedule(self, website_id: int, article_id: int, scheduled_at: datetime) -> None:
        site = self.repo.website(website_id, lock=True)
        if site is None or site.status != "active":
            raise ConflictError("Activate the target website before rescheduling.")
        article, slot = self._article_and_slot(website_id, article_id)
        job = self._editable_job(slot)
        stamp = self._reserve_time(site, slot, scheduled_at)
        if (
            slot.approved_revision_id
            and self.repo.latest_revision_id(article.id) != slot.approved_revision_id
        ):
            raise ConflictError("Approve the current revision before rescheduling.")
        if slot.approved_revision_id or article.body_html.strip() or has_match_reference(article):
            issues = reference_issues(
                article, article.blog_generation_json or {}, as_of=stamp,
                repository=self.editorial.editorial_repo,
            )
            if issues:
                raise ValidationAppError(issues[0])
        article.topic.target_publish_at = stamp
        if job:
            if not slot.approved_revision_id:
                raise ConflictError("Approve the article before rescheduling its publishing job.")
            if job.attempts >= self.editorial.settings.publishing_max_attempts:
                raise ConflictError("Article publication retry limit has been reached.")
            job.available_at = stamp
            job.status = "queued"
            job.started_at = None
            job.completed_at = None
            job.error_message = None
            job.result_json = {**(job.result_json or {}), "scheduled_at": stamp.isoformat()}
            record = self.editorial.editorial_repo.get_publication_record_by_idempotency_key(
                job.idempotency_key
            )
            if record:
                record.status = "queued"
                record.scheduled_at = stamp
                record.error_message = None
            article.status = "scheduled"
        slot.error_message = None
        self.repo.db.commit()

    def _editable_job(self, slot: WebsiteBlogSlot) -> Any:
        if slot.publication_job_id is None:
            return None
        job = self.editorial.editorial_repo.get_publication_job(
            slot.publication_job_id, for_update=True,
        )
        if job and job.status in {"processing", "verification_required", "completed"}:
            raise ConflictError("Verify the publication outcome before changing the article.")
        return job

    def invalidate_approval(self, slot: WebsiteBlogSlot) -> None:
        job = self._editable_job(slot)
        if job and job.status not in {"cancelled", "failed"}:
            job.status = "cancelled"
            job.completed_at = utc_now_naive()
            record = self.editorial.editorial_repo.get_publication_record_by_idempotency_key(
                job.idempotency_key,
            )
            if record is not None:
                record.status = "cancelled"
        slot.approved_revision_id = None
        slot.publication_job_id = None
        slot.error_message = None

    def cancel(
        self, website_id: int, article_id: int, *, user_id: int | None, reject: bool = False,
    ) -> None:
        site = self.repo.website(website_id, lock=True)
        article, slot = self._article_and_slot(website_id, article_id, allow_archived=reject)
        if reject:
            generation = self.repo.ai_job(website_id, article_id)
            if generation and generation.status == "processing":
                raise ConflictError(
                    "Wait for the active AI generation job to finish before rejecting this article."
                )
            if generation and generation.status in {"queued", "deferred"}:
                generation.status = "cancelled"
                generation.completed_at = utc_now_naive()
                generation.error_message = "Article rejected by administrator."
            if any(
                rec.status == "published"
                for rec in self.editorial.editorial_repo.list_publication_records(article.id)
            ):
                raise ConflictError("Published articles cannot be removed.")
        self.invalidate_approval(slot)
        topic = self.repo.topic(slot.topic_id)
        if topic and site and (topic.brief_json or {}).get("from_planned_keyword_bank"):
            bank = list(site.planned_keyword_bank or [])
            reserved = keyword_identity(slot.keyword)
            if all(keyword_identity(item) != reserved for item in bank):
                site.planned_keyword_bank = [*bank, slot.keyword]
        if reject:
            self.repo.db.delete(slot)
            self.repo.db.flush()
            self.repo.db.delete(article)
            self.repo.db.flush()
            if topic is not None:
                self.repo.db.delete(topic)
            self.repo.db.commit()
            return
        slot.active_keyword_hash = None
        slot.active_slot_key = None
        slot.reservation_status = "unused"
        slot.error_message = "Cancelled by administrator."
        if topic:
            original = topic.topic_hash
            topic.topic_hash = hashlib.sha256(
                f"{original}:cancelled:{slot.id}".encode()
            ).hexdigest()
            topic.status = "cancelled"
        self.editorial.editorial_repo.save_article(
            article, {"status": "archived"}, user_id=user_id, change_note=slot.error_message,
        )

    def record_manual(
        self, website_id: int, article_id: int, url: str, *, user_id: int | None,
    ) -> Any:
        site = self.repo.website(website_id, lock=True)
        if site is None or site.status != "active":
            raise ConflictError("Activate the target website before recording its publication.")
        article, slot = self._article_and_slot(website_id, article_id)
        if slot.publication_job_id or not slot.approved_revision_id or article.status != "approved":
            raise ConflictError("Approve this article for manual posting first.")
        if self.repo.latest_revision_id(article.id) != slot.approved_revision_id:
            raise ConflictError("Approve the current revision before recording publication.")
        if not valid_article_url(url) or not is_same_site(url, site.domain):
            raise ValidationAppError("Enter the actual published URL on the registered website.")
        try:
            validate_website_blog(site, article, slot, self.editorial.ai_generation_service)
        except ValidationAppError as exc:
            if exc.code == "MATCH_REVIEW_REQUIRED":
                slot.approved_revision_id = None
                slot.error_message = MATCH_REVIEW_MESSAGE
                slot.reservation_status = "needs_review"
                self.editorial.editorial_repo.save_article(
                    article, {"status": "needs_review"}, user_id=user_id,
                    change_note=MATCH_REVIEW_MESSAGE,
                )
            raise
        now = utc_now_naive()
        record = self.editorial.editorial_repo.create_publication_record(
            {
                "article_id": article_id, "profile_id": None, "job_id": None, "medium_id": None,
                "idempotency_key": f"website-blog-manual:{slot.id}",
                "platform": "manual", "published_url": url, "status": "published",
                "api_verified": False, "administrator_reported": True, "published_at": now,
                "response_json": {"verification": "administrator_reported", "reported_by": user_id},
            },
            commit=False,
        )
        content_id = sync_website_blog(self.repo, article, slot, url, now)
        self.repo.db.commit()
        publishing = self.editorial.article_publishing_service
        if publishing and publishing.inspect_published_blog:
            try:
                publishing.inspect_published_blog(website_id, content_id)
            except (AppError, OSError, SQLAlchemyError) as exc:
                self.repo.db.rollback()
                logger.warning(
                    "Could not queue an indexing check for manually published article %s (%s).",
                    article_id, type(exc).__name__,
                )
        return record


def validate_website_blog(
    site: Website, article: EditorialArticle, slot: WebsiteBlogSlot,
    ai: AiGenerationService | None, *, reference_time: datetime | None = None,
) -> None:
    if not is_website_blog_topic(article.topic):
        raise ValidationAppError("The article is missing its website blog plan.")
    if keyword_identity(article.focus_keyphrase) != keyword_identity(slot.keyword):
        raise ValidationAppError("Keep the reserved keyword or cancel and plan a replacement.")
    if ai is None:
        raise ConflictError("Article validation is unavailable.")
    generation = dict(article.blog_generation_json or {})
    workflow = BlogGenerationWorkflow(ai)
    issues = workflow.validate_saved(site, article, article.topic, generation)
    if not article.meta_description.strip():
        issues.append("Enter a meta description before publishing.")
    if not article.slug or not article.body_html.strip():
        issues.append("A slug and complete article are required.")
    bans = banned_words_for_repository(ai.editorial_repo)
    issues.extend(banned_word_messages(
        check_article(
            bans, title=article.title, seo_title=article.seo_title,
            meta_description=article.meta_description,
            body_html=article.body_html, body_markdown=article.body_markdown,
        ) + bans.check_keyword(article.focus_keyphrase)
    ))
    stamp = reference_time or max(slot.scheduled_at or slot.planned_at, utc_now_naive())
    current = reference_issues(article, generation, as_of=stamp, repository=ai.editorial_repo)
    if MATCH_REVIEW_MESSAGE in current:
        raise ValidationAppError(MATCH_REVIEW_MESSAGE, code="MATCH_REVIEW_REQUIRED")
    issues.extend(current)
    if issues:
        raise ValidationAppError(" ".join(dict.fromkeys(issues))[:2000])


def has_match_reference(article: EditorialArticle) -> bool:
    return any(
        row.get("source_kind") == "sports_schedule"
        for row in (getattr(article, "blog_generation_json", None) or {}).get("references") or []
    )


def reference_issues(
    article: EditorialArticle, generation: dict[str, Any], *, as_of: datetime | None = None,
    repository: EditorialRepositoryProtocol | None = None,
) -> list[str]:
    now = ensure_utc(as_of or utc_now_naive())
    required, sport = research_requirements(
        article.title, getattr(article, "focus_keyphrase", "") or "",
        getattr(getattr(article, "topic", None), "article_type", "") or "", now=now,
    )
    references = generation.get("references") or []
    fixtures = [row for row in references if row.get("source_kind") == "sports_schedule"]
    if sport or fixtures:
        if not fixtures or repository is None:
            return [MATCH_REVIEW_MESSAGE]
        for row in fixtures:
            facts = row.get("facts") or {}
            try:
                kickoff = ensure_utc(datetime.fromisoformat(str(facts.get("starts_at_utc"))))
            except ValueError:
                return [MATCH_REVIEW_MESSAGE]
            if (
                facts.get("status") not in ELIGIBLE_STATUSES
                or kickoff.replace(tzinfo=None) < first_eligible_start(now)
                or re.search(r"\b(?:today|tonight)\b", article.title, re.I)
                or (
                    re.search(r"\btomorrow\b", article.title, re.I)
                    and as_local_date(kickoff) != as_local_date(now) + timedelta(days=1)
                )
                or not repository.match_reference_is_current(facts, article.website_id, 0, now)
            ):
                return [MATCH_REVIEW_MESSAGE]
        return []
    if not required:
        return []
    for row in references:
        try:
            retrieved_at = ensure_utc(datetime.fromisoformat(str(row.get("retrieved_at"))))
        except ValueError:
            continue
        if now - timedelta(days=7) <= retrieved_at <= now:
            return []
    return ["Refresh time-sensitive references and review the article before publication."]


def sync_website_blog(
    repository: SQLAlchemyBlogGenerationRepository, article: EditorialArticle,
    slot: WebsiteBlogSlot, url: str, now: datetime,
) -> int:
    canonical = normalize_url(url)
    url_hash = hash_url(canonical)
    content = repository.content(article.website_id, url_hash)
    if content is None:
        content = WebsiteContent(
            website_id=article.website_id, url_hash=url_hash, url=url, canonical_url=canonical,
            title=article.title, content_hash="",
        )
        repository.db.add(content)
    content.content_type = "blog_post"
    content.classification_method = "website_blog"
    content.url = url
    content.canonical_url = canonical
    content.title = article.title
    content.h1_text = article.title
    content.meta_description = article.meta_description
    content.original_content = article.body_html
    content.extracted_content = article.body_markdown
    content.markdown_content = article.body_markdown
    content.content_hash = compute_content_hash(article.title, article.body_markdown)
    content.language = str((article.topic.brief_json or {}).get("article_language") or "en")[:32]
    content.keywords = [article.focus_keyphrase, *(article.secondary_keywords_json or [])]
    content.word_count = count_words(article.body_markdown)
    content.extraction_status = "extracted"
    content.status = "extracted"
    content.extraction_error = None
    content.featured_media_id = article.featured_media_id
    content.published_at = now
    content.discovery_sources = list(dict.fromkeys(
        [*(content.discovery_sources or []), "website_blog_publication"]
    ))
    repository.db.flush()
    repository.save_published_keyword(
        content, article.focus_keyphrase, list(article.secondary_keywords_json or []),
        keyword_identity(article.focus_keyphrase), now,
    )
    slot.actual_published_at = now
    slot.reservation_status = "used"
    slot.error_message = None
    article.status = "published"
    article.topic.status = "published"
    return content.id
