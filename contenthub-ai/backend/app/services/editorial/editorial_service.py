from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter
from contextlib import suppress
from datetime import UTC, date, datetime, timedelta
from datetime import time as dtime
from itertools import islice
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlsplit
from zoneinfo import ZoneInfo

import trafilatura
from bs4 import BeautifulSoup
from markdownify import markdownify
from rapidfuzz import fuzz
from sqlalchemy import case, delete, func, or_, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.core.logging import get_logger
from app.models.backlink_indexing import BacklinkRecord
from app.models.base import ensure_utc, utc_now_naive
from app.models.editorial import (
    ArticlePublicationRecord,
    EditorialArticle,
    EditorialArticleLink,
    EditorialPlan,
    EditorialTopic,
    is_blog_planner_topic,
    is_website_blog_topic,
)
from app.models.medium import Medium, MediumManualTask, MediumPlatform, MediumReservation
from app.models.platform import Platform
from app.models.publishing import PublishingJob, PublishingSchedule
from app.models.social_post import SocialPost, SocialPostRevision
from app.models.social_profile import SocialProfile
from app.repositories.ai_repo import AiRepositoryProtocol, SQLAlchemyAiRepository
from app.repositories.content_repo import ContentRepositoryProtocol
from app.repositories.editorial_repo import (
    EditorialRepositoryProtocol,
    SQLAlchemyEditorialRepository,
)
from app.repositories.keyword_approval_repo import KeywordApprovalRepositoryProtocol
from app.repositories.social_post_repo import (
    SocialPostRepositoryProtocol,
    SQLAlchemySocialPostRepository,
)
from app.repositories.social_profile_repo import (
    SocialProfileRepositoryProtocol,
    SQLAlchemySocialProfileRepository,
)
from app.repositories.website_repo import WebsiteRepositoryProtocol
from app.schemas.common import PaginationMeta
from app.schemas.editorial import EditorialSettings
from app.schemas.medium import ManualTaskCreate, MediumResponse
from app.services.ai.banned_word_policy import (
    banned_prompt,
    banned_word_messages,
    banned_words_for_repository,
    check_article,
)
from app.services.ai.exceptions import AiProviderNotConfiguredError
from app.services.ai.function_routing import assigned_provider
from app.services.ai.localai import (
    LocalAiProvider,
    LocalAiTopicSuggestion,
    normalize_localai_base_url,
)
from app.services.ai.prompt_log import classify_ai_log_status, start_ai_prompt_log
from app.services.ai.provider_runtime import chat_config
from app.services.content_approval_service import KeywordReuseService
from app.services.editorial.blog_article import render_blog_body
from app.services.editorial.blog_generation import BlogGenerationWorkflow
from app.services.editorial.editorial_images import (
    build_editorial_featured_image_prompt,
    build_editorial_inline_image_prompt,
    is_editorial_medium_article,
)
from app.services.editorial.random_post_copy import (
    BACKLINK_COPIES_JSON_SCHEMA,
    EDITORIAL_BACKLINK_COPIES_JSON_SCHEMA,
    RANDOM_TOPICS_JSON_SCHEMA,
    build_backlink_localai_prompts,
    build_medium_brand_keyphrase_and_title,
    build_random_localai_prompts,
    interleave_source_items,
    natural_item_fallback,
    resolve_brand_label,
    resolve_medium_brand_keyphrase,
)
from app.services.match_eligibility import MATCH_REVIEW_MESSAGE, match_reference
from app.services.media_service import MediaService
from app.services.medium_scheduling import cadence_slots, cadence_window, publication_slot
from app.services.publishers.media import editorial_media_url
from app.services.scanner.exceptions import ScannerError, SSRFBlockedError
from app.services.scanner.security import SafeHttpFetcher
from app.services.seo.analysis import classify_search_intent, keyword_hash, normalize_keyword

if TYPE_CHECKING:
    from app.services.ai.generation_service import AiGenerationService
    from app.services.editorial.article_publishing_service import ArticlePublishingService
    from app.services.mediums import MediumService
    from app.services.social_image_generation_service import SocialImageGenerationService

logger = get_logger("editorial.service")

MAX_EDITORIAL_BACKLINKS_PER_WEBSITE_MEDIUM = 3

PENDING_BLOG_STATUSES = (
    "idea", "planned", "in_progress", "draft", "pending_review",
    "needs_review", "awaiting_source_update", "needs_update",
)

EDITORIAL_DEFAULT_SETTINGS: dict[str, Any] = {
    "primary_language": "en",
    "secondary_languages": [],
    "target_country": None,
    "target_audience": None,
    "writing_tone": None,
    "content_categories": [],
    "default_article_length": 1200,
    "articles_per_week": 2,
    "articles_per_month": 8,
    "publication_days": [],
    "publication_times": [],
    "default_author": None,
    "editorial_guidelines": None,
    "restricted_topics": [],
    "required_disclaimers": [],
    "internal_linking_requirements": None,
    "seo_preferences": {},
    "article_structure_preferences": None,
    "image_requirements": None,
}
SEO_LENGTH_DEFAULTS = {"title": (50, 60), "description": (130, 160)}
_CAPACITY_STATUSES = {"planned", "reserved", "published"}
_FULL_SLOT_CODES = {"MEDIUM_POSTING_LIMIT", "MEDIUM_LIMIT_REACHED", "MEDIUM_POSTING_SLOT_EXISTS"}

ALLOWED_HTML_TAGS = {
    "a",
    "blockquote",
    "br",
    "code",
    "em",
    "figcaption",
    "figure",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "hr",
    "img",
    "li",
    "ol",
    "p",
    "pre",
    "s",
    "strong",
    "table",
    "tbody",
    "td",
    "th",
    "thead",
    "tr",
    "u",
    "ul",
}
ALLOWED_HTML_ATTRIBUTES = {"alt", "href", "src", "title", "target", "rel", "colspan", "rowspan"}
ALLOWED_URL_SCHEMES = {"http", "https"}


def sanitize_article_html(value: str) -> str:
    soup = BeautifulSoup(value or "", "html.parser")
    for tag in list(soup.find_all(True)):
        if tag.name not in ALLOWED_HTML_TAGS:
            tag.unwrap()
            continue
        for attribute in list(tag.attrs):
            if attribute not in ALLOWED_HTML_ATTRIBUTES:
                del tag.attrs[attribute]
        for attribute in ("href", "src"):
            raw_url = tag.get(attribute)
            if not isinstance(raw_url, str):
                continue
            parsed = urlparse(raw_url.strip())
            unsafe_scheme = parsed.scheme and parsed.scheme.lower() not in ALLOWED_URL_SCHEMES
            if unsafe_scheme or raw_url.strip().startswith("//"):
                del tag.attrs[attribute]
        if tag.name == "a" and tag.get("target") == "_blank":
            tag["rel"] = ["noopener", "noreferrer"]
    return str(soup)


def _article_snapshot(article: EditorialArticle) -> dict[str, Any]:
    return {
        "title": article.title,
        "slug": article.slug,
        "focus_keyphrase": article.focus_keyphrase,
        "secondary_keywords_json": list(article.secondary_keywords_json or []),
        "seo_title": article.seo_title,
        "meta_description": article.meta_description,
        "body_html": article.body_html,
        "body_markdown": article.body_markdown,
        "status": article.status,
        "featured_media_id": article.featured_media_id,
    }


def _seo_length_range(preferences: dict[str, Any], field: str) -> tuple[int, int]:
    default_min, default_max = SEO_LENGTH_DEFAULTS[field]
    raw_min = str(preferences.get(f"{field}_min", default_min))
    raw_max = str(preferences.get(f"{field}_max", default_max))
    if not (raw_min.isdecimal() and raw_max.isdecimal()):
        raise ValueError(f"SEO {field} minimum and maximum must be whole numbers.")
    minimum, maximum = int(raw_min), int(raw_max)
    if not 0 < minimum <= maximum <= 500:
        raise ValueError(f"SEO {field} range must be between 1 and 500 in ascending order.")
    return minimum, maximum


def validate_article_seo(
    *,
    title: str,
    seo_title: str,
    meta_description: str,
    body_html: str,
    focus_keyphrase: str,
    secondary_keywords: list[str],
    website_domain: str,
    settings: dict[str, Any],
    include_internal_links_check: bool = True,
) -> dict[str, Any]:
    soup = BeautifulSoup(body_html or "", "html.parser")
    text = " ".join(soup.stripped_strings)
    words = re.findall(r"\b[\w'-]+\b", text, flags=re.UNICODE)
    preferences = settings.get("seo_preferences") or {}

    def read_range(field: str) -> tuple[int, int]:
        try:
            return _seo_length_range(preferences, field)
        except ValueError:
            return SEO_LENGTH_DEFAULTS[field]

    title_min, title_max = read_range("title")
    description_min, description_max = read_range("description")
    h1_nodes = soup.find_all("h1")
    headings = soup.find_all(["h1", "h2", "h3"])
    focus_norm = normalize_keyword(focus_keyphrase)
    title_norm = normalize_keyword(f"{title} {seo_title}")
    description_norm = normalize_keyword(meta_description)
    introduction_norm = normalize_keyword(" ".join(soup.stripped_strings)[:600])
    checks: list[dict[str, Any]] = []

    def add(name: str, status: str, message: str, weight: int = 8) -> None:
        checks.append({"name": name, "status": status, "message": message, "weight": weight})

    title_length = len(seo_title.strip())
    add(
        "seo_title_length",
        "passed" if title_min <= title_length <= title_max else "warning",
        (
            f"SEO title is {title_length} characters; configured preference is "
            f"{title_min}-{title_max}."
        ),
    )
    description_length = len(meta_description.strip())
    add(
        "meta_description_length",
        "passed" if description_min <= description_length <= description_max else "warning",
        f"Meta description is {description_length} characters; configured preference is "
        f"{description_min}-{description_max}.",
    )
    add(
        "h1_count",
        "passed" if len(h1_nodes) == 1 else "needs_improvement",
        f"Found {len(h1_nodes)} H1 headings; one is preferred.",
        12,
    )

    skipped_level = False
    previous_level = 0
    for heading in headings:
        level = int(heading.name[-1])
        if previous_level and level > previous_level + 1:
            skipped_level = True
        previous_level = level
    add(
        "heading_hierarchy",
        "warning" if skipped_level else "passed",
        "Heading levels skip a level." if skipped_level else "Heading levels are sequential.",
    )

    if focus_norm:
        add(
            "focus_keyphrase_title",
            "passed" if focus_norm in title_norm else "warning",
            "Focus keyphrase is present in the title."
            if focus_norm in title_norm
            else "Focus keyphrase is not present in the SEO/article title.",
        )
        add(
            "focus_keyphrase_description",
            "passed" if focus_norm in description_norm else "warning",
            "Focus keyphrase is present in the meta description."
            if focus_norm in description_norm
            else "Focus keyphrase is not present in the meta description.",
        )
        add(
            "focus_keyphrase_intro",
            "passed" if focus_norm in introduction_norm else "warning",
            "Focus keyphrase appears near the start of the article."
            if focus_norm in introduction_norm
            else "Focus keyphrase does not appear near the start of the article.",
        )
    else:
        add("focus_keyphrase", "not_applicable", "No approved focus keyphrase is set.", 0)

    secondary_found = [
        term
        for term in secondary_keywords
        if normalize_keyword(term) and normalize_keyword(term) in normalize_keyword(text)
    ]
    add(
        "secondary_keywords",
        "passed" if secondary_found else ("warning" if secondary_keywords else "not_applicable"),
        f"{len(secondary_found)} of {len(secondary_keywords)} approved secondary keywords appear."
        if secondary_keywords
        else "No approved secondary keywords are set.",
    )
    add(
        "word_count",
        "passed" if len(words) >= 300 else "needs_improvement",
        f"Article contains {len(words)} words; 300 words is the minimum editorial check.",
        10,
    )

    paragraphs = [p for p in soup.find_all("p") if p.get_text(" ", strip=True)]
    long_paragraphs = [
        len(re.findall(r"\b[\w'-]+\b", p.get_text(" ", strip=True))) for p in paragraphs
    ]
    long_count = sum(count > 120 for count in long_paragraphs)
    add(
        "paragraph_length",
        "warning" if long_count else "passed",
        f"{long_count} paragraph(s) exceed 120 words."
        if long_count
        else "No paragraphs exceed 120 words.",
    )

    domain = (
        urlparse(
            website_domain if "://" in website_domain else f"https://{website_domain}"
        ).hostname
        or ""
    ).lower()
    if include_internal_links_check and domain:
        internal_links = 0
        external_links = 0
        for link in soup.find_all("a", href=True):
            parsed = urlparse(str(link["href"]))
            host = (parsed.hostname or "").lower()
            if not host or host == domain or host.endswith(f".{domain}"):
                internal_links += 1
            else:
                external_links += 1
        if 2 <= internal_links <= 3:
            link_status = "passed"
            link_message = (
                f"Found {internal_links} internal link(s) (target: 2-3); "
                f"{external_links} external link(s)."
            )
        elif internal_links > 3:
            link_status = "warning"
            link_message = (
                f"Found {internal_links} internal link(s); keep internal links between 2 and 3 "
                f"({external_links} external link(s))."
            )
        else:
            link_status = "warning"
            link_message = (
                f"Found {internal_links} internal link(s); target 2 to 3 internal links "
                f"({external_links} external link(s))."
            )
        add("internal_links", link_status, link_message)
        logger.info(
            "Evaluated article SEO internal links for %s: %s internal, %s external (%s)",
            domain,
            internal_links,
            external_links,
            link_status,
            extra={
                "structured_extra": {
                    "domain": domain,
                    "internal_links": internal_links,
                    "external_links": external_links,
                    "status": link_status,
                }
            },
        )
    else:
        add(
            "internal_links",
            "not_applicable",
            "No internal links check required for Random posts.",
            0,
        )

    images = soup.find_all("img")
    missing_alt = sum(not str(image.get("alt") or "").strip() for image in images)
    add(
        "image_alt_text",
        "needs_improvement" if missing_alt else ("passed" if images else "not_applicable"),
        f"{missing_alt} of {len(images)} image(s) are missing alt text."
        if images
        else "No article images were added.",
    )
    add(
        "link_health",
        "not_applicable",
        (
            "Remote links were not fetched; validation is deterministic and makes no network "
            "requests."
        ),
        0,
    )

    score = 100
    for check in checks:
        if check["status"] == "warning":
            score -= int(check["weight"] * 0.5)
        elif check["status"] == "needs_improvement":
            score -= check["weight"]
    return {
        "score": max(0, score),
        "score_disclaimer": (
            "Application-generated editorial checklist score only; it is not a Google "
            "ranking score."
        ),
        "checks": checks,
        "word_count": len(words),
    }


class EditorialService:
    def __init__(
        self,
        *,
        settings: Settings,
        website_repo: WebsiteRepositoryProtocol,
        content_repo: ContentRepositoryProtocol,
        keyword_repo: KeywordApprovalRepositoryProtocol,
        editorial_repo: EditorialRepositoryProtocol,
        fetcher: SafeHttpFetcher,
        medium_service: MediumService | None = None,
        ai_repo: AiRepositoryProtocol | None = None,
        social_post_repo: SocialPostRepositoryProtocol | None = None,
        social_profile_repo: SocialProfileRepositoryProtocol | None = None,
        ai_generation_service: AiGenerationService | None = None,
        article_publishing_service: ArticlePublishingService | None = None,
        image_generation_service: SocialImageGenerationService | None = None,
    ) -> None:
        self.settings = settings
        self.website_repo = website_repo
        self.content_repo = content_repo
        self.keyword_repo = keyword_repo
        self.editorial_repo = editorial_repo
        self.fetcher = fetcher
        self.medium_service = medium_service
        self.ai_repo = ai_repo
        self.social_post_repo = social_post_repo
        self.social_profile_repo = social_profile_repo
        self.ai_generation_service = ai_generation_service
        self.article_publishing_service = article_publishing_service
        self.image_generation_service = image_generation_service

    def _website(self, website_id: int) -> Any:
        website = self.website_repo.get_by_id(website_id)
        if website is None:
            raise NotFoundError(f"Website #{website_id} not found.")
        return website

    def _settings_dict(self, website_id: int) -> dict[str, Any]:
        website = self._website(website_id)
        row = self.editorial_repo.get_settings(website_id)
        stored = dict(row.settings_json or {}) if row else {}
        inherited = {
            "primary_language": website.primary_language,
            "target_country": website.target_country,
            "target_audience": website.target_audience,
            "writing_tone": website.tone,
            "editorial_guidelines": website.writing_guidelines,
            "restricted_topics": website.restricted_keywords or [],
        }
        return {**EDITORIAL_DEFAULT_SETTINGS, **inherited, **stored}

    def get_settings(self, website_id: int) -> dict[str, Any]:
        website = self._website(website_id)
        row = self.editorial_repo.get_settings(website_id)
        inherited = {
            "primary_language": website.primary_language,
            "target_country": website.target_country,
            "target_audience": website.target_audience,
            "writing_tone": website.tone,
            "editorial_guidelines": website.writing_guidelines,
            "restricted_topics": website.restricted_keywords or [],
        }
        values = {**EDITORIAL_DEFAULT_SETTINGS, **inherited, **(row.settings_json if row else {})}
        validated = EditorialSettings.model_validate(values)
        return {
            **validated.model_dump(),
            "website_id": website_id,
            "inherited_website_profile": inherited,
            "updated_at": row.updated_at if row else None,
        }

    def update_settings(
        self, website_id: int, data: dict[str, Any], *, user_id: int | None
    ) -> dict[str, Any]:
        self._website(website_id)
        normalized = EditorialSettings.model_validate(data).model_dump()
        if any(
            not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", time)
            for time in normalized["publication_times"]
        ):
            raise ValidationAppError("Enter publication times in 24-hour HH:MM format.")
        try:
            for field in SEO_LENGTH_DEFAULTS:
                _seo_length_range(normalized["seo_preferences"], field)
        except ValueError as exc:
            raise ValidationAppError(str(exc)) from exc
        self.editorial_repo.save_settings(website_id, normalized, user_id)
        return self.get_settings(website_id)

    def list_plans(self, website_id: int, *, limit: int = 100) -> list[Any]:
        self._website(website_id)
        return self.editorial_repo.list_plans(website_id, limit=limit)

    @staticmethod
    def _to_utc_naive(value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValidationAppError("Editorial calendar timestamps must include a timezone.")
        return value.astimezone(UTC).replace(tzinfo=None)

    def generate_plan(
        self,
        website_id: int,
        *,
        plan_type: str,
        starts_at: datetime,
        ends_at: datetime,
        article_count: int | None,
        user_id: int | None,
        medium_id: int | None = None,
        post_type: str | None = None,
    ) -> dict[str, Any]:
        website = self._website(website_id)
        start = self._to_utc_naive(starts_at)
        end = self._to_utc_naive(ends_at)
        if end <= start:
            raise ValidationAppError("Editorial plan end must be later than its start.")
        if medium_id is not None:
            return self._generate_medium_plan(
                website_id, medium_id, post_type, plan_type, start, end, article_count, user_id
            )
        if post_type is not None:
            raise ValidationAppError("Select a medium to plan a posting type.")
        settings = self._settings_dict(website_id)
        if article_count is None:
            if plan_type == "weekly":
                article_count = settings["articles_per_week"]
            elif plan_type == "monthly":
                article_count = settings["articles_per_month"]
            else:
                weeks = max(1, ((end - start).days + 7) // 7)
                article_count = min(100, settings["articles_per_week"] * weeks)
        if not article_count:
            raise ValidationAppError(
                "Set an article count in editorial settings before generating a plan."
            )

        existing_topics = self.editorial_repo.list_topics(website_id, limit=1000)
        existing_articles = self.editorial_repo.list_articles(website_id, limit=1000)
        used = {
            normalize_keyword(term)
            for record in (*existing_topics, *existing_articles)
            for term in (record.title, record.focus_keyphrase)
            if normalize_keyword(term)
        }
        pages = self.content_repo.list_active_titles_and_urls(website_id)
        existing_titles = {normalize_keyword(title) for title, _url in pages}
        existing_urls = {url for _title, url in pages}
        restricted = {
            normalize_keyword(term)
            for term in settings["restricted_topics"]
            if normalize_keyword(term)
        }
        target_urls = {topic.target_url for topic in existing_topics if topic.target_url}
        candidates: list[dict[str, Any]] = []

        def add_candidate(
            phrase: str,
            *,
            evidence: dict[str, Any],
            target_url: str | None = None,
            opportunity_id: int | None = None,
            priority: str = "normal",
        ) -> None:
            phrase = phrase.strip()[:255]
            normalized = normalize_keyword(phrase)
            if not normalized or normalized in used:
                return
            if any(f" {term} " in f" {normalized} " for term in restricted):
                return
            if target_url in target_urls or (not target_url and normalized in existing_titles):
                return
            used.add(normalized)
            if target_url:
                target_urls.add(target_url)
            existing_page = target_url in existing_urls
            title = f"Update {phrase}" if existing_page else phrase
            candidates.append(
                {
                    "website_id": website_id,
                    "opportunity_id": opportunity_id,
                    "title": title[:500],
                    "topic_hash": keyword_hash(phrase),
                    "focus_keyphrase": phrase,
                    "secondary_keywords_json": [],
                    "search_intent": classify_search_intent(phrase),
                    "content_category": None,
                    "article_type": "content_update" if existing_page else "article",
                    "brief_json": {"evidence": evidence},
                    "priority": priority,
                    "target_platform": "manual",
                    "target_url": target_url,
                    "estimated_word_count": settings["default_article_length"],
                    "author_name": settings["default_author"],
                    "status": "idea",
                    "created_by": user_id,
                }
            )

        consumed_planned_keys: set[str] = set()
        for phrase in getattr(website, "planned_keyword_bank", None) or []:
            if len(candidates) >= article_count:
                break
            phrase = str(phrase).strip()
            before_len = len(candidates)
            add_candidate(
                phrase,
                priority="high",
                evidence={"source": "website_planned_keyword_bank"},
            )
            if len(candidates) > before_len:
                consumed_planned_keys.add(normalize_keyword(phrase))

        opportunities = self.editorial_repo.list_opportunities(website_id, limit=500)
        opportunities.sort(key=lambda item: (-float(item.score), item.keyword.casefold()))
        for row in opportunities:
            if len(candidates) >= article_count:
                break
            if row.status not in {"suggested", "accepted", "saved"}:
                continue
            add_candidate(
                row.keyword,
                opportunity_id=row.id,
                target_url=row.target_url,
                priority="high" if float(row.score) >= 70 else "normal",
                evidence=row.evidence_json,
            )
            if len(candidates) >= article_count:
                break

        if len(candidates) < article_count:
            for page in range(1, 51):
                entries, total = self.keyword_repo.list_approved_keyword_entries(
                    website_id=website_id,
                    approved_only=True,
                    exclude_backlink_excluded=True,
                    page=page,
                    page_size=100,
                )
                for content, mapping, _approval in entries:
                    if content.url not in existing_urls:
                        continue
                    add_candidate(
                        mapping.focus_keyphrase,
                        evidence={
                            "source": "approved_keyword_mapping",
                            "content_id": content.id,
                            "title": content.title,
                        },
                        target_url=content.url,
                    )
                    if len(candidates) >= article_count:
                        break
                if len(candidates) >= article_count or not entries or page * 100 >= total:
                    break
        for phrase in getattr(website, "keyword_bank", None) or []:
            if len(candidates) >= article_count:
                break
            phrase = str(phrase).strip()
            add_candidate(phrase, evidence={"source": "website_keyword_bank"})

        if len(candidates) < article_count:
            extra_topics, model_name = self._suggest_localai_plan_candidates(
                website,
                settings,
                needed=article_count - len(candidates),
                existing_terms=used,
                restricted=restricted,
            )
            for item in extra_topics:
                if len(candidates) >= article_count:
                    break
                phrase = item.focus_keyphrase or item.title
                before_len = len(candidates)
                add_candidate(
                    phrase,
                    evidence={
                        "source": "localai",
                        "model": model_name,
                        "angle": item.angle or None,
                    },
                )
                if len(candidates) > before_len:
                    created_cand = candidates[-1]
                    if item.title:
                        created_cand["title"] = item.title[:500]
                    if item.secondary_keywords:
                        created_cand["secondary_keywords_json"] = list(item.secondary_keywords)
                    if item.content_category:
                        created_cand["content_category"] = item.content_category[:150]

        if not candidates:
            raise ValidationAppError(
                "No new topics match saved opportunities or approved keywords. "
                "Create a topic manually or add new keyword evidence."
            )
        local_tz = ZoneInfo(self.settings.app_timezone)
        occupied = self.planner_occupied_times(start, end)
        for index, topic in enumerate(candidates, start=1):
            scheduled = start + (end - start) * (index / (len(candidates) + 1))
            local = scheduled.replace(tzinfo=UTC).astimezone(local_tz)
            preferred = self._preferred_publication_time(local, settings)
            base_slot = preferred if start <= preferred <= end else scheduled
            resolved_slot = self._next_unoccupied_publish_time(
                base_slot, start=start, end=end, occupied=occupied
            )
            topic["target_publish_at"] = resolved_slot
            occupied.add(resolved_slot)
        plan, created_topics = self.editorial_repo.create_plan_with_topics(
            {
                "website_id": website_id,
                "title": f"{plan_type.title()} editorial plan",
                "plan_type": plan_type,
                "starts_at": start,
                "ends_at": end,
                "status": "draft",
                "created_by": user_id,
            },
            candidates,
        )
        if consumed_planned_keys:
            existing_planned = list(getattr(website, "planned_keyword_bank", None) or [])
            remaining_planned = [
                item
                for item in existing_planned
                if normalize_keyword(str(item)) not in consumed_planned_keys
            ]
            if len(remaining_planned) != len(existing_planned):
                if hasattr(self.website_repo, "update"):
                    self.website_repo.update(
                        website.id, {"planned_keyword_bank": remaining_planned}
                    )
                else:
                    website.planned_keyword_bank = remaining_planned
        return {"plan": plan, "topics": created_topics}

    def _mediums(self) -> MediumService:
        if self.medium_service is None:
            raise ValidationAppError("Medium planning is unavailable in this environment.")
        return self.medium_service

    def _backlink_fields(self, website_id: int, content_id: int) -> dict[str, Any]:
        content = self.content_repo.get_by_id(content_id)
        approval = self.keyword_repo.get_approval_by_content_id(content_id)
        keywords = self.keyword_repo.get_keyword_by_content_id(content_id)
        if approval and getattr(approval, "exclude_from_backlinks", False):
            raise ValidationAppError("Selected content is excluded from backlink generation.")
        if not (
            content
            and content.website_id == website_id
            and not content.is_excluded
            and approval
            and approval.status == "approved"
            and approval.submitted_content_hash == content.content_hash
            and not getattr(approval, "exclude_from_backlinks", False)
            and keywords
            and keywords.approval_status == "approved"
            and keywords.focus_keyphrase
        ):
            raise ValidationAppError("Select content with a current approved keyword mapping.")
        return {
            "target_content_id": content_id,
            "target_url": content.url,
            "focus_keyphrase": keywords.focus_keyphrase,
            "secondary_keywords_json": list(keywords.secondary_keywords_json or []),
            "brief_json": {
                "approved_anchor_text": list(keywords.anchor_text_variations_json or [])
            },
        }

    @staticmethod
    def _medium_topic_key(medium_id: int, post_type: str, identity: str) -> str:
        return keyword_hash(f"medium {medium_id} {post_type} {identity}")

    def _session(self) -> Any:
        if self.medium_service is not None:
            return self.medium_service.db
        if isinstance(self.editorial_repo, SQLAlchemyEditorialRepository):
            return self.editorial_repo.db
        return None

    def _ai_repository(self) -> AiRepositoryProtocol | None:
        if self.ai_repo is not None:
            return self.ai_repo
        db = self._session()
        return SQLAlchemyAiRepository(db) if db is not None else None

    def _social_post_repository(self) -> SocialPostRepositoryProtocol | None:
        if self.social_post_repo is not None:
            return self.social_post_repo
        db = self._session()
        return SQLAlchemySocialPostRepository(db) if db is not None else None

    def _social_profile_repository(self) -> SocialProfileRepositoryProtocol | None:
        if self.social_profile_repo is not None:
            return self.social_profile_repo
        db = self._session()
        return SQLAlchemySocialProfileRepository(db) if db is not None else None

    @staticmethod
    def _eligible_manila_days(start: datetime, end: datetime) -> list[datetime]:
        zone = ZoneInfo("Asia/Manila")
        begin = max(start, utc_now_naive())
        cur = (
            begin.replace(tzinfo=UTC)
            .astimezone(zone)
            .replace(hour=0, minute=0, second=0, microsecond=0)
        )
        end_day = (
            end.replace(tzinfo=UTC)
            .astimezone(zone)
            .replace(hour=0, minute=0, second=0, microsecond=0)
        )
        days: list[datetime] = []
        while cur <= end_day:
            days.append(cur)
            cur += timedelta(days=1)
        return days

    @staticmethod
    def _slot_utc_for_day(
        day_local: datetime,
        settings: dict[str, Any],
        slot_offset: int,
        begin: datetime,
        end: datetime,
        occupied: set[datetime],
    ) -> datetime | None:
        return publication_slot(
            day_local,
            slot_offset,
            begin,
            end,
            settings.get("publication_times") or [],
            occupied=occupied,
            allow_later_same_day=True,
        )

    def medium_plan_slots(
        self,
        medium: MediumResponse,
        post_type: str,
        start: datetime,
        end: datetime,
        *,
        limit: int = 100,
        legacy_default: int = 2,
    ) -> list[tuple[datetime, int]]:
        begin = max(start, utc_now_naive())
        if begin > end or limit <= 0:
            return []
        is_editorial = medium.category == "editorial"
        count = getattr(medium, f"{post_type}_count", None)
        frequency = getattr(medium, f"{post_type}_frequency", None)
        repo = self._mediums().repo
        if count is not None and frequency:
            if count == 0:
                return []
            window = cadence_window(begin, end, frequency)
            return cadence_slots(
                count,
                frequency,
                begin,
                end,
                repo.reservations_for_window(medium.id, *window),
                post_type,
                limit=limit,
                max_per_day=1 if is_editorial else None,
                respect_all_post_types_per_day=is_editorial,
            )

        # Preserve existing combined limits until the administrator chooses a cadence.
        days = self._eligible_manila_days(begin, end)
        budget = self._weekly_post_budget(
            medium,
            post_type,
            len(days),
            default_when_unset=legacy_default,
        )
        if not days or not budget:
            return []
        rows = repo.reservations_for_window(medium.id, *cadence_window(begin, end, "daily"))
        used = Counter(
            when.replace(tzinfo=UTC).astimezone(days[0].tzinfo).date()
            for kind, status, when, _ in rows
            if kind == post_type and status in _CAPACITY_STATUSES
        )
        used_any = Counter(
            when.replace(tzinfo=UTC).astimezone(days[0].tzinfo).date()
            for _kind, status, when, _ in rows
            if status in _CAPACITY_STATUSES
        )
        remaining = min(limit, max(0, budget - sum(used.values())))
        per_day = 1 if is_editorial else getattr(medium, f"{post_type}s_per_day", None)
        slots = []
        while len(slots) < remaining:
            previous_total = len(slots)
            for day in days:
                day_key = day.date()
                if is_editorial:
                    if used_any[day_key] >= 1:
                        continue
                    offset = 0
                    used_any[day_key] += 1
                    used[day_key] += 1
                else:
                    offset = used[day_key]
                    if per_day is not None and offset >= per_day:
                        continue
                    used[day_key] += 1
                slots.append((day, offset))
                if len(slots) == remaining:
                    break
            if len(slots) == previous_total:
                break
        return slots

    def planned_medium_times(
        self,
        medium_id: int,
        post_type: str,
        start: datetime,
        end: datetime,
    ) -> list[datetime]:
        rows = self._mediums().repo.reservations_for_window(
            medium_id,
            start,
            end + timedelta(microseconds=1),
        )
        return [
            when
            for kind, status, when, _ in rows
            if kind == post_type and status in _CAPACITY_STATUSES
        ]

    @staticmethod
    def _next_unoccupied_publish_time(
        base: datetime,
        *,
        start: datetime,
        end: datetime,
        occupied: set[datetime],
    ) -> datetime:
        candidate = base.replace(second=0, microsecond=0)
        if candidate < start:
            candidate = start.replace(second=0, microsecond=0)
            if candidate < start:
                candidate += timedelta(minutes=1)
        for step in (timedelta(minutes=45), timedelta(minutes=15), timedelta(minutes=1)):
            probe = candidate
            while probe <= end:
                if probe not in occupied:
                    return probe
                probe += step
        return candidate

    def planner_occupied_times(self, start: datetime, end: datetime) -> set[datetime]:
        """Collect all active/scheduled publish times in [start, end] across Editorial Planner."""
        taken: set[datetime] = set()
        db = self._session()
        if isinstance(db, Session):
            effective_res_at = case(
                (MediumReservation.status == "published", MediumReservation.published_at),
                else_=MediumReservation.scheduled_at,
            )
            res_times = db.scalars(
                select(effective_res_at).where(
                    MediumReservation.status.in_(tuple(_CAPACITY_STATUSES)),
                    effective_res_at >= start,
                    effective_res_at <= end,
                )
            )
            topic_times = db.scalars(
                select(EditorialTopic.target_publish_at).where(
                    EditorialTopic.status != "archived",
                    EditorialTopic.target_publish_at.is_not(None),
                    EditorialTopic.target_publish_at >= start,
                    EditorialTopic.target_publish_at <= end,
                )
            )
            social_effective = func.coalesce(
                SocialPost.published_at, SocialPost.scheduled_for, SocialPost.created_at
            )
            social_times = db.scalars(
                select(social_effective).where(
                    SocialPost.status != "archived",
                    SocialPost.publishing_status != "archived",
                    social_effective >= start,
                    social_effective <= end,
                )
            )
            for row_dt in [*res_times, *topic_times, *social_times]:
                if row_dt is not None:
                    taken.add(row_dt.replace(second=0, microsecond=0))
        return taken

    @staticmethod
    def _weekly_post_budget(
        medium: MediumResponse,
        post_type: str,
        day_count: int,
        *,
        default_when_unset: int = 2,
    ) -> int:
        prefix = "backlink_posts" if post_type == "backlink_post" else "random_posts"
        per_day = getattr(medium, f"{prefix}_per_day", None)
        per_week = getattr(medium, f"{prefix}_per_week", None)
        per_month = getattr(medium, f"{prefix}_per_month", None)
        if any(value == 0 for value in (per_day, per_week, per_month)):
            return 0
        caps: list[int] = []
        if per_day is not None:
            caps.append(per_day * max(1, day_count))
        if per_week is not None:
            caps.append(per_week * max(1, (day_count + 6) // 7))
        if per_month is not None:
            caps.append(min(per_month, max(1, (day_count * per_month + 27) // 28)))
        if caps:
            return min(caps)
        return min(max(1, day_count), default_when_unset)

    @staticmethod
    def _normalize_platform_key(key: str | None) -> str:
        raw = (key or "").strip().lower()
        return {
            "wordpress_com": "wordpress",
            "wp": "wordpress",
            "custom_social": "custom",
            "x": "twitter",
            "x_twitter": "twitter",
            "telegra.ph": "telegraph",
            "blogspot": "blogger",
        }.get(raw, raw)

    @staticmethod
    def _normalize_target_url(url: str | None) -> str | None:
        raw = (url or "").strip()
        if not raw:
            return None
        try:
            parts = urlsplit(raw)
        except ValueError:
            return raw.rstrip("/").lower() or None
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            return raw.rstrip("/").lower() or None
        path = parts.path.rstrip("/") or "/"
        kept_query = sorted(
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if not k.lower().startswith("utm_")
        )
        base = f"{parts.scheme.lower()}://{parts.netloc.lower()}{path}"
        return f"{base}?{urlencode(kept_query)}" if kept_query else base

    @classmethod
    def _mark_target_used(
        cls,
        used_by_platform: dict[str, tuple[set[int], set[str]]],
        platform_key: str | None,
        content_id: int | None,
        *urls: str | None,
    ) -> None:
        fam = cls._normalize_platform_key(platform_key)
        if not fam:
            return
        ids, url_set = used_by_platform.setdefault(fam, (set(), set()))
        if content_id is not None:
            ids.add(int(content_id))
        for raw_url in urls:
            norm = cls._normalize_target_url(raw_url)
            if norm:
                url_set.add(norm)

    @classmethod
    def _is_target_used_on_platform(
        cls,
        used_by_platform: dict[str, tuple[set[int], set[str]]],
        platform_key: str | None,
        content_id: int | None,
        *urls: str | None,
    ) -> bool:
        fam = cls._normalize_platform_key(platform_key)
        entry = used_by_platform.get(fam)
        if not entry:
            return False
        ids, url_set = entry
        if content_id is not None and int(content_id) in ids:
            return True
        for raw_url in urls:
            norm = cls._normalize_target_url(raw_url)
            if norm and norm in url_set:
                return True
        return False

    def _used_backlink_targets_by_platform(
        self, website_id: int
    ) -> dict[str, tuple[set[int], set[str]]]:
        """Collect all pages already backlinked/mentioned per canonical platform family."""
        used: dict[str, tuple[set[int], set[str]]] = {}
        db = self._session()
        if not isinstance(db, Session):
            for topic in self.editorial_repo.list_topics(website_id, limit=1000):
                if topic.status in {"archived", "rejected"}:
                    continue
                is_bl = topic.post_type == "backlink_post" or bool(
                    topic.target_url or topic.target_content_id
                )
                if not is_bl:
                    continue
                plat_key = topic.target_platform
                if topic.medium_id and self.medium_service is not None:
                    with suppress(Exception):
                        plat_key = self._mediums().get_medium(topic.medium_id).platform_key
                self._mark_target_used(used, plat_key, topic.target_content_id, topic.target_url)
            return used

        # 1. Active/planned/published Editorial Topics across any medium on the same platform
        topic_rows = db.execute(
            select(
                EditorialTopic.target_content_id,
                EditorialTopic.target_url,
                EditorialTopic.target_platform,
                MediumPlatform.key,
            )
            .outerjoin(Medium, Medium.id == EditorialTopic.medium_id)
            .outerjoin(MediumPlatform, MediumPlatform.id == Medium.platform_id)
            .where(
                EditorialTopic.website_id == website_id,
                EditorialTopic.status.notin_(("archived", "rejected")),
                or_(
                    EditorialTopic.post_type == "backlink_post",
                    EditorialTopic.target_content_id.is_not(None),
                    EditorialTopic.target_url.is_not(None),
                ),
            )
        ).all()
        for content_id, target_url, target_plat, medium_plat_key in topic_rows:
            self._mark_target_used(
                used, medium_plat_key or target_plat, content_id, target_url
            )

        # 2. Published/draft Editorial Article links
        art_link_rows = db.execute(
            select(
                EditorialArticleLink.target_website_content_id,
                EditorialArticleLink.target_url,
                ArticlePublicationRecord.platform,
                MediumPlatform.key,
            )
            .join(EditorialArticle, EditorialArticle.id == EditorialArticleLink.article_id)
            .join(
                ArticlePublicationRecord,
                ArticlePublicationRecord.article_id == EditorialArticle.id,
            )
            .outerjoin(Medium, Medium.id == ArticlePublicationRecord.medium_id)
            .outerjoin(MediumPlatform, MediumPlatform.id == Medium.platform_id)
            .where(
                EditorialArticle.website_id == website_id,
                ArticlePublicationRecord.status.in_(("published", "draft")),
                or_(
                    EditorialArticleLink.target_website_content_id.is_not(None),
                    EditorialArticleLink.target_url.is_not(None),
                ),
            )
        ).all()
        for content_id, target_url, pub_plat, medium_plat_key in art_link_rows:
            self._mark_target_used(used, medium_plat_key or pub_plat, content_id, target_url)

        # 3. Social Posts across any profile/medium on the same platform (e.g. any Facebook)
        social_rows = db.execute(
            select(
                SocialPost.website_content_id,
                SocialPost.source_url,
                SocialPost.target_url_with_utm,
                Platform.platform_key,
                MediumPlatform.key,
            )
            .join(SocialProfile, SocialProfile.id == SocialPost.social_profile_id)
            .join(Platform, Platform.id == SocialPost.platform_id)
            .outerjoin(Medium, Medium.id == SocialProfile.medium_id)
            .outerjoin(MediumPlatform, MediumPlatform.id == Medium.platform_id)
            .where(
                SocialPost.website_id == website_id,
                SocialPost.status.notin_(("archived", "rejected")),
                SocialPost.publishing_status != "archived",
                or_(
                    SocialPost.website_content_id.is_not(None),
                    SocialPost.source_url.is_not(None),
                    SocialPost.target_url_with_utm.is_not(None),
                ),
            )
        ).all()
        for content_id, src_url, utm_url, social_plat_key, medium_plat_key in social_rows:
            self._mark_target_used(
                used, medium_plat_key or social_plat_key, content_id, src_url, utm_url
            )

        # 4. Manual medium backlink reservations & tasks
        manual_rows = db.execute(
            select(MediumManualTask.target_url, MediumPlatform.key)
            .join(MediumReservation, MediumReservation.id == MediumManualTask.reservation_id)
            .join(Medium, Medium.id == MediumReservation.medium_id)
            .join(MediumPlatform, MediumPlatform.id == Medium.platform_id)
            .where(
                MediumReservation.website_id == website_id,
                MediumReservation.post_type == "backlink_post",
                MediumReservation.status.in_(tuple(_CAPACITY_STATUSES)),
            )
        ).all()
        for target_url, medium_plat_key in manual_rows:
            self._mark_target_used(used, medium_plat_key, None, target_url)

        # 5. Backlink Bank records synced or manually recorded
        bank_rows = db.execute(
            select(
                BacklinkRecord.target_content_id,
                BacklinkRecord.destination_url,
                BacklinkRecord.platform_key,
            ).where(BacklinkRecord.root_website_id == website_id)
        ).all()
        for content_id, dest_url, plat_key in bank_rows:
            self._mark_target_used(used, plat_key, content_id, dest_url)

        return used

    def _editorial_medium_backlink_count(self, website_id: int, medium_id: int) -> int:
        """Count existing non-archived/non-rejected backlinks for a website on an editorial medium.

        Combines active/planned/scheduled/published editorial backlink topics and any extra
        Backlink Bank records linked to the same `(website_id, medium_id)` without double-counting.
        """
        db = self._session()
        if not isinstance(db, Session):
            count = 0
            for topic in self.editorial_repo.list_topics(website_id, limit=1000):
                if getattr(topic, "medium_id", None) != medium_id:
                    continue
                if getattr(topic, "status", None) in {"archived", "rejected"}:
                    continue
                is_bl = getattr(topic, "post_type", None) == "backlink_post" or bool(
                    getattr(topic, "target_content_id", None)
                    or getattr(topic, "target_url", None)
                )
                if is_bl:
                    count += 1
            return count

        topic_rows = db.execute(
            select(EditorialTopic.id, EditorialTopic.reservation_id).where(
                EditorialTopic.website_id == website_id,
                EditorialTopic.medium_id == medium_id,
                EditorialTopic.status.notin_(("archived", "rejected")),
                or_(
                    EditorialTopic.post_type == "backlink_post",
                    EditorialTopic.target_content_id.is_not(None),
                    EditorialTopic.target_url.is_not(None),
                ),
            )
        ).all()
        topic_ids = {int(tid) for tid, _ in topic_rows}
        reservation_ids = {int(rid) for _, rid in topic_rows if rid is not None}

        article_pub_ids: set[int] = set()
        if topic_ids:
            article_pub_ids = {
                int(pid)
                for pid in db.scalars(
                    select(ArticlePublicationRecord.id)
                    .join(
                        EditorialArticle,
                        EditorialArticle.id == ArticlePublicationRecord.article_id,
                    )
                    .where(EditorialArticle.topic_id.in_(topic_ids))
                ).all()
            }

        extra_bank_records = 0
        bank_rows = db.execute(
            select(
                BacklinkRecord.id,
                BacklinkRecord.medium_reservation_id,
                BacklinkRecord.article_publication_record_id,
            ).where(
                BacklinkRecord.root_website_id == website_id,
                BacklinkRecord.medium_id == medium_id,
            )
        ).all()
        for _rec_id, rec_res_id, rec_art_pub_id in bank_rows:
            if rec_res_id is not None and int(rec_res_id) in reservation_ids:
                continue
            if rec_art_pub_id is not None and int(rec_art_pub_id) in article_pub_ids:
                continue
            extra_bank_records += 1

        return len(topic_ids) + extra_bank_records

    def _used_editorial_medium_keyphrases(self, website_id: int, medium_id: int) -> set[str]:
        used_phrases: set[str] = set()
        for topic in self.editorial_repo.list_topics(website_id, limit=1000):
            if getattr(topic, "medium_id", None) != medium_id:
                continue
            if getattr(topic, "status", None) in {"archived", "rejected"}:
                continue
            kp = str(getattr(topic, "focus_keyphrase", "") or "").strip()
            if kp:
                used_phrases.add(normalize_keyword(kp))
        return used_phrases

    @staticmethod
    def _is_homepage_content(content: Any) -> bool:
        if (getattr(content, "content_type", None) or "").strip().lower() == "homepage":
            return True
        for raw_url in (
            getattr(content, "canonical_url", None),
            getattr(content, "url", None),
        ):
            raw = (raw_url or "").strip()
            if not raw:
                continue
            try:
                parts = urlsplit(raw)
            except ValueError:
                continue
            if parts.scheme in {"http", "https"} and parts.netloc:
                path = (parts.path or "/").strip()
                if path in {"", "/"} and not parts.query:
                    return True
        return False

    def _approved_backlink_entries(self, website_id: int) -> list[tuple[Any, Any, Any]]:
        entries, _ = self.keyword_repo.list_approved_keyword_entries(
            website_id=website_id,
            approved_only=True,
            exclude_backlink_excluded=True,
            page=1,
            page_size=100,
        )
        eligible = [
            (content, mapping, approval)
            for content, mapping, approval in entries
            if approval
            and not getattr(approval, "exclude_from_backlinks", False)
            and approval.submitted_content_hash == content.content_hash
            and mapping.focus_keyphrase
        ]
        # Prioritize the website homepage first before inner pages for backlinks.
        eligible.sort(key=lambda entry: 0 if self._is_homepage_content(entry[0]) else 1)
        return eligible

    def _providers_for(self, function: str) -> list[dict[str, Any]]:
        selected = assigned_provider(self._ai_repository(), function)
        if selected is None:
            return self._localai_providers()
        config = chat_config(self.settings, selected)
        key = (normalize_localai_base_url(config["base_url"]), config["model_name"])
        if key in getattr(self, "_dead_localai_keys", set()):
            return []
        return [config]

    def _localai_providers(self) -> list[dict[str, Any]]:
        ai_repo = self._ai_repository()
        configs: list[dict[str, Any]] = []
        seen_urls: set[tuple[str, str]] = set()
        dead_keys: set[tuple[str, str]] = getattr(self, "_dead_localai_keys", set())
        if ai_repo is not None:
            from app.core.security import decrypt_secret

            providers = sorted(
                (
                    item
                    for item in ai_repo.list_providers()
                    if item.provider_type in {"openrouter", "localai"}
                    and item.is_active
                    and item.generation_enabled
                ),
                key=lambda item: (
                    0 if item.provider_type == "openrouter" else 1,
                    not getattr(item, "is_default", False),
                    getattr(item, "last_test_status", None) != "connected",
                    item.id,
                ),
            )
            enc_key = getattr(self.settings, "app_encryption_key", "")
            for provider in providers:
                default_url = (
                    getattr(self.settings, "openrouter_base_url", "https://openrouter.ai/api/v1")
                    if provider.provider_type == "openrouter"
                    else getattr(self.settings, "localai_base_url", "http://localai:8080/v1")
                )
                base_url = provider.base_url or default_url
                model_name = provider.selected_model or "localai"
                key = (normalize_localai_base_url(base_url), model_name)
                if key in dead_keys or key in seen_urls:
                    continue
                api_key = ""
                if provider.encrypted_api_key and enc_key:
                    api_key = decrypt_secret(provider.encrypted_api_key, enc_key)
                elif provider.provider_type == "openrouter":
                    api_key = (getattr(self.settings, "openrouter_api_key", "") or "").strip()
                max_tok = max(
                    1800, min(int(getattr(provider, "max_output_tokens", 1800) or 1800), 3000)
                )
                configs.append(
                    {
                        "provider_id": provider.id,
                        "base_url": base_url,
                        "api_key": api_key,
                        "model_name": model_name,
                        "timeout_seconds": provider.request_timeout_seconds,
                        "max_output_tokens": max_tok,
                    }
                )
                seen_urls.add(key)
        if (
            getattr(self.settings, "openrouter_enabled", False)
            and (getattr(self.settings, "openrouter_api_key", "") or "").strip()
            and (getattr(self.settings, "openrouter_model", "") or "").strip()
        ):
            base_url = getattr(
                self.settings, "openrouter_base_url", "https://openrouter.ai/api/v1"
            )
            model_name = self.settings.openrouter_model.strip()
            key = (normalize_localai_base_url(base_url), model_name)
            if key not in seen_urls and key not in dead_keys:
                configs.append(
                    {
                        "provider_id": None,
                        "base_url": base_url,
                        "api_key": self.settings.openrouter_api_key.strip(),
                        "model_name": model_name,
                        "timeout_seconds": self.settings.openrouter_timeout_seconds,
                        "max_output_tokens": 1800,
                    }
                )
                seen_urls.add(key)
        if getattr(self.settings, "localai_enabled", False) and getattr(
            self.settings, "localai_model", ""
        ):
            base_url = getattr(self.settings, "localai_base_url", "http://localai:8080/v1")
            model_name = self.settings.localai_model
            key = (normalize_localai_base_url(base_url), model_name)
            if key not in seen_urls and key not in dead_keys:
                configs.append(
                    {
                        "provider_id": None,
                        "base_url": base_url,
                        "api_key": getattr(self.settings, "localai_api_key", ""),
                        "model_name": model_name,
                        "timeout_seconds": self.settings.localai_timeout_seconds,
                        "max_output_tokens": 1500,
                    }
                )
        return configs

    def _call_localai_topics(
        self,
        *,
        system_instruction: str,
        user_prompt: str,
        max_output_tokens: int = 1500,
        temperature: float = 0.65,
        json_schema: dict[str, Any] | None = None,
        website_id: int | None = None,
        task_type: str = "editorial_topic_suggestion",
    ) -> tuple[list[LocalAiTopicSuggestion], str | None]:
        client = LocalAiProvider()
        banned_words = banned_words_for_repository(self.editorial_repo)
        system_instruction += banned_prompt(banned_words.phrases)
        dead_keys: set[tuple[str, str]] | None = getattr(self, "_dead_localai_keys", None)
        ai_repo = self._ai_repository()
        enc_key = getattr(self.settings, "app_encryption_key", "")
        for cfg in self._providers_for(task_type):
            started = time.monotonic()
            log_session = start_ai_prompt_log(
                ai_repo=ai_repo,
                encryption_key=enc_key,
                task_type=task_type,
                model_name=cfg["model_name"],
                ai_provider_id=cfg.get("provider_id"),
                website_id=website_id,
                system_instruction=system_instruction,
                user_prompt=user_prompt,
                api_key=str(cfg.get("api_key") or ""),
                initial_message=f"Started {task_type.replace('_', ' ')} using {cfg['model_name']}.",
            )
            log_session.step(
                "request_sent",
                f"Sending prompt to {cfg['model_name']} (timeout {cfg['timeout_seconds']}s).",
                detail=f"Endpoint: {cfg['base_url']}",
            )
            items = client.generate_topics(
                base_url=cfg["base_url"],
                api_key=cfg["api_key"],
                model_name=cfg["model_name"],
                system_instruction=system_instruction,
                user_prompt=user_prompt,
                temperature=temperature,
                max_output_tokens=max(max_output_tokens, cfg.get("max_output_tokens", 1500)),
                timeout_seconds=cfg["timeout_seconds"],
                json_schema=json_schema,
            )
            last_res = getattr(client, "last_result", None)
            last_err = getattr(client, "last_error", None)
            elapsed_ms = (
                last_res.latency_ms
                if last_res is not None
                else int((time.monotonic() - started) * 1000)
            )
            if items:
                response_text = (
                    last_res.raw_text
                    if last_res is not None
                    else json.dumps(
                        [item.model_dump() for item in items], ensure_ascii=False
                    )
                )
                log_session.finish(
                    status="succeeded",
                    model_name=(last_res.model_name if last_res is not None else cfg["model_name"]),
                    response_text=response_text,
                    provider_result=last_res,
                    latency_ms=elapsed_ms,
                    final_detail=f"Generated {len(items)} item(s)",
                )
                return items, cfg["model_name"]
            log_session.finish(
                status=(
                    classify_ai_log_status(last_err)
                    if last_err is not None
                    else "invalid_response"
                ),
                model_name=(last_res.model_name if last_res is not None else cfg["model_name"]),
                response_text=(last_res.raw_text if last_res is not None else None),
                provider_result=last_res,
                latency_ms=elapsed_ms,
                error_code=None if last_err is not None else "LOCALAI_EMPTY_TOPICS",
                error_message=(
                    None if last_err is not None else "LocalAI returned no valid topic items."
                ),
                exception=last_err,
            )
            if dead_keys is not None:
                dead_keys.add((normalize_localai_base_url(cfg["base_url"]), cfg["model_name"]))
        return [], None

    def _suggest_localai_plan_candidates(
        self,
        site: Any,
        settings: dict[str, Any],
        *,
        needed: int,
        existing_terms: set[str],
        restricted: set[str],
    ) -> tuple[list[LocalAiTopicSuggestion], str | None]:
        if needed <= 0:
            return [], None
        seeds = [
            *(getattr(site, "planned_keyword_bank", None) or []),
            *(getattr(site, "target_keywords", None) or []),
            *(getattr(site, "keyword_bank", None) or []),
            *(settings.get("content_categories") or []),
        ]
        seed_hint = ", ".join(str(item) for item in seeds[:8]) or getattr(site, "domain", "")
        avoid = ", ".join(sorted(existing_terms)[:12]) or "none"
        blocked = ", ".join(sorted(restricted)[:10]) or "none"
        sys_inst = (
            "Suggest distinct, practical SEO editorial article topics tailored to the website. "
            'Return JSON object {"topics": [{"title": "...", "focus_keyphrase": "...", '
            '"secondary_keywords": ["..."], "content_category": "...", "angle": "..."}]}.'
        )
        user_prompt = (
            f"Brand: {getattr(site, 'brand_name', '') or getattr(site, 'name', '')} "
            f"({getattr(site, 'domain', '')}). "
            f"Description: {getattr(site, 'brand_description', None) or 'N/A'}. "
            f"Audience: {settings.get('target_audience') or 'general readers'}. "
            f"Tone: {settings.get('writing_tone') or 'informative'}. "
            f"Topics/Keywords: {seed_hint}. "
            f"Avoid repeating: {avoid}. Restricted terms: {blocked}. "
            f"Generate {min(needed, 10)} distinct topics."
        )
        return self._call_localai_topics(
            system_instruction=sys_inst,
            user_prompt=user_prompt,
            max_output_tokens=1024,
            website_id=getattr(site, "id", None),
            task_type="editorial_topic_suggestion",
        )

    def _localai_backlink_copies(
        self,
        site: Any,
        medium: MediumResponse,
        targets: list[tuple[Any, Any, Any]],
        *,
        suggested_keyphrases: list[str] | None = None,
    ) -> dict[int, LocalAiTopicSuggestion]:
        if not targets:
            return {}
        is_editorial = getattr(medium, "category", "editorial") == "editorial"
        schema = (
            EDITORIAL_BACKLINK_COPIES_JSON_SCHEMA if is_editorial else BACKLINK_COPIES_JSON_SCHEMA
        )
        results: dict[int, LocalAiTopicSuggestion] = {}
        chunk_size = 3
        for start_idx in range(0, min(len(targets), 9), chunk_size):
            chunk = targets[start_idx : start_idx + chunk_size]
            chunk_kps = (
                suggested_keyphrases[start_idx : start_idx + chunk_size]
                if suggested_keyphrases
                else None
            )
            sys_inst, user_prompt = build_backlink_localai_prompts(
                site,
                medium,
                chunk,
                offset=start_idx,
                suggested_keyphrases=chunk_kps,
            )
            items, _ = self._call_localai_topics(
                system_instruction=sys_inst,
                user_prompt=user_prompt,
                max_output_tokens=1500,
                temperature=0.65,
                json_schema=schema,
                website_id=getattr(site, "id", None),
                task_type="editorial_backlink_copy",
            )
            for offset_idx, item in enumerate(items[: len(chunk)]):
                if item.title or item.caption:
                    results[start_idx + offset_idx] = item
        return results

    def _request_localai_random_ideas(
        self,
        site: Any | None,
        medium: MediumResponse,
        count: int,
        *,
        source_titles: list[str] | None = None,
        sources: list[Any] | None = None,
        source_items: list[Any] | None = None,
        seed_offset: int = 0,
    ) -> list[dict[str, Any]]:
        if count <= 0:
            return []
        instructions = (medium.ai_instructions or medium.notes or "").strip()
        source_map = {src.id: src for src in (sources or [])}
        entries: list[Any] = []
        is_items = False
        if source_items:
            entries = list(source_items[:count])
            is_items = True
        elif sources:
            entries = [sources[idx % len(sources)] for idx in range(count)]
        elif source_titles:
            entries = [
                type("_TitleRef", (), {"title": title, "source_id": 0, "source_url": ""})()
                for title in source_titles[:count]
            ]
            is_items = True
        if not entries:
            return []

        banned_suffix = banned_prompt(banned_words_for_repository(self.editorial_repo).phrases)
        client = LocalAiProvider()
        ai_repo = self._ai_repository()
        enc_key = getattr(self.settings, "app_encryption_key", "")
        site_id = getattr(site, "id", None)
        dead_keys: set[tuple[str, str]] | None = getattr(self, "_dead_localai_keys", None)
        collected: list[dict[str, Any]] = []
        chunk_size = 3
        for chunk_start in range(0, len(entries), chunk_size):
            providers = self._providers_for("editorial_random_ideas")
            if not providers:
                break
            chunk = entries[chunk_start : chunk_start + chunk_size]
            sys_inst, user_prompt = build_random_localai_prompts(
                medium,
                chunk,
                source_map=source_map,
                is_items=is_items,
                offset=seed_offset + chunk_start,
            )
            sys_inst += banned_suffix
            chunk_out: list[Any] = []
            for cfg in providers:
                started = time.monotonic()
                log_session = start_ai_prompt_log(
                    ai_repo=ai_repo,
                    encryption_key=enc_key,
                    task_type="editorial_random_ideas",
                    model_name=cfg["model_name"],
                    ai_provider_id=cfg.get("provider_id"),
                    website_id=site_id,
                    system_instruction=sys_inst,
                    user_prompt=user_prompt,
                    api_key=str(cfg.get("api_key") or ""),
                    initial_message=(
                        f"Started editorial random ideas generation using {cfg['model_name']}."
                    ),
                )
                log_session.step(
                    "request_sent",
                    f"Sending prompt to {cfg['model_name']} (timeout {cfg['timeout_seconds']}s).",
                    detail=f"Endpoint: {cfg['base_url']}",
                )
                chunk_out = client.generate_random_topics(
                    base_url=cfg["base_url"],
                    api_key=cfg["api_key"],
                    model_name=cfg["model_name"],
                    system_instruction=sys_inst,
                    user_prompt=user_prompt,
                    temperature=0.72,
                    max_output_tokens=cfg.get("max_output_tokens", 1500),
                    timeout_seconds=cfg["timeout_seconds"],
                    json_schema=RANDOM_TOPICS_JSON_SCHEMA,
                )
                last_res = getattr(client, "last_result", None)
                last_err = getattr(client, "last_error", None)
                elapsed_ms = (
                    last_res.latency_ms
                    if last_res is not None
                    else int((time.monotonic() - started) * 1000)
                )
                if chunk_out:
                    response_text = (
                        last_res.raw_text
                        if last_res is not None
                        else json.dumps(
                            [item.model_dump() for item in chunk_out], ensure_ascii=False
                        )
                    )
                    log_session.finish(
                        status="succeeded",
                        model_name=(
                            last_res.model_name if last_res is not None else cfg["model_name"]
                        ),
                        response_text=response_text,
                        provider_result=last_res,
                        latency_ms=elapsed_ms,
                        final_detail=f"Generated {len(chunk_out)} idea(s)",
                    )
                    break
                log_session.finish(
                    status=(
                        classify_ai_log_status(last_err)
                        if last_err is not None
                        else "invalid_response"
                    ),
                    model_name=(
                        last_res.model_name if last_res is not None else cfg["model_name"]
                    ),
                    response_text=(last_res.raw_text if last_res is not None else None),
                    provider_result=last_res,
                    latency_ms=elapsed_ms,
                    error_code=None if last_err is not None else "LOCALAI_EMPTY_TOPICS",
                    error_message=(
                        None
                        if last_err is not None
                        else "LocalAI returned no valid random post ideas."
                    ),
                    exception=last_err,
                )
                if dead_keys is not None:
                    dead_keys.add((normalize_localai_base_url(cfg["base_url"]), cfg["model_name"]))
            for j in range(len(chunk)):
                if j < len(chunk_out):
                    item = chunk_out[j]
                    collected.append(
                        {
                            "title": item.title or item.caption[:120],
                            "caption": item.caption or item.title,
                            "angle": item.angle or (instructions or "Content source feature"),
                            "hashtags": list(getattr(item, "hashtags", None) or []),
                            "source": "localai",
                        }
                    )
                else:
                    collected.append({})
        return collected

    @staticmethod
    def _content_source_random_ideas(
        sources: list[Any],
        medium: MediumResponse | None,
        count: int,
        *,
        offset: int = 0,
    ) -> list[dict[str, str]]:
        if not sources or count <= 0:
            return []
        instructions = ((medium.ai_instructions or medium.notes or "") if medium else "").strip()
        templates = [
            (
                "What's everyone watching on {name} this week?",
                "Fans have been keeping a close eye on {name} lately — there is always a fresh "
                "storyline or matchup worth breaking down.\n\n"
                "What has been the biggest highlight on your radar so far? Drop your take in the "
                "comments!",
            ),
            (
                "Community check-in: latest buzz from {name}",
                "Time for a quick community check-in! If you have been following {name} recently, "
                "you know there is no shortage of talking points right now.\n\n"
                "Which story or moment caught your attention most? Let's hear it below!",
            ),
            (
                "Catching up on {name}: what caught your eye?",
                "Just catching up on the latest updates around {name}, and there is plenty to "
                "talk about with fellow fans.\n\n"
                "Anything you are especially excited for next? Tell us in the comments!",
            ),
            (
                "Fan talk: biggest moments around {name}",
                "Whenever {name} drops new updates, the comments section always lights up fast.\n\n"
                "Are you keeping up every day, or waiting for the weekend highlights? Sound off "
                "below!",
            ),
            (
                "On our radar: fresh stories via {name}",
                "We have been following {name} closely this week to see what everyone is talking "
                "about.\n\n"
                "What is your favorite pick or prediction right now? Share it in the replies!",
            ),
        ]
        ideas: list[dict[str, str]] = []
        for idx in range(count):
            pos = offset + idx
            src = sources[idx % len(sources)]
            name = (getattr(src, "name", "") or "Content Source").strip()
            src_guide = (getattr(src, "instructions", None) or "").strip()
            title_tpl, caption_tpl = templates[pos % len(templates)]
            title = title_tpl.format(name=name)
            caption = caption_tpl.format(name=name)
            ideas.append(
                {
                    "title": title[:240],
                    "caption": caption[:2000],
                    "angle": src_guide or instructions or f"{name} community coverage",
                    "source": "content_source",
                }
            )
        return ideas

    def _gather_random_candidates(
        self,
        website_id: int,
        site: Any,
        medium: MediumResponse,
        count: int,
        settings: dict[str, Any],
        *,
        week_tag: str,
        seed_offset: int = 0,
        exclude_item_ids: set[int] | None = None,
        site_ids: list[int] | None = None,
        publication_at: datetime | None = None,
        used_item_ids: set[int] | None = None,
        assigned_sources: list[Any] | None = None,
    ) -> list[dict[str, Any]]:
        sources = (
            assigned_sources if assigned_sources is not None
            else self.editorial_repo.medium_sources(website_id, medium.id)
        )
        if publication_at is None:
            sources = [s for s in sources if s.source_type != "sports_schedule"]
        if not sources:
            return []
        sources_by_id = {source.id: source for source in sources}
        sports = [s for s in sources if s.source_type == "sports_schedule"]
        raw_items = self.editorial_repo.available_source_items(
            list(sources_by_id),
            medium.id,
            utc_now_naive() - timedelta(days=30),
            **({"publication_at": publication_at} if sports else {}),
        )
        if used_item_ids:
            raw_items = [item for item in raw_items if item.id not in used_item_ids]
        preferred_used = exclude_item_ids or set()
        fresh_items = [item for item in raw_items if item.id not in preferred_used]
        reusable_items = [item for item in raw_items if item.id in preferred_used]
        # The scheduled query already orders fixtures by kickoff across all leagues.
        if sports:
            items = fresh_items + reusable_items
        else:
            items = interleave_source_items(fresh_items, sources_by_id, seed_offset=seed_offset)
            if len(items) < count and reusable_items:
                items.extend(
                    interleave_source_items(
                        reusable_items,
                        sources_by_id,
                        seed_offset=seed_offset + len(items),
                    )
                )
        check_site_ids = site_ids if site_ids is not None else [website_id]
        get_by_hash = getattr(self.editorial_repo, "get_topic_by_hash", None)
        if medium.category == "editorial" and callable(get_by_hash):
            def unused(item: Any) -> bool:
                key = self._medium_topic_key(medium.id, "random_post", str(item.id))
                return not any(get_by_hash(sid, key) for sid in check_site_ids)

            items = list(islice(filter(unused, items), count))
        candidates: list[dict[str, Any]] = []
        source_items = items[:count]
        source_ai_ideas = (
            self._request_localai_random_ideas(
                None,
                medium,
                len(source_items),
                sources=sources,
                source_items=source_items,
                seed_offset=seed_offset,
            )
            if source_items
            else []
        )
        for idx, item in enumerate(items[:count]):
            raw_ai = source_ai_ideas[idx] if idx < len(source_ai_ideas) else None
            ai_match = raw_ai if raw_ai and (raw_ai.get("title") or raw_ai.get("caption")) else None
            src = sources_by_id[item.source_id]
            fallback = natural_item_fallback(item, src, medium, index=seed_offset + idx)
            chosen_title = (ai_match["title"] if ai_match else fallback["title"])[:500]
            chosen_caption = (ai_match["caption"] if ai_match else fallback["caption"])[:2000]
            chosen_tags = (
                ai_match.get("hashtags")
                if ai_match and ai_match.get("hashtags") else fallback["hashtags"]
            )
            chosen_angle = ai_match["angle"] if ai_match else fallback["angle"]
            gen_source = "localai" if ai_match else fallback["source"]
            match_details = {}
            if src.source_type == "sports_schedule":
                match_details = {"match_content_hash": item.content_hash}
            candidates.append(
                {
                    "title": chosen_title,
                    "caption": chosen_caption,
                    "hashtags": chosen_tags,
                    "focus_keyphrase": "",
                    "secondary_keywords_json": [],
                    "content_source_id": item.source_id,
                    "source_item_id": item.id,
                    "topic_hash": self._medium_topic_key(medium.id, "random_post", str(item.id)),
                    "brief_json": {
                        **match_details,
                        "evidence_url": item.source_url,
                        "source_item_title": item.title[:300],
                        "source_mode": "share_original"
                        if ("share_original" in src.usage_modes)
                        else "reference",
                        "content_source_name": src.name,
                        "generation_source": gen_source,
                        "angle": chosen_angle,
                    },
                }
            )
        shortfall = max(0, count - len(candidates))
        if shortfall and sports and publication_at is not None:
            src = sports[0]
            candidates.append({
                "title": "Awaiting Source Update",
                "caption": "",
                "focus_keyphrase": "",
                "secondary_keywords_json": [],
                "content_source_id": src.id,
                "source_item_id": None,
                "status": "awaiting_source_update",
                "topic_hash": self._medium_topic_key(
                    medium.id, "random_post", f"awaiting:{src.id}:{publication_at.isoformat()}"
                ),
                "brief_json": {"content_source_name": src.name},
            })
        elif shortfall > 0:
            selected_sources = [
                sources[(seed_offset + idx) % len(sources)] for idx in range(shortfall)
            ]
            ai_ideas = [
                idea
                for idea in self._request_localai_random_ideas(
                    None,
                    medium,
                    shortfall,
                    sources=selected_sources,
                    seed_offset=seed_offset + len(candidates),
                )
                if idea and (idea.get("title") or idea.get("caption"))
            ]
            if len(ai_ideas) < shortfall:
                ai_ideas.extend(
                    self._content_source_random_ideas(
                        selected_sources[len(ai_ideas) :],
                        medium,
                        shortfall - len(ai_ideas),
                        offset=seed_offset + len(ai_ideas),
                    )
                )
            used_shortfall_hashes: set[str] = set()
            for idx, idea in enumerate(ai_ideas):
                src = selected_sources[idx % len(selected_sources)]
                suffix = seed_offset + idx
                while True:
                    cand_hash = self._medium_topic_key(
                        medium.id,
                        "random_post",
                        f"src:{src.id}:{week_tag}:{suffix}",
                    )
                    if cand_hash not in used_shortfall_hashes and (
                        medium.category != "editorial"
                        or not callable(get_by_hash)
                        or not any(get_by_hash(sid, cand_hash) for sid in check_site_ids)
                    ):
                        used_shortfall_hashes.add(cand_hash)
                        break
                    suffix += 1
                candidates.append(
                    {
                        "title": idea["title"][:500],
                        "caption": idea["caption"],
                        "hashtags": list(idea.get("hashtags") or []),
                        "focus_keyphrase": "",
                        "secondary_keywords_json": [],
                        "content_source_id": src.id,
                        "source_item_id": None,
                        "topic_hash": cand_hash,
                        "brief_json": {
                            "evidence_url": src.source_url,
                            "content_source_name": src.name,
                            "source_instructions": src.instructions or "",
                            "source_mode": "reference",
                            "generation_source": idea["source"],
                            "angle": idea["angle"],
                        },
                    }
                )
        return candidates

    @staticmethod
    def _candidate_reference(candidate: dict[str, Any]) -> dict[str, Any] | None:
        digest = (candidate.get("brief_json") or {}).get("match_content_hash")
        if not digest and candidate.get("status") != "awaiting_source_update":
            return None
        return {
            "source_item_id": candidate["source_item_id"],
            "source_id": candidate["content_source_id"],
            "content_hash": digest,
        }

    def _random_slot_queue(
        self,
        site: Any,
        medium: MediumResponse,
        scheduled: datetime,
        *,
        week_tag: str,
        seed_offset: int,
        count: int,
        queues: dict[int, list[dict[str, Any]]],
        used_ids: set[int],
        previous_ids: set[int] | None = None,
    ) -> list[dict[str, Any]]:
        # Reuse batched general ideas. A match must be selected for the specific slot,
        # before asking any model for a title or caption.
        if site.id not in queues:
            sources = self.editorial_repo.medium_sources(site.id, medium.id)
            needs_slot = any(src.source_type == "sports_schedule" for src in sources)
            candidates = self._gather_random_candidates(
                site.id, site, medium, 1 if needs_slot else count, {},
                week_tag=week_tag,
                seed_offset=seed_offset + len(used_ids),
                exclude_item_ids=previous_ids,
                publication_at=scheduled,
                used_item_ids=used_ids,
                assigned_sources=sources,
            )
            if needs_slot:
                return candidates
            queues[site.id] = candidates
        queue = queues[site.id]
        while queue and queue[0].get("source_item_id") in used_ids:
            queue.pop(0)
        return queue

    def _build_backlink_candidates(
        self,
        website_id: int,
        site: Any,
        medium: MediumResponse,
        *,
        limit: int = 20,
        used_by_platform: dict[str, tuple[set[int], set[str]]] | None = None,
    ) -> list[dict[str, Any]]:
        entries = self._approved_backlink_entries(website_id)
        used_map = (
            used_by_platform
            if used_by_platform is not None
            else self._used_backlink_targets_by_platform(website_id)
        )
        platform_key = self._normalize_platform_key(getattr(medium, "platform_key", None))
        unused: list[tuple[Any, Any, Any, str]] = []
        for content, mapping, approval in entries:
            if self._is_target_used_on_platform(
                used_map,
                platform_key,
                content.id,
                content.url,
                getattr(content, "canonical_url", None),
            ):
                continue
            th = self._medium_topic_key(medium.id, "backlink_post", str(content.id))
            if not self.editorial_repo.get_topic_by_hash(website_id, th):
                unused.append((content, mapping, approval, th))
                if len(unused) >= limit:
                    break
        is_editorial = getattr(medium, "category", "editorial") == "editorial"
        brand_label = resolve_brand_label(site)
        used_keyphrases = (
            self._used_editorial_medium_keyphrases(website_id, medium.id)
            if is_editorial
            else set()
        )
        fallback_plans: list[tuple[str, str, list[str]]] = []
        if is_editorial and unused:
            sim_used = set(used_keyphrases)
            for idx, (content, mapping, _approval, _th) in enumerate(unused):
                kp, fb_title, sec_kws = build_medium_brand_keyphrase_and_title(
                    site,
                    content,
                    used_keyphrases=sim_used,
                    page_focus_keyphrase=mapping.focus_keyphrase,
                    offset=len(sim_used) + idx,
                )
                sim_used.add(normalize_keyword(kp))
                fallback_plans.append((kp, fb_title, sec_kws))

        ai_copies = (
            self._localai_backlink_copies(
                site,
                medium,
                [(c, m, a) for c, m, a, _ in unused],
                suggested_keyphrases=(
                    [kp for kp, _, _ in fallback_plans] if fallback_plans else None
                ),
            )
            if unused
            else {}
        )
        candidates: list[dict[str, Any]] = []
        assigned_keyphrases = set(used_keyphrases)
        for idx, (content, mapping, _approval, th) in enumerate(unused):
            ai_item = ai_copies.get(idx)
            fields = self._backlink_fields(website_id, content.id)
            if ai_item and ai_item.angle:
                fields["brief_json"] = {**fields.get("brief_json", {}), "angle": ai_item.angle}
            if is_editorial:
                fb_kp, fb_title, fb_secondary = fallback_plans[idx]
                chosen_kp = resolve_medium_brand_keyphrase(
                    ai_item.focus_keyphrase if ai_item else None,
                    brand=brand_label,
                    fallback_keyphrase=fb_kp,
                    page_focus_keyphrase=mapping.focus_keyphrase,
                    used_keyphrases=assigned_keyphrases,
                )
                assigned_keyphrases.add(normalize_keyword(chosen_kp))
                fields["brief_json"] = {
                    **fields.get("brief_json", {}),
                    "target_page_focus_keyphrase": mapping.focus_keyphrase,
                    "medium_brand_keyphrase": chosen_kp,
                }
                fields["focus_keyphrase"] = chosen_kp
                fields["secondary_keywords_json"] = fb_secondary
                chosen_title = (
                    ai_item.title if ai_item and ai_item.title else fb_title
                )[:500]
            else:
                chosen_title = (
                    ai_item.title
                    if ai_item and ai_item.title
                    else f"Guide to {mapping.focus_keyphrase}"
                )[:500]
            candidates.append(
                {
                    **fields,
                    "title": chosen_title,
                    "topic_hash": th,
                }
            )
        return candidates

    def _generate_medium_plan(
        self,
        website_id: int,
        medium_id: int,
        post_type: str | None,
        plan_type: str,
        start: datetime,
        end: datetime,
        article_count: int | None,
        user_id: int | None,
    ) -> dict[str, Any]:
        if post_type not in {"backlink_post", "random_post"}:
            raise ValidationAppError("Choose backlink or random posts for this medium.")
        if end <= utc_now_naive() or end - start > timedelta(days=93):
            raise ValidationAppError("Use a plan within the next 93 days.")
        mediums = self._mediums()
        mediums.validate_assignment(medium_id, website_id, expected_category="editorial")
        medium = mediums.get_medium(medium_id)
        settings = self._settings_dict(website_id)
        default_key = "articles_per_month" if plan_type == "monthly" else "articles_per_week"
        slots = self.medium_plan_slots(
            medium,
            post_type,
            start,
            end,
            limit=article_count or 100,
            legacy_default=settings[default_key],
        )
        if not slots:
            raise ValidationAppError("No remaining medium slots in the requested period.")
        existing = self.planned_medium_times(medium_id, post_type, start, end)
        occupied = self.planner_occupied_times(start, end) | set(existing)

        site = self._website(website_id)
        zone = ZoneInfo("Asia/Manila")
        week_tag = start.replace(tzinfo=UTC).astimezone(zone).strftime("%Y-W%W")
        if post_type == "backlink_post":
            existing_backlinks = self._editorial_medium_backlink_count(website_id, medium_id)
            remaining_cap = max(
                0, MAX_EDITORIAL_BACKLINKS_PER_WEBSITE_MEDIUM - existing_backlinks
            )
            if remaining_cap <= 0:
                raise ConflictError(
                    f"This website already has {existing_backlinks} backlinks on "
                    f"{medium.account_name}. Maximum "
                    f"{MAX_EDITORIAL_BACKLINKS_PER_WEBSITE_MEDIUM} backlinks per website per "
                    "editorial medium."
                )
            slots = slots[:remaining_cap]
            candidates = self._build_backlink_candidates(
                website_id, site, medium, limit=remaining_cap
            )
        else:
            candidates = []

        begin = max(start, utc_now_naive())
        selected: list[dict[str, Any]] = []
        used_ids: set[int] = set()
        queues: dict[int, list[dict[str, Any]]] = {}
        queue = [
            item
            for item in candidates
            if not self.editorial_repo.get_topic_by_hash(website_id, item["topic_hash"])
        ]
        for day, offset in slots:
            scheduled = self._slot_utc_for_day(day, settings, offset, begin, end, occupied)
            if scheduled is None:
                continue
            if post_type == "random_post":
                queue = self._random_slot_queue(
                    site, medium, scheduled, week_tag=week_tag, seed_offset=len(existing),
                    count=len(slots), queues=queues, used_ids=used_ids,
                )
            if not queue:
                break
            candidate = queue[0]
            try:
                reservation = mediums.reserve(
                    medium_id,
                    website_id,
                    post_type,
                    scheduled,
                    f"editorial:{website_id}:{candidate['topic_hash']}",
                    planned=True,
                    allow_existing=False,
                    planned_slot_offset=offset,
                )
            except ConflictError as exc:
                if exc.code not in _FULL_SLOT_CODES:
                    raise
                continue
            selected.append(
                {
                    "title": candidate["title"],
                    "focus_keyphrase": candidate["focus_keyphrase"],
                    "secondary_keywords_json": candidate["secondary_keywords_json"],
                    "target_content_id": candidate.get("target_content_id"),
                    "target_url": candidate.get("target_url"),
                    "content_source_id": candidate.get("content_source_id"),
                    "source_item_id": candidate.get("source_item_id"),
                    "brief_json": candidate.get("brief_json", {}),
                    "topic_hash": candidate["topic_hash"],
                    "website_id": website_id,
                    "medium_id": medium_id,
                    "post_type": post_type,
                    "reservation_id": reservation.id,
                    "target_publish_at": scheduled,
                    "target_platform": self._medium_platform(medium),
                    "estimated_word_count": settings["default_article_length"],
                    "status": candidate.get("status", "planned"),
                    "created_by": user_id,
                }
            )
            occupied.add(scheduled)
            queue.pop(0)
            if candidate.get("source_item_id") is not None:
                used_ids.add(candidate["source_item_id"])
        if not selected:
            raise ValidationAppError("No unused source material or medium slots are available.")
        plan, topics = self.editorial_repo.create_plan_with_topics(
            {
                "website_id": website_id,
                "medium_id": medium_id,
                "post_type": post_type,
                "title": f"{plan_type.title()} editorial plan",
                "plan_type": plan_type,
                "starts_at": start,
                "ends_at": end,
                "status": "draft",
                "created_by": user_id,
            },
            selected,
        )
        return {"plan": plan, "topics": topics}

    def _plan_weekly_editorial_medium(
        self,
        *,
        medium: MediumResponse,
        post_type: str,
        sites: list[Any],
        slots: list[tuple[datetime, int]],
        start: datetime,
        end: datetime,
        begin: datetime,
        week_tag: str,
        settings_map: dict[int, dict[str, Any]],
        approved_map: dict[int, list[tuple[Any, Any, Any]]],
        user_id: int | None,
        skipped_reasons: list[str],
        occupied: set[datetime] | None = None,
        used_by_site_platform: dict[int, dict[str, tuple[set[int], set[str]]]] | None = None,
        used_source_item_ids: set[int] | None = None,
    ) -> int:
        mediums = self._mediums()
        needed = len(slots)
        existing = self.planned_medium_times(medium.id, post_type, start, end)
        if occupied is None:
            occupied = self.planner_occupied_times(start, end)
        occupied.update(existing)
        cross_medium_used_ids = used_source_item_ids if used_source_item_ids is not None else set()
        medium_used_item_ids: set[int] = set()
        used_by_site_platform = used_by_site_platform if used_by_site_platform is not None else {}
        plat_key = self._normalize_platform_key(getattr(medium, "platform_key", None))
        per_site_queue: dict[int, list[dict[str, Any]]] = {}
        remaining_by_site: dict[int, int] = {}
        cap_reached_sites: list[str] = []
        if post_type == "backlink_post":
            for site in sites:
                existing_count = self._editorial_medium_backlink_count(site.id, medium.id)
                remaining_cap = max(
                    0, MAX_EDITORIAL_BACKLINKS_PER_WEBSITE_MEDIUM - existing_count
                )
                remaining_by_site[site.id] = remaining_cap
                if remaining_cap <= 0:
                    per_site_queue[site.id] = []
                    cap_reached_sites.append(resolve_brand_label(site))
                    continue
                used_map = used_by_site_platform.setdefault(
                    site.id, self._used_backlink_targets_by_platform(site.id)
                )
                per_site_queue[site.id] = self._build_backlink_candidates(
                    site.id,
                    site,
                    medium,
                    limit=remaining_cap,
                    used_by_platform=used_map,
                )

        allocated_site_ids = {
            alloc.website_id for alloc in (getattr(medium, "website_allocations", None) or [])
        }
        carrier_sites = (
            [s for s in sites if s.id in allocated_site_ids] or list(sites)
            if post_type == "random_post" and allocated_site_ids
            else list(sites)
        )

        created_by_site: dict[int, list[dict[str, Any]]] = {}
        created_total = 0
        for slot_index, (day_local, offset) in enumerate(slots):
            if post_type == "backlink_post" and not any(per_site_queue.values()):
                break
            for step in range(len(carrier_sites)):
                site = (
                    carrier_sites[(slot_index + step) % len(carrier_sites)]
                    if post_type == "backlink_post"
                    else carrier_sites[step]
                )
                scheduled = self._slot_utc_for_day(
                    day_local, settings_map[site.id], offset, begin, end, occupied
                )
                if scheduled is None:
                    continue
                if post_type == "backlink_post":
                    queue = per_site_queue.get(site.id) or []
                    if remaining_by_site.get(site.id, 0) <= 0:
                        continue
                    used_map = used_by_site_platform.setdefault(site.id, {})
                    while queue and self._is_target_used_on_platform(
                        used_map,
                        plat_key,
                        queue[0].get("target_content_id"),
                        queue[0].get("target_url"),
                    ):
                        queue.pop(0)
                else:
                    queue = self._random_slot_queue(
                        site, medium, scheduled, week_tag=week_tag,
                        seed_offset=len(existing), count=needed, queues=per_site_queue,
                        used_ids=medium_used_item_ids, previous_ids=cross_medium_used_ids,
                    )
                if not queue:
                    continue
                candidate = queue[0]
                try:
                    reservation = mediums.reserve(
                        medium.id,
                        site.id,
                        post_type,
                        scheduled,
                        f"editorial:{site.id}:{candidate['topic_hash']}",
                        planned=True,
                        allow_existing=False,
                        planned_slot_offset=offset,
                    )
                except ConflictError as exc:
                    if exc.code not in _FULL_SLOT_CODES:
                        raise
                    continue
                queue.pop(0)
                if post_type == "backlink_post":
                    remaining_by_site[site.id] = max(0, remaining_by_site.get(site.id, 1) - 1)
                    if remaining_by_site[site.id] <= 0:
                        queue.clear()
                    self._mark_target_used(
                        used_by_site_platform.setdefault(site.id, {}),
                        plat_key,
                        candidate.get("target_content_id"),
                        candidate.get("target_url"),
                    )
                elif candidate.get("source_item_id") is not None:
                    medium_used_item_ids.add(candidate["source_item_id"])
                    cross_medium_used_ids.add(candidate["source_item_id"])
                created_by_site.setdefault(site.id, []).append(
                    {
                        "title": candidate["title"],
                        "focus_keyphrase": candidate["focus_keyphrase"],
                        "secondary_keywords_json": candidate["secondary_keywords_json"],
                        "target_content_id": candidate.get("target_content_id"),
                        "target_url": candidate.get("target_url"),
                        "content_source_id": candidate.get("content_source_id"),
                        "source_item_id": candidate.get("source_item_id"),
                        "brief_json": candidate.get("brief_json", {}),
                        "topic_hash": candidate["topic_hash"],
                        "website_id": site.id,
                        "medium_id": medium.id,
                        "post_type": post_type,
                        "reservation_id": reservation.id,
                        "target_publish_at": scheduled,
                        "target_platform": self._medium_platform(medium),
                        "estimated_word_count": settings_map[site.id]["default_article_length"],
                        "status": candidate.get("status", "planned"),
                        "created_by": user_id,
                    }
                )
                created_total += 1
                occupied.add(scheduled)
                break

        for site_id, topic_rows in created_by_site.items():
            self.editorial_repo.create_plan_with_topics(
                {
                    "website_id": site_id,
                    "medium_id": medium.id,
                    "post_type": post_type,
                    "title": f"Weekly {medium.account_name} ({post_type.replace('_', ' ')})",
                    "plan_type": "weekly",
                    "starts_at": start,
                    "ends_at": end,
                    "status": "draft",
                    "created_by": user_id,
                },
                topic_rows,
            )
        if not created_total:
            if post_type == "backlink_post" and not any(per_site_queue.values()):
                if cap_reached_sites and len(cap_reached_sites) == len(sites):
                    skipped_reasons.append(
                        f"{medium.account_name} backlink editorial skipped (already reached "
                        f"maximum of {MAX_EDITORIAL_BACKLINKS_PER_WEBSITE_MEDIUM} backlinks for "
                        f"{', '.join(cap_reached_sites)})."
                    )
                else:
                    skipped_reasons.append(
                        f"{medium.account_name} backlink editorial skipped "
                        "(no unused approved pages)."
                    )
            elif post_type == "random_post" and not any(
                self.editorial_repo.medium_sources(site.id, medium.id) for site in sites
            ):
                skipped_reasons.append(
                    f"{medium.account_name} random editorial skipped (no active content sources)."
                )
        return created_total

    def _plan_weekly_manual_medium(
        self,
        *,
        medium: MediumResponse,
        post_type: str,
        sites: list[Any],
        slots: list[tuple[datetime, int]],
        start: datetime,
        end: datetime,
        begin: datetime,
        week_tag: str,
        settings_map: dict[int, dict[str, Any]],
        approved_map: dict[int, list[tuple[Any, Any, Any]]],
        skipped_reasons: list[str],
        occupied: set[datetime] | None = None,
        used_by_site_platform: dict[int, dict[str, tuple[set[int], set[str]]]] | None = None,
    ) -> int:
        mediums = self._mediums()
        existing = self.planned_medium_times(medium.id, post_type, start, end)
        if occupied is None:
            occupied = self.planner_occupied_times(start, end)
        occupied.update(existing)
        needed = len(slots)
        used_by_site_platform = used_by_site_platform if used_by_site_platform is not None else {}
        plat_key = self._normalize_platform_key(getattr(medium, "platform_key", None))

        random_pool_by_site: dict[int, list[dict[str, Any]]] = {}
        used_ids: set[int] = set()

        unused_backlink_by_site: dict[int, list[tuple[Any, Any, Any]]] = {}
        backlink_ai_by_site: dict[int, dict[int, LocalAiTopicSuggestion]] = {}
        if post_type == "backlink_post":
            for site in sites:
                used_map = used_by_site_platform.setdefault(
                    site.id, self._used_backlink_targets_by_platform(site.id)
                )
                filtered = [
                    (content, mapping, approval)
                    for content, mapping, approval in (approved_map.get(site.id) or [])
                    if not self._is_target_used_on_platform(
                        used_map,
                        plat_key,
                        content.id,
                        content.url,
                        getattr(content, "canonical_url", None),
                    )
                ]
                unused_backlink_by_site[site.id] = filtered
                if filtered:
                    backlink_ai_by_site[site.id] = self._localai_backlink_copies(
                        site, medium, filtered
                    )

        created = 0
        backlink_cursor: dict[int, int] = {}
        for slot_index, (day_local, offset) in enumerate(slots):
            day_iso = day_local.date().isoformat()
            for step in range(len(sites)):
                site = sites[(slot_index + step) % len(sites)]
                selected_content_id: int | None = None
                selected_canonical: str | None = None
                scheduled = self._slot_utc_for_day(
                    day_local, settings_map[site.id], offset, begin, end, occupied
                )
                if scheduled is None:
                    continue
                reference = None
                if post_type == "backlink_post":
                    approved_list = unused_backlink_by_site.get(site.id) or []
                    used_map = used_by_site_platform.setdefault(site.id, {})
                    idx = backlink_cursor.get(site.id, 0)
                    while idx < len(approved_list) and self._is_target_used_on_platform(
                        used_map,
                        plat_key,
                        approved_list[idx][0].id,
                        approved_list[idx][0].url,
                        getattr(approved_list[idx][0], "canonical_url", None),
                    ):
                        idx += 1
                    backlink_cursor[site.id] = idx
                    if idx >= len(approved_list):
                        continue
                    slot_target_idx = idx
                    content, mapping, _approval = approved_list[slot_target_idx]
                    selected_content_id = content.id
                    selected_canonical = getattr(content, "canonical_url", None)
                    ai_copy = backlink_ai_by_site.get(site.id, {}).get(slot_target_idx)
                    caption = (
                        ai_copy.caption
                        if ai_copy and ai_copy.caption
                        else (
                            f"Share {content.title or mapping.focus_keyphrase}: "
                            f"{mapping.focus_keyphrase}"
                        )
                    )
                    target_url = content.url
                else:
                    pool = self._random_slot_queue(
                        site, medium, scheduled, week_tag=week_tag,
                        seed_offset=len(existing), count=needed, queues=random_pool_by_site,
                        used_ids=used_ids,
                    )
                    if not pool:
                        continue
                    cand = pool[0]
                    reference = self._candidate_reference(cand)
                    caption = cand.get("caption") or cand["title"]
                    target_url = None

                idemp_key = f"weekly_manual:{medium.id}:{site.id}:{post_type}:{day_iso}:{offset}"[
                    :128
                ]
                if mediums.repo.reservation_by_key(medium.id, idemp_key) is not None:
                    continue

                task_payload = ManualTaskCreate(
                    website_id=site.id,
                    post_type=post_type,  # type: ignore[arg-type]
                    scheduled_at=scheduled.replace(tzinfo=UTC),
                    idempotency_key=idemp_key,
                    caption=caption[:60000],
                    target_url=target_url,
                    instructions=(medium.ai_instructions or medium.notes or "")[:8000],
                )
                try:
                    mediums.create_manual_task(
                        medium.id,
                        task_payload,
                        match_reference=reference,
                        planned=True,
                        allow_existing=False,
                        planned_slot_offset=offset,
                    )
                except ConflictError as exc:
                    if exc.code not in _FULL_SLOT_CODES:
                        raise
                    continue
                except ValidationAppError:
                    continue

                if post_type == "backlink_post":
                    backlink_cursor[site.id] = idx + 1
                    self._mark_target_used(
                        used_by_site_platform.setdefault(site.id, {}),
                        plat_key,
                        selected_content_id,
                        target_url,
                        selected_canonical,
                    )
                else:
                    pool.pop(0)
                    if cand.get("source_item_id") is not None:
                        used_ids.add(cand["source_item_id"])
                created += 1
                occupied.add(scheduled)
                break

        if (
            not created
            and post_type == "backlink_post"
            and not any(unused_backlink_by_site.get(site.id) for site in sites)
        ):
            skipped_reasons.append(
                f"{medium.account_name} backlink manual skipped "
                "(no unused approved pages for platform)."
            )
        return created

    def _refresh_due_content_sources_best_effort(
        self,
        site_ids: list[int],
        random_mediums: list[MediumResponse],
    ) -> None:
        db = self._session()
        if db is None or not site_ids:
            return
        from app.models.content_source import ContentSourceItem
        from app.services.content_source import SUPPORTED_TYPES, ContentSourceService

        cutoff = utc_now_naive() - timedelta(days=30)
        now = utc_now_naive()
        timeout = min(10, int(getattr(self.settings, "scanner_request_timeout_seconds", 10) or 10))
        refresh_settings = self.settings.model_copy(
            update={"scanner_request_timeout_seconds": max(3, timeout)}
        )
        deadline = time.monotonic() + 20.0
        sources_by_id: dict[int, Any] = {}
        source_sites: dict[int, int] = {}
        for medium in random_mediums:
            for site_id in site_ids:
                for src in self.editorial_repo.medium_sources(site_id, medium.id):
                    if (
                        src.source_url
                        and src.source_type in SUPPORTED_TYPES
                        and src.source_type != "sports_schedule"
                        and not src.record_fetch_instructions
                    ):
                        sources_by_id.setdefault(src.id, src)
                        source_sites.setdefault(src.id, site_id)
        if not sources_by_id:
            return

        existing_counts = dict(
            db.execute(
                select(ContentSourceItem.source_id, func.count(ContentSourceItem.id))
                .where(
                    ContentSourceItem.source_id.in_(list(sources_by_id)),
                    ContentSourceItem.retrieved_at >= cutoff,
                )
                .group_by(ContentSourceItem.source_id)
            ).all()
        )
        # Prioritize sources with zero cached items first, then other due sources.
        ordered_sources = sorted(
            sources_by_id.values(),
            key=lambda src: (
                int(existing_counts.get(src.id, 0)) > 0,
                src.id,
            ),
        )
        for src in ordered_sources:
            if time.monotonic() >= deadline:
                return
            has_items = int(existing_counts.get(src.id, 0)) > 0
            if has_items and not ContentSourceService._due(src, now):
                continue
            try:
                ContentSourceService(db, refresh_settings).refresh_for_website(
                    source_sites[src.id],
                    source_ids={src.id},
                )
            except Exception:
                with suppress(Exception):
                    db.rollback()

    def generate_weekly_plan(
        self, *, starts_at: datetime, ends_at: datetime,
        website_id: int | None = None, user_id: int | None = None,
    ) -> dict[str, Any]:
        from app.services.editorial.weekly_planning import WeeklyPlanning

        return WeeklyPlanning(self).prepare(
            self._to_utc_naive(starts_at), self._to_utc_naive(ends_at), website_id, user_id
        )

    def generate_weekly_editorial(
        self,
        *,
        starts_at: datetime,
        ends_at: datetime,
        website_id: int | None = None,
        user_id: int | None = None,
    ) -> dict[str, Any]:
        """Execute the existing editorial allocation in the background worker."""
        start = self._to_utc_naive(starts_at)
        end = self._to_utc_naive(ends_at)
        if end <= utc_now_naive() or end - start > timedelta(days=93):
            raise ValidationAppError("Use a plan within the next 93 days.")
        if website_id is not None:
            site = self._website(website_id)
            if site.status != "active":
                raise ValidationAppError("Activate this website before generating a weekly plan.")
            sites = [site]
        else:
            sites = [self._website(i) for i in self._mediums().repo.active_website_ids()]
        if not sites:
            raise ValidationAppError("No active websites are available for weekly planning.")

        mediums = self._mediums()
        active_mediums = [
            item
            for item in mediums.list_mediums()
            if item.category == "editorial" and item.is_active
            and not item.is_archived
            and (plat := mediums.repo.platform(item.platform_id)) is not None
            and plat.is_active
        ]
        if not active_mediums:
            raise ValidationAppError("No active mediums are available for weekly planning.")

        days = self._eligible_manila_days(start, end)
        if not days:
            raise ValidationAppError("Selected week has no remaining publishing days.")
        begin = max(start, utc_now_naive())
        zone = ZoneInfo("Asia/Manila")
        week_tag = start.replace(tzinfo=UTC).astimezone(zone).strftime("%Y-W%W")
        settings_map = {site.id: self._settings_dict(site.id) for site in sites}
        approved_map = {site.id: self._approved_backlink_entries(site.id) for site in sites}

        counts = {
            "editorial_backlink_created": 0,
            "editorial_random_created": 0,
            "social_backlink_created": 0,
            "social_random_created": 0,
            "manual_backlink_created": 0,
            "manual_random_created": 0,
        }
        skipped_reasons: list[str] = []
        plannable_mediums = [m for m in active_mediums if m.category != "manual"]
        if len(plannable_mediums) < len(active_mediums):
            skipped_reasons.append("Manual mediums are ignored during weekly plan generation.")

        random_mediums = [
            m
            for m in plannable_mediums
            if self.medium_plan_slots(m, "random_post", start, end)
        ]
        if random_mediums:
            self._refresh_due_content_sources_best_effort(
                [site.id for site in sites],
                random_mediums,
            )

        occupied = self.planner_occupied_times(start, end)
        used_by_site_platform = {
            site.id: self._used_backlink_targets_by_platform(site.id) for site in sites
        }
        shared_used_source_items: set[int] = set()
        self._dead_localai_keys = set()
        try:
            for medium in plannable_mediums:
                for post_type in ("backlink_post", "random_post"):
                    slots = self.medium_plan_slots(medium, post_type, start, end)
                    if not slots:
                        continue
                    if medium.category == "editorial":
                        n = self._plan_weekly_editorial_medium(
                            medium=medium,
                            post_type=post_type,
                            sites=sites,
                            slots=slots,
                            start=start,
                            end=end,
                            begin=begin,
                            week_tag=week_tag,
                            settings_map=settings_map,
                            approved_map=approved_map,
                            user_id=user_id,
                            skipped_reasons=skipped_reasons,
                            occupied=occupied,
                            used_by_site_platform=used_by_site_platform,
                            used_source_item_ids=shared_used_source_items,
                        )
                    else:
                        continue
                    kind = "backlink" if post_type == "backlink_post" else "random"
                    counts[f"{medium.category}_{kind}_created"] += n
        finally:
            self._dead_localai_keys = set()

        total_created = sum(counts.values())
        return {
            "starts_at": start.replace(tzinfo=UTC),
            "ends_at": end.replace(tzinfo=UTC),
            "websites_processed": len(sites),
            **counts,
            "total_created": total_created,
            "skipped_reasons": skipped_reasons,
        }

    def _clear_editorial_plan_items(
        self,
        db: Session,
        *,
        start: datetime,
        end: datetime,
        website_id: int | None,
        medium_id: int | None,
        post_type_filter: str | None,
    ) -> tuple[int, int]:
        from app.models.blog_generation import WebsiteBlogWeek

        plan_stmt = select(EditorialPlan.id).where(
            EditorialPlan.plan_type == "weekly",
            EditorialPlan.id.not_in(select(WebsiteBlogWeek.editorial_plan_id)),
            EditorialPlan.starts_at >= start - timedelta(minutes=1),
            EditorialPlan.ends_at <= end + timedelta(minutes=1),
        )
        if website_id is not None:
            plan_stmt = plan_stmt.where(EditorialPlan.website_id == website_id)
        if medium_id is not None:
            plan_stmt = plan_stmt.where(EditorialPlan.medium_id == medium_id)
        if post_type_filter is not None:
            plan_stmt = plan_stmt.where(EditorialPlan.post_type == post_type_filter)
        plan_ids = list(db.scalars(plan_stmt))

        topic_stmt = select(EditorialTopic.website_id, EditorialTopic.id).where(
            EditorialTopic.status.not_in(("archived", "approved"))
        )
        window_match = (
            EditorialTopic.target_publish_at.is_not(None)
            & (EditorialTopic.target_publish_at >= start)
            & (EditorialTopic.target_publish_at <= end)
        )
        if plan_ids:
            topic_stmt = topic_stmt.where(or_(window_match, EditorialTopic.plan_id.in_(plan_ids)))
        else:
            topic_stmt = topic_stmt.where(window_match)
        if website_id is not None:
            topic_stmt = topic_stmt.where(EditorialTopic.website_id == website_id)
        if medium_id is not None:
            topic_stmt = topic_stmt.where(EditorialTopic.medium_id == medium_id)
        candidates = db.execute(topic_stmt).tuples().all()

        deleted = 0
        skipped = 0
        for site_id, topic_id in candidates:
            # Each deletion commits separately. Recheck approval under the row lock.
            topic = self.editorial_repo.get_topic(site_id, topic_id, for_update=True)
            if topic is None or topic.status in {"archived", "approved"}:
                continue
            effective_post_type = topic.post_type or (
                "backlink_post"
                if (topic.target_url or topic.target_content_id)
                else "random_post"
            )
            if post_type_filter is not None and effective_post_type != post_type_filter:
                continue
            if topic.status == "published":
                skipped += 1
                continue
            try:
                self._delete_locked_topic(topic)
                deleted += 1
            except ConflictError:
                skipped += 1

        if plan_ids:
            for plan_id in plan_ids:
                remaining = db.scalar(
                    select(EditorialTopic.id)
                    .where(EditorialTopic.plan_id == plan_id)
                    .limit(1)
                )
                if remaining is None:
                    db.execute(delete(EditorialPlan).where(EditorialPlan.id == plan_id))
            db.commit()
        return deleted, skipped

    def _clear_social_plan_items(
        self,
        db: Session,
        *,
        start: datetime,
        end: datetime,
        website_id: int | None,
        medium_id: int | None,
        post_type_filter: str | None,
    ) -> tuple[int, int]:
        effective_at = func.coalesce(
            SocialPost.published_at, SocialPost.scheduled_for, SocialPost.created_at
        )
        stmt = select(SocialPost).where(
            SocialPost.status.notin_(("archived", "approved")),
            SocialPost.publishing_status != "archived",
            ~select(MediumReservation.id).where(
                MediumReservation.social_post_id == SocialPost.id,
                MediumReservation.generation_approved_at.is_not(None),
            ).exists(),
            effective_at >= start,
            effective_at <= end,
        )
        if website_id is not None:
            stmt = stmt.where(SocialPost.website_id == website_id)
        if medium_id is not None:
            profile_ids = list(
                db.scalars(select(SocialProfile.id).where(SocialProfile.medium_id == medium_id))
            )
            if not profile_ids:
                return 0, 0
            stmt = stmt.where(SocialPost.social_profile_id.in_(profile_ids))
        if post_type_filter == "backlink_post":
            stmt = stmt.where(
                or_(
                    SocialPost.website_content_id.is_not(None),
                    SocialPost.target_url_with_utm.is_not(None),
                    SocialPost.source_url.is_not(None),
                )
            )
        elif post_type_filter == "random_post":
            stmt = stmt.where(
                SocialPost.website_content_id.is_(None),
                SocialPost.target_url_with_utm.is_(None),
                SocialPost.source_url.is_(None),
            )
        posts = list(db.scalars(stmt.with_for_update().execution_options(populate_existing=True)))

        removed = 0
        skipped = 0
        from app.repositories.weekly_repo import WeeklyRepository

        removed += WeeklyRepository(db).release_unwritten(
            start, end, website_id, medium_id, post_type_filter
        )
        manual_res_ids = select(MediumManualTask.reservation_id)
        for post in posts:
            active_processing = db.scalar(
                select(PublishingJob.id)
                .where(
                    PublishingJob.social_post_id == post.id,
                    PublishingJob.status == "processing",
                )
                .limit(1)
            )
            if (
                post.publishing_status in {"published", "manually_published", "publishing"}
                or active_processing is not None
            ):
                skipped += 1
                continue

            db.query(PublishingSchedule).filter(
                PublishingSchedule.social_post_id == post.id,
                PublishingSchedule.status.in_(("scheduled", "queued", "deferred")),
            ).update(
                {"status": "cancelled", "cancel_reason": "Weekly plan cleared"},
                synchronize_session=False,
            )
            db.query(PublishingJob).filter(
                PublishingJob.social_post_id == post.id,
                PublishingJob.status.in_(("queued", "deferred")),
            ).update(
                {"status": "cancelled", "error_message": "Weekly plan cleared"},
                synchronize_session=False,
            )

            old_dedupe = post.dedupe_key
            post.status = "archived"
            post.publishing_status = "archived"
            post.dedupe_key = None

            res_filters = [MediumReservation.idempotency_key.startswith(f"social:{post.id}:")]
            if old_dedupe:
                res_filters.append(
                    MediumReservation.idempotency_key.startswith(
                        f"weekly_social:{old_dedupe[:96]}"
                    )
                )
            db.execute(
                delete(MediumReservation).where(
                    MediumReservation.status != "published",
                    ~MediumReservation.id.in_(manual_res_ids),
                    or_(*res_filters),
                )
            )
            removed += 1

        # Remove prior cancelled weekly_social slots in window so regeneration succeeds cleanly
        stale_social_stmt = delete(MediumReservation).where(
            MediumReservation.status == "cancelled",
            MediumReservation.generation_approved_at.is_(None),
            MediumReservation.idempotency_key.startswith("weekly_social:"),
            MediumReservation.scheduled_at >= start,
            MediumReservation.scheduled_at <= end,
            ~MediumReservation.id.in_(manual_res_ids),
        )
        if website_id is not None:
            stale_social_stmt = stale_social_stmt.where(MediumReservation.website_id == website_id)
        if medium_id is not None:
            stale_social_stmt = stale_social_stmt.where(MediumReservation.medium_id == medium_id)
        if post_type_filter is not None:
            stale_social_stmt = stale_social_stmt.where(
                MediumReservation.post_type == post_type_filter
            )
        db.execute(stale_social_stmt)
        db.commit()
        return removed, skipped

    def _clear_manual_plan_items(
        self,
        db: Session,
        *,
        start: datetime,
        end: datetime,
        website_id: int | None,
        medium_id: int | None,
        post_type_filter: str | None,
    ) -> tuple[int, int]:
        stmt = (
            select(MediumManualTask, MediumReservation)
            .join(MediumReservation, MediumReservation.id == MediumManualTask.reservation_id)
            .where(
                MediumReservation.scheduled_at >= start,
                MediumReservation.scheduled_at <= end,
            )
        )
        if website_id is not None:
            stmt = stmt.where(MediumReservation.website_id == website_id)
        if medium_id is not None:
            stmt = stmt.where(MediumReservation.medium_id == medium_id)
        if post_type_filter is not None:
            stmt = stmt.where(MediumReservation.post_type == post_type_filter)
        rows = list(db.execute(stmt).tuples())

        removed = 0
        skipped = 0
        for task, reservation in rows:
            if reservation.status == "published":
                skipped += 1
                continue
            was_cancelled = reservation.status in {"cancelled", "failed"}
            db.delete(task)
            db.flush()
            db.delete(reservation)
            if not was_cancelled:
                removed += 1

        manual_res_ids = select(MediumManualTask.reservation_id)
        stale_manual_stmt = delete(MediumReservation).where(
            MediumReservation.status == "cancelled",
            MediumReservation.idempotency_key.startswith("weekly_manual:"),
            MediumReservation.scheduled_at >= start,
            MediumReservation.scheduled_at <= end,
            ~MediumReservation.id.in_(manual_res_ids),
        )
        if website_id is not None:
            stale_manual_stmt = stale_manual_stmt.where(MediumReservation.website_id == website_id)
        if medium_id is not None:
            stale_manual_stmt = stale_manual_stmt.where(MediumReservation.medium_id == medium_id)
        if post_type_filter is not None:
            stale_manual_stmt = stale_manual_stmt.where(
                MediumReservation.post_type == post_type_filter
            )
        db.execute(stale_manual_stmt)
        db.commit()
        return removed, skipped

    def clear_weekly_plan(
        self,
        *,
        starts_at: datetime,
        ends_at: datetime,
        website_id: int | None = None,
        medium_id: int | None = None,
        category: str | None = None,
        content_type: str | None = None,
        user_id: int | None = None,
    ) -> dict[str, Any]:
        """Clear eligible items for the week, preserving approved topics and published work."""
        start = self._to_utc_naive(starts_at)
        end = self._to_utc_naive(ends_at)
        if end <= start:
            raise ValidationAppError("ends_at must be later than starts_at.")
        if website_id is not None:
            self._website(website_id)

        db = self._session()
        if not isinstance(db, Session):
            raise ValidationAppError("Database session unavailable for clearing plan.")

        post_type_filter = (
            "backlink_post"
            if content_type == "backlink"
            else ("random_post" if content_type == "random" else None)
        )
        editorial_deleted = 0
        social_removed = 0
        manual_removed = 0
        skipped_published = 0

        if category in (None, "editorial"):
            ed_del, ed_skip = self._clear_editorial_plan_items(
                db,
                start=start,
                end=end,
                website_id=website_id,
                medium_id=medium_id,
                post_type_filter=post_type_filter,
            )
            editorial_deleted += ed_del
            skipped_published += ed_skip

        if category in (None, "social"):
            soc_del, soc_skip = self._clear_social_plan_items(
                db,
                start=start,
                end=end,
                website_id=website_id,
                medium_id=medium_id,
                post_type_filter=post_type_filter,
            )
            social_removed += soc_del
            skipped_published += soc_skip

        if category in (None, "manual"):
            man_del, man_skip = self._clear_manual_plan_items(
                db,
                start=start,
                end=end,
                website_id=website_id,
                medium_id=medium_id,
                post_type_filter=post_type_filter,
            )
            manual_removed += man_del
            skipped_published += man_skip

        return {
            "starts_at": start.replace(tzinfo=UTC),
            "ends_at": end.replace(tzinfo=UTC),
            "editorial_deleted": editorial_deleted,
            "social_removed": social_removed,
            "manual_removed": manual_removed,
            "total_cleared": editorial_deleted + social_removed + manual_removed,
            "skipped_published": skipped_published,
        }

    def reschedule_weekly_plan_item(
        self,
        *,
        source_kind: str,
        source_id: int,
        target_date: date | None = None,
        target_publish_at: datetime | None = None,
        display_timezone: str = "Asia/Manila",
        user_id: int | None = None,
    ) -> dict[str, Any]:
        """Move an unpublished weekly planner item (editorial/social/manual) to another date."""
        try:
            zone = ZoneInfo(display_timezone)
        except Exception as exc:
            raise ValidationAppError(f"Invalid timezone '{display_timezone}'.") from exc

        db = self._session()
        now_utc = utc_now_naive()
        now_local = now_utc.replace(tzinfo=UTC).astimezone(zone)

        def resolve_target_utc(website_id: int, current_utc: datetime | None) -> datetime:
            if target_publish_at is not None:
                cand = self._to_utc_naive(target_publish_at)
                if cand < now_utc - timedelta(minutes=2):
                    raise ValidationAppError("Scheduled time must be in the present or future.")
                return cand
            assert target_date is not None
            if target_date < now_local.date():
                raise ValidationAppError("Past dates cannot be scheduled.")
            if current_utc is not None:
                cur_local = current_utc.replace(tzinfo=UTC).astimezone(zone)
                tod = dtime(cur_local.hour, cur_local.minute)
            else:
                settings = self._settings_dict(website_id)
                pref = self._preferred_publication_time(
                    datetime.combine(target_date, dtime(9, 0), tzinfo=zone),
                    settings,
                )
                tod = dtime(pref.hour, pref.minute)
            local_dt = datetime.combine(target_date, tod, tzinfo=zone)
            cand_utc = local_dt.astimezone(UTC).replace(tzinfo=None, second=0, microsecond=0)
            day_start_utc = (
                datetime.combine(target_date, dtime.min, tzinfo=zone)
                .astimezone(UTC)
                .replace(tzinfo=None)
            )
            day_end_utc = day_start_utc + timedelta(days=1) - timedelta(minutes=1)
            min_utc = max(day_start_utc, now_utc + timedelta(minutes=2))
            if cand_utc < min_utc - timedelta(minutes=2) and target_date == now_local.date():
                rounded_now = (now_utc + timedelta(minutes=10)).replace(second=0, microsecond=0)
                if rounded_now > day_end_utc:
                    raise ValidationAppError("No remaining posting times are available today.")
                cand_utc = rounded_now
            occupied = self.planner_occupied_times(day_start_utc, day_end_utc)
            if current_utc is not None:
                occupied.discard(current_utc.replace(second=0, microsecond=0))
            return self._next_unoccupied_publish_time(
                cand_utc,
                start=min_utc if cand_utc < min_utc else day_start_utc,
                end=day_end_utc,
                occupied=occupied,
            )

        if source_kind == "editorial_topic":
            topic: EditorialTopic | None = None
            if isinstance(db, Session):
                topic = db.get(EditorialTopic, source_id)
            else:
                # In-memory fallback search across active websites
                sites, _ = self.website_repo.list_paginated(page=1, page_size=200)
                for site in sites:
                    found = self.editorial_repo.get_topic(site.id, source_id)
                    if found is not None:
                        topic = found
                        break
            if topic is None:
                raise NotFoundError(f"Editorial topic #{source_id} not found.")
            if topic.status in {"published", "archived"}:
                raise ConflictError(f"Cannot reschedule a {topic.status} editorial topic.")
            new_utc = resolve_target_utc(topic.website_id, topic.target_publish_at)
            updated = self.update_topic(
                topic.website_id,
                topic.id,
                {"target_publish_at": new_utc.replace(tzinfo=UTC)},
                user_id=user_id,
            )
            return {
                "source_kind": "editorial_topic",
                "source_id": updated.id,
                "scheduled_at": updated.target_publish_at or new_utc,
                "display_timezone": display_timezone,
            }

        if not isinstance(db, Session):
            raise ValidationAppError("Database session unavailable for rescheduling this item.")

        if source_kind == "social_post":
            post = db.get(SocialPost, source_id, with_for_update=True, populate_existing=True)
            if post is None:
                raise NotFoundError(f"Social post #{source_id} not found.")
            if (
                post.status == "archived"
                or post.publishing_status in {"published", "manually_published", "publishing"}
            ):
                raise ConflictError(
                    "Published or actively publishing social posts cannot be moved."
                )
            active_proc = db.scalar(
                select(PublishingJob.id)
                .where(
                    PublishingJob.social_post_id == post.id,
                    PublishingJob.status == "processing",
                )
                .limit(1)
            )
            if active_proc is not None:
                raise ConflictError("An active publishing job is already running for this post.")

            new_utc = resolve_target_utc(post.website_id, post.scheduled_for)
            if post.match_reference is not None:
                profile = db.get(SocialProfile, post.social_profile_id)
                if not profile or not profile.medium_id:
                    raise ConflictError(MATCH_REVIEW_MESSAGE)
                item = self._recheck_match(
                    post.match_reference, post.website_id, profile.medium_id, new_utc
                )
                if item is not None:
                    post.match_reference = match_reference(item)
                    post.title = item.title[:300]
                    post.caption = f"{item.title}\n\n{item.extracted_text}"
                    post.assembled_content = post.caption
                    post.character_count = len(post.caption)
                    post.status = "pending_review"
                    post.publishing_status = "pending_approval"
                    post.approved_by = post.approved_at = post.approved_revision_id = None
                    post.current_version += 1
                    db.add(SocialPostRevision(
                        social_post_id=post.id, version_number=post.current_version,
                        title=post.title, caption=post.caption, assembled_content=post.caption,
                        hashtags_json=[], change_type="source_update", edited_by=user_id,
                    ))
            res_filters = [MediumReservation.idempotency_key.startswith(f"social:{post.id}:")]
            if post.dedupe_key:
                res_filters.append(
                    MediumReservation.idempotency_key.startswith(
                        f"weekly_social:{post.dedupe_key[:96]}"
                    )
                )
            reservation = db.scalar(
                select(MediumReservation)
                .where(
                    MediumReservation.status.in_(("planned", "reserved")),
                    or_(*res_filters),
                )
                .order_by(MediumReservation.id.desc())
                .limit(1)
            )
            if reservation is not None:
                self._mediums().reschedule_reservation(
                    reservation.medium_id,
                    reservation.id,
                    new_utc,
                )
            post.scheduled_for = new_utc
            post.display_timezone = display_timezone
            for sched in db.scalars(
                select(PublishingSchedule).where(
                    PublishingSchedule.social_post_id == post.id,
                    PublishingSchedule.status.in_(("scheduled", "queued", "deferred")),
                )
            ):
                if post.status != "approved":
                    sched.status = "cancelled"
                    sched.cancel_reason = "Review the updated post before rescheduling."
                    continue
                sched.scheduled_at = new_utc
                sched.display_timezone = display_timezone
                sched.rescheduled_count += 1
            for job in db.scalars(
                select(PublishingJob).where(
                    PublishingJob.social_post_id == post.id,
                    PublishingJob.status.in_(("queued", "deferred")),
                )
            ):
                if post.status != "approved":
                    job.status = "cancelled"
                    job.completed_at = utc_now_naive()
                    job.error_message = "Review the updated post before rescheduling."
                    continue
                job.scheduled_at = new_utc
                job.available_at = new_utc
            db.commit()
            return {
                "source_kind": "social_post",
                "source_id": post.id,
                "scheduled_at": new_utc,
                "display_timezone": display_timezone,
            }

        task = db.get(MediumManualTask, source_id)
        if task is None:
            raise NotFoundError(f"Manual posting task #{source_id} not found.")
        reservation = db.get(MediumReservation, task.reservation_id)
        if reservation is None:
            raise NotFoundError("Manual task reservation not found.")
        if reservation.status not in {"planned", "reserved"}:
            raise ConflictError(f"Cannot reschedule a {reservation.status} manual task.")
        new_utc = resolve_target_utc(reservation.website_id, reservation.scheduled_at)
        if task.match_reference is not None:
            item = self._recheck_match(
                task.match_reference, reservation.website_id, reservation.medium_id, new_utc
            )
            if item is not None:
                task.match_reference = match_reference(item)
                task.caption = f"{item.title}\n\n{item.extracted_text}"
                task.target_url = item.source_url
        self._mediums().reschedule_reservation(
            reservation.medium_id,
            reservation.id,
            new_utc,
        )
        db.commit()
        return {
            "source_kind": "manual_task",
            "source_id": task.id,
            "scheduled_at": new_utc,
            "display_timezone": display_timezone,
        }

    def _recheck_match(
        self,
        reference: dict[str, Any],
        website_id: int,
        medium_id: int,
        publication_at: datetime,
    ) -> Any | None:
        """Resolve an empty slot on explicit retry. Never silently swap an existing match."""
        if reference.get("source_item_id"):
            if not self.editorial_repo.match_reference_is_current(
                reference, website_id, medium_id, publication_at
            ):
                raise ConflictError(MATCH_REVIEW_MESSAGE)
            return None
        source_id = reference.get("source_id")
        sources = (
            self.editorial_repo.medium_sources(website_id, medium_id, source_id)
            if source_id else []
        )
        if not sources or sources[0].source_type != "sports_schedule":
            raise ConflictError(MATCH_REVIEW_MESSAGE)
        items = self.editorial_repo.available_source_items(
            [source_id], medium_id, utc_now_naive() - timedelta(days=7),
            publication_at=publication_at,
        )
        if not items:
            raise ConflictError(MATCH_REVIEW_MESSAGE)
        return items[0]

    def suggest_topics(
        self,
        website_id: int,
        *,
        post_type: str = "all",
        medium_id: int | None = None,
        count: int = 5,
        seed_hint: str | None = None,
    ) -> dict[str, Any]:
        """Suggest editorial topics using LocalAI with grounded context fallback."""
        site = self._website(website_id)
        settings = self._settings_dict(website_id)
        medium = self._mediums().get_medium(medium_id) if medium_id is not None else None
        existing = self.editorial_repo.list_topics(website_id, limit=500)
        used = {
            normalize_keyword(term)
            for item in existing
            for term in (item.title, item.focus_keyphrase)
            if normalize_keyword(term)
        }
        active_bans = banned_words_for_repository(self.editorial_repo)
        restricted = {
            normalize_keyword(term)
            for term in settings["restricted_topics"]
            if normalize_keyword(term)
        }
        approved = self._approved_backlink_entries(website_id)
        if medium is not None and post_type in {"all", "backlink_post"}:
            used_map = self._used_backlink_targets_by_platform(website_id)
            plat_key = self._normalize_platform_key(getattr(medium, "platform_key", None))
            approved = [
                (content, mapping, approval)
                for content, mapping, approval in approved
                if not self._is_target_used_on_platform(
                    used_map,
                    plat_key,
                    content.id,
                    content.url,
                    getattr(content, "canonical_url", None),
                )
            ]
        approved = approved[:6]
        opportunities = [
            row
            for row in self.editorial_repo.list_opportunities(website_id, limit=25)
            if row.status in {"suggested", "accepted", "saved"}
        ][:8]
        assigned = self.editorial_repo.medium_sources(website_id, medium.id if medium else 0)
        sources = [source for source in assigned if source.source_type != "sports_schedule"][:5]
        if post_type == "random_post" and assigned and not sources:
            return {
                "items": [],
                "used_localai": False,
                "model_name": None,
                "message": "Choose a publication date in the planner to select eligible matches.",
            }

        is_editorial_medium = (
            medium is not None and getattr(medium, "category", None) == "editorial"
        )
        kw_hints = (
            []
            if post_type == "random_post"
            else (
                [
                    f"{resolve_brand_label(site)} application",
                    f"what is new to {resolve_brand_label(site)}",
                    f"{resolve_brand_label(site)} platform overview",
                    f"{resolve_brand_label(site)} features and highlights",
                ]
                if is_editorial_medium
                else [
                    *(getattr(site, "planned_keyword_bank", None) or []),
                    *[mapping.focus_keyphrase for _, mapping, _ in approved],
                    *[row.keyword for row in opportunities],
                    *(getattr(site, "target_keywords", None) or []),
                    *(getattr(site, "keyword_bank", None) or []),
                    *(settings.get("content_categories") or []),
                ]
            )
        )
        source_hints = [
            f"{source.name}"
            + (f" ({source.instructions[:120]})" if getattr(source, "instructions", None) else "")
            for source in sources
        ]
        medium_context = (
            f"Destination: {medium.platform_name} ({medium.account_name}). "
            f"Medium AI instructions: {medium.ai_instructions or medium.notes or 'none'}. "
            if medium
            else ""
        )
        if post_type == "random_post":
            sys_inst = (
                "Suggest engaging non-promotional standalone Random topics grounded strictly in "
                "the provided content sources. Do NOT mention, promote, or relate topics to any "
                "client website or brand, and include NO backlinks. "
                'Return JSON object {"topics": [{"title": "...", "focus_keyphrase": "", '
                '"secondary_keywords": ["..."], "content_category": "...", "angle": "..."}]}.'
            )
            user_prompt = (
                f"{medium_context}"
                "Focus strictly on engaging non-promotional standalone topics from content "
                "sources. "
                f"Seed hint: {seed_hint or 'none'}. "
                f"Available content sources: {'; '.join(source_hints) or 'none'}. "
                f"Avoid existing topics: {', '.join(sorted(used)[:10]) or 'none'}. "
                f"Avoid restricted terms: {', '.join(sorted(restricted)[:8]) or 'none'}. "
                f"Generate {count} fresh topic suggestions."
            )
        else:
            post_mode_note = (
                (
                    f"Use distinct brand-oriented focus_keyphrase ideas built around "
                    f"'{resolve_brand_label(site)}' (for example '{resolve_brand_label(site)} "
                    f"application', 'what is new to {resolve_brand_label(site)}', "
                    f"'{resolve_brand_label(site)} platform overview') rather than reusing "
                    "the website's own SEO keywords."
                    if is_editorial_medium
                    else "Focus on topics that naturally link back to approved website targets."
                )
                if post_type == "backlink_post"
                else "Mix educational backlink-ready guides and engaging community topics."
            )
            sys_inst = (
                "Suggest distinct editorial topic ideas for an SEO content planner. "
                'Return JSON object {"topics": [{"title": "...", "focus_keyphrase": "...", '
                '"secondary_keywords": ["..."], "content_category": "...", "angle": "..."}]}.'
            )
            unique_kws = list(dict.fromkeys(str(k) for k in kw_hints if k))[:12]
            site_domain = getattr(site, "domain", "")
            site_label = getattr(site, "brand_name", "") or getattr(site, "name", "") or site_domain
            kw_line = ", ".join(unique_kws) or site_domain
            user_prompt = (
                f"Website: {site_label} ({site_domain}). "
                f"Brand description: {getattr(site, 'brand_description', None) or 'N/A'}. "
                f"Audience: {settings.get('target_audience') or 'general'}. "
                f"Tone: {settings.get('writing_tone') or 'informative'}. "
                f"{medium_context}{post_mode_note} "
                f"Seed hint: {seed_hint or 'none'}. "
                f"Website keywords & opportunities: {kw_line}. "
                f"Available content sources: {', '.join(source_hints) or 'none'}. "
                f"Avoid existing topics: {', '.join(sorted(used)[:10]) or 'none'}. "
                f"Avoid restricted terms: {', '.join(sorted(restricted)[:8]) or 'none'}. "
                f"Generate {count} fresh topic suggestions."
            )

        raw_suggestions, model_name = self._call_localai_topics(
            system_instruction=sys_inst,
            user_prompt=user_prompt,
            max_output_tokens=1200,
        )
        approved_by_kw = {
            normalize_keyword(mapping.focus_keyphrase): (content, mapping)
            for content, mapping, _ in approved
            if normalize_keyword(mapping.focus_keyphrase)
        }

        items: list[dict[str, Any]] = []
        seen_norm: set[str] = set()

        def append_item(
            *,
            title: str,
            focus: str,
            secondary: list[str],
            category: str | None,
            angle: str,
            source: str,
            target_url: str | None = None,
            suggested_post_type: str = "backlink_post",
        ) -> None:
            clean_title = title.strip()[:300]
            clean_focus = (focus or clean_title).strip()[:160]
            norm_title = normalize_keyword(clean_title)
            norm_focus = normalize_keyword(clean_focus)
            key = norm_focus or norm_title
            if not clean_title or not key or key in used or key in seen_norm:
                return
            if any(
                f" {term} " in f" {norm_title} " or f" {term} " in f" {norm_focus} "
                for term in restricted
            ):
                return
            if active_bans.check(clean_title, "Blog title") or active_bans.check_keyword(
                clean_focus,
            ):
                return
            seen_norm.add(key)
            matched_target = (
                None if suggested_post_type == "random_post" else approved_by_kw.get(norm_focus)
            )
            resolved_url = (
                None
                if suggested_post_type == "random_post"
                else (target_url or (matched_target[0].url if matched_target else None))
            )
            items.append(
                {
                    "title": clean_title,
                    "focus_keyphrase": "" if suggested_post_type == "random_post" else clean_focus,
                    "secondary_keywords": [s.strip()[:160] for s in secondary if s.strip()][:8],
                    "content_category": category.strip()[:120] if category else None,
                    "article_type": "content_update" if resolved_url else "article",
                    "target_url": resolved_url,
                    "post_type": suggested_post_type,
                    "angle": angle.strip()[:300],
                    "source": source,
                }
            )

        default_pt = "random_post" if post_type == "random_post" else "backlink_post"
        for s in raw_suggestions:
            if len(items) >= count:
                break
            append_item(
                title=s.title or s.focus_keyphrase,
                focus=s.focus_keyphrase or s.title,
                secondary=s.secondary_keywords,
                category=s.content_category,
                angle=s.angle,
                source="localai",
                suggested_post_type=default_pt,
            )

        used_localai = bool(raw_suggestions and items)
        if not items:
            if post_type == "random_post":
                fallback_seeds: list[tuple[str, str, str | None, str]] = [
                    (idea["title"], "", None, "random_post")
                    for idea in self._content_source_random_ideas(sources, medium, count)
                ]
            elif is_editorial_medium:
                fallback_seeds = []
                sim_used = set(used)
                for idx in range(max(count, len(approved))):
                    content_obj = approved[idx][0] if idx < len(approved) else None
                    page_kw = approved[idx][1].focus_keyphrase if idx < len(approved) else ""
                    target_url_val = content_obj.url if content_obj is not None else None
                    kp, fb_title, _ = build_medium_brand_keyphrase_and_title(
                        site,
                        content_obj,
                        used_keyphrases=sim_used,
                        page_focus_keyphrase=page_kw,
                        offset=idx,
                    )
                    sim_used.add(normalize_keyword(kp))
                    fallback_seeds.append((fb_title, kp, target_url_val, "backlink_post"))
            else:
                fallback_seeds = (
                    [
                        (
                            f"Guide to {mapping.focus_keyphrase}",
                            mapping.focus_keyphrase,
                            content.url,
                            "backlink_post",
                        )
                        for content, mapping, _ in approved
                    ]
                    + [
                        (opp.keyword, opp.keyword, opp.target_url, "backlink_post")
                        for opp in opportunities
                    ]
                    + [
                        (f"Exploring {kw}: Key Tips for Readers", str(kw), None, default_pt)
                        for kw in dict.fromkeys(kw_hints)
                        if str(kw).strip()
                    ]
                )
            if seed_hint and seed_hint.strip():
                fallback_seeds.insert(
                    0,
                    (
                        f"{seed_hint.strip()}: Practical Overview",
                        "" if default_pt == "random_post" else seed_hint.strip(),
                        None,
                        default_pt,
                    ),
                )
            default_angle = (
                medium.ai_instructions
                if medium and medium.ai_instructions
                else (
                    "Content source topic suggestion"
                    if post_type == "random_post"
                    else "Website keyword suggestion"
                )
            )
            for fb_title, fb_focus, fb_url, fb_pt in fallback_seeds:
                if len(items) >= count:
                    break
                append_item(
                    title=fb_title,
                    focus=fb_focus,
                    secondary=[],
                    category=(
                        None
                        if fb_pt == "random_post"
                        else (settings.get("content_categories") or [None])[0]
                    ),
                    angle=default_angle,
                    source="context_fallback",
                    target_url=fb_url,
                    suggested_post_type=fb_pt,
                )

        fallback_msg = (
            "LocalAI is currently unavailable; showing grounded suggestions "
            "from your active content sources."
            if post_type == "random_post"
            else "LocalAI is currently unavailable; showing grounded suggestions "
            "from your website keywords and sources."
        )
        return {
            "items": items[:count],
            "used_localai": used_localai,
            "model_name": model_name if used_localai else None,
            "message": f"Suggested with LocalAI ({model_name})." if used_localai else fallback_msg,
        }

    @staticmethod
    def _medium_platform(medium: Any) -> str:
        key = medium.platform_key
        return (
            key
            if key in {"wordpress", "wordpress_com", "telegraph", "blogger", "hashnode"}
            else "manual"
        )

    @staticmethod
    def _preferred_publication_time(local: datetime, settings: dict[str, Any]) -> datetime:
        days = settings.get("publication_days") or []
        times = settings.get("publication_times") or []
        if days:
            for offset in range(8):
                candidate = local + timedelta(days=offset)
                if candidate.weekday() in days:
                    local = candidate
                    break
        if times:
            match = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", str(times[0]))
            if match:
                local = local.replace(
                    hour=int(match[1]), minute=int(match[2]), second=0, microsecond=0
                )
        return local.astimezone(UTC).replace(tzinfo=None)

    @staticmethod
    def _article_medium_id(
        article: Any, topics_by_id: dict[int, Any] | None = None
    ) -> int | None:
        direct = getattr(article, "medium_id", None)
        if direct is not None:
            return int(direct)
        topic = getattr(article, "topic", None)
        if topic is None and topics_by_id is not None:
            topic_id = getattr(article, "topic_id", None)
            if topic_id is not None:
                topic = topics_by_id.get(int(topic_id))
        topic_medium = getattr(topic, "medium_id", None) if topic is not None else None
        return int(topic_medium) if topic_medium is not None else None

    def _topics_by_id_if_needed(self, website_id: int, articles: list[Any]) -> dict[int, Any]:
        needs_lookup = any(
            getattr(art, "medium_id", None) is None
            and getattr(art, "topic", None) is None
            and getattr(art, "topic_id", None) is not None
            for art in articles
        )
        if not needs_lookup:
            return {}
        return {
            int(topic.id): topic
            for topic in self.editorial_repo.list_topics(website_id, limit=1000)
            if getattr(topic, "id", None) is not None
        }

    def list_blog_topics(
        self,
        *,
        scope: str,
        view: str,
        medium_id: int | None,
        page: int,
        page_size: int,
    ) -> dict[str, Any]:
        items, total = self.editorial_repo.list_blog_topics(
            scope=scope,
            medium_id=medium_id,
            pending_statuses=PENDING_BLOG_STATUSES if view == "pending" else None,
            page=page,
            page_size=page_size,
        )
        return {
            "items": items,
            "meta": PaginationMeta(
                page=page, page_size=page_size, total_items=total,
                total_pages=(total + page_size - 1) // page_size,
            ),
        }

    def list_topics(
        self,
        website_id: int,
        *,
        status: str | None = None,
        starts_at: datetime | None = None,
        ends_at: datetime | None = None,
        scope: str | None = None,
        medium_id: int | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, Any]:
        self._website(website_id)
        start = self._to_utc_naive(starts_at) if starts_at else None
        end = self._to_utc_naive(ends_at) if ends_at else None
        rows = self.editorial_repo.list_topics(
            website_id, status=status, starts_at=start, ends_at=end, limit=1000
        )
        if scope == "website":
            rows = [row for row in rows if getattr(row, "medium_id", None) is None]
        elif scope == "medium":
            rows = [row for row in rows if getattr(row, "medium_id", None) is not None]
        if medium_id is not None:
            rows = [row for row in rows if getattr(row, "medium_id", None) == medium_id]
        total = len(rows)
        offset = (page - 1) * page_size
        return {
            "items": rows[offset : offset + page_size],
            "meta": PaginationMeta(
                page=page,
                page_size=page_size,
                total_items=total,
                total_pages=(total + page_size - 1) // page_size if total else 0,
            ),
        }

    def create_topic(
        self, website_id: int, data: dict[str, Any], *, user_id: int | None
    ) -> EditorialTopic:
        self._website(website_id)
        title = str(data["title"]).strip()
        focus = str(data.get("focus_keyphrase") or "").strip()
        identity = focus or title
        if not normalize_keyword(identity):
            raise ValidationAppError("Enter a title or focus keyphrase with letters or numbers.")
        if data.get("status", "idea") not in {"idea", "planned"}:
            raise ValidationAppError("Save a new topic before approving it.")
        medium_id = data.get("medium_id")
        post_type = data.get("post_type")
        if medium_id and post_type not in {"backlink_post", "random_post"}:
            raise ValidationAppError("Choose backlink or random posts for this medium.")
        if not medium_id and (
            post_type or data.get("content_source_id") or data.get("target_content_id")
        ):
            raise ValidationAppError("Choose an Editorial medium for a source or posting type.")
        digest = (
            self._medium_topic_key(medium_id, post_type, identity)
            if medium_id
            else keyword_hash(identity)
        )
        existing = self.editorial_repo.get_topic_by_hash(website_id, digest)
        if existing:
            raise ConflictError(f"An editorial topic already exists: '{existing.title}'.")
        for row in self.editorial_repo.list_topics(website_id, limit=1000):
            if getattr(row, "medium_id", None) != medium_id:
                continue
            comparison = focus or title
            previous = row.focus_keyphrase or row.title
            if fuzz.ratio(normalize_keyword(comparison), normalize_keyword(previous)) >= 94:
                raise ConflictError(
                    f"This topic closely matches existing topic #{row.id} ('{row.title}')."
                )
        target_at = data.get("target_publish_at")
        if target_at:
            target_at = self._to_utc_naive(target_at)
        target_url = data.get("target_url")
        values = {
            "website_id": website_id,
            "title": title,
            "topic_hash": digest,
            "focus_keyphrase": focus,
            "secondary_keywords_json": list(data.get("secondary_keywords") or []),
            "search_intent": data.get("search_intent", "unknown"),
            "content_category": data.get("content_category"),
            "article_type": data.get("article_type", "article"),
            "brief_json": data.get("brief"),
            "target_publish_at": target_at,
            "priority": data.get("priority", "normal"),
            "target_platform": data.get("target_platform", "manual"),
            "target_url": str(target_url) if target_url else None,
            "estimated_word_count": data.get("estimated_word_count")
            or self._settings_dict(website_id)["default_article_length"],
            "author_name": data.get("author_name"),
            "status": data.get("status", "idea"),
            "created_by": user_id,
        }
        if medium_id:
            if target_at is None or target_at < utc_now_naive():
                raise ValidationAppError("Set a future publication time for this medium.")
            mediums = self._mediums()
            mediums.validate_assignment(medium_id, website_id, expected_category="editorial")
            medium = mediums.get_medium(medium_id)
            if post_type == "backlink_post":
                if not data.get("target_content_id") or data.get("content_source_id"):
                    raise ValidationAppError("A backlink post requires an approved target page.")
                existing_backlinks = self._editorial_medium_backlink_count(website_id, medium_id)
                if existing_backlinks >= MAX_EDITORIAL_BACKLINKS_PER_WEBSITE_MEDIUM:
                    raise ConflictError(
                        f"This website already has {existing_backlinks} backlinks on "
                        f"{medium.account_name}. Maximum "
                        f"{MAX_EDITORIAL_BACKLINKS_PER_WEBSITE_MEDIUM} backlinks per website per "
                        "editorial medium."
                    )
                backlink_fields = self._backlink_fields(website_id, data["target_content_id"])
                used_map = self._used_backlink_targets_by_platform(website_id)
                if self._is_target_used_on_platform(
                    used_map,
                    self._normalize_platform_key(getattr(medium, "platform_key", None)),
                    backlink_fields["target_content_id"],
                    backlink_fields["target_url"],
                ):
                    raise ConflictError(
                        f"This page already has a backlink on {medium.platform_name}. "
                        "Only one backlink per platform per page is allowed."
                    )
                site = self._website(website_id)
                target_content = self.content_repo.get_by_id(data["target_content_id"])
                page_kw = str(backlink_fields.get("focus_keyphrase") or "")
                used_kps = self._used_editorial_medium_keyphrases(website_id, medium_id)
                brand_kp, _brand_title, brand_secondary = build_medium_brand_keyphrase_and_title(
                    site,
                    target_content,
                    used_keyphrases=used_kps,
                    page_focus_keyphrase=page_kw,
                )
                chosen_focus = focus or brand_kp
                values.update(
                    {
                        **backlink_fields,
                        "focus_keyphrase": chosen_focus,
                        "secondary_keywords_json": (
                            list(data.get("secondary_keywords") or []) or brand_secondary
                        ),
                        "brief_json": {
                            **(backlink_fields.get("brief_json") or {}),
                            "target_page_focus_keyphrase": page_kw,
                            "medium_brand_keyphrase": chosen_focus,
                        },
                    }
                )
            else:
                source_id = data.get("content_source_id")
                assigned = self.editorial_repo.medium_sources(website_id, medium_id, source_id)
                if (
                    not source_id
                    or target_url
                    or data.get("target_content_id")
                    or not assigned
                ):
                    raise ValidationAppError(
                        "A random post requires an active assigned content source."
                    )
                values["content_source_id"] = source_id
                items = self.editorial_repo.available_source_items(
                    [source_id],
                    medium_id,
                    utc_now_naive() - timedelta(days=30),
                    publication_at=target_at,
                )
                if items:
                    values["source_item_id"] = items[0].id
                    if assigned[0].source_type == "sports_schedule":
                        values["brief_json"] = {
                            **(values["brief_json"] or {}),
                            "match_content_hash": items[0].content_hash,
                            "source_item_title": items[0].title,
                            "evidence_url": items[0].source_url,
                        }
                elif assigned[0].source_type == "sports_schedule":
                    values["status"] = "awaiting_source_update"
            reservation = mediums.reserve(
                medium_id,
                website_id,
                post_type,
                target_at,
                f"editorial:{website_id}:{digest}",
                planned=True,
            )
            values.update(
                medium_id=medium_id,
                post_type=post_type,
                reservation_id=reservation.id,
                target_platform=self._medium_platform(medium),
            )
        return self.editorial_repo.create_topic(values)

    def update_topic(
        self,
        website_id: int,
        topic_id: int,
        data: dict[str, Any],
        *,
        user_id: int | None = None,
    ) -> EditorialTopic:
        topic = self.editorial_repo.get_topic(website_id, topic_id, for_update=True)
        if topic is None:
            raise NotFoundError(f"Editorial topic #{topic_id} not found.")
        if is_website_blog_topic(topic):
            raise ConflictError("Manage weekly website topics in Blog Generation and Articles.")
        previous_status = topic.status
        nullable_fields = {
            "target_publish_at",
            "target_url",
            "content_category",
            "author_name",
            "brief",
        }
        data = {
            key: value for key, value in data.items() if value is not None or key in nullable_fields
        }
        if "status" in data and data["status"] is not None:
            self._validate_topic_transition(topic.status, data["status"])
        if data.get("target_publish_at"):
            data["target_publish_at"] = self._to_utc_naive(data["target_publish_at"])
        if (
            is_blog_planner_topic(topic)
            and "target_publish_at" in data
            and data["target_publish_at"] != topic.target_publish_at
        ):
            article = self.editorial_repo.get_article_for_topic(website_id, topic_id)
            if article is not None:
                self._validate_article_match(article, data["target_publish_at"], rescheduling=True)
                if article.status == "scheduled":
                    if data["target_publish_at"] is None:
                        raise ConflictError("Choose a new posting time for the scheduled article.")
                    self._sync_queued_publication_schedule(
                        website_id, topic_id, data["target_publish_at"],
                    )
        if getattr(topic, "post_type", None) == "random_post" and topic.content_source_id:
            if "brief" in data:
                # A client edit cannot replace the evidence pinned by the planner.
                brief = dict(data["brief"] or {})
                brief.pop("match_content_hash", None)
                if stored_hash := (topic.brief_json or {}).get("match_content_hash"):
                    brief["match_content_hash"] = stored_hash
                data["brief"] = brief
            if "target_publish_at" in data or data.get("status") in {
                "planned", "approved", "scheduled", "published",
            }:
                when = data.get("target_publish_at", topic.target_publish_at)
                if when is None:
                    raise ValidationAppError("Choose a publication time for this source.")
                if previous_status == "awaiting_source_update":
                    item = self._recheck_match(
                        {"source_id": topic.content_source_id},
                        website_id, topic.medium_id, when,
                    )
                    data["source_item_id"] = item.id
                    data["status"] = "planned"
                    if topic.title == "Awaiting Source Update":
                        data["title"] = item.title
                    data["brief"] = {
                        **(data.get("brief", topic.brief_json) or {}),
                        "match_content_hash": item.content_hash,
                        "source_item_title": item.title,
                        "evidence_url": item.source_url,
                    }
                elif not self.editorial_repo.topic_reference_is_current(
                    topic, publication_at=when
                ):
                    raise ConflictError(MATCH_REVIEW_MESSAGE)
        if (
            topic.status == "published"
            and "target_publish_at" in data
            and data["target_publish_at"] != topic.target_publish_at
        ):
            raise ConflictError("Published editorial topics cannot be rescheduled.")
        requested_medium_id = data.pop("medium_id", None)
        medium_reassigned = False
        if requested_medium_id is not None and requested_medium_id != topic.medium_id:
            if topic.status in {"published", "archived", "rejected"}:
                raise ConflictError(
                    "Cannot change the posting medium for a published, archived, or rejected topic."
                )
            existing_article = self.editorial_repo.get_article_for_topic(website_id, topic_id)
            if existing_article is not None:
                if existing_article.status == "published":
                    raise ConflictError(
                        "Cannot change the posting medium of an already published article."
                    )
                existing_records = self.editorial_repo.list_publication_records(existing_article.id)
                if any(record.status == "published" for record in existing_records):
                    raise ConflictError(
                        "Cannot change the posting medium of an already published article."
                    )
                existing_jobs = self.editorial_repo.list_publication_jobs_for_article(
                    existing_article.id
                )
                if any(
                    job.status in {"queued", "processing", "verification_required"}
                    for job in existing_jobs
                ):
                    raise ConflictError(
                        "Cancel or wait for the active publication job before changing mediums."
                    )
            mediums = self._mediums()
            mediums.validate_assignment(
                requested_medium_id, website_id, expected_category="editorial"
            )
            new_medium_info = mediums.get_medium(requested_medium_id)
            new_reservation = mediums.reassign_reservation_medium(
                old_medium_id=topic.medium_id,
                reservation_id=topic.reservation_id,
                new_medium_id=requested_medium_id,
                website_id=website_id,
                topic_id=topic.id,
                post_type=topic.post_type or "backlink_post",
                scheduled_at=data.get("target_publish_at") or topic.target_publish_at,
            )
            data["medium_id"] = requested_medium_id
            data["reservation_id"] = new_reservation.id
            data["post_type"] = new_reservation.post_type
            data["target_platform"] = self._medium_platform(new_medium_info)
            data["target_publish_at"] = new_reservation.scheduled_at
            medium_reassigned = True
        if not medium_reassigned and getattr(topic, "medium_id", None) and topic.reservation_id:
            if "target_url" in data and str(data["target_url"]) != topic.target_url:
                raise ValidationAppError("The selected medium topic uses its approved target URL.")
            if "target_publish_at" in data and data["target_publish_at"] != topic.target_publish_at:
                new_publish_at = data["target_publish_at"]
                if new_publish_at is None:
                    raise ValidationAppError(
                        "Medium-assigned topics require a scheduled publication time."
                    )
                if new_publish_at < utc_now_naive() - timedelta(minutes=2):
                    raise ValidationAppError("Scheduled time must be in the present or future.")
                self._mediums().reschedule_reservation(
                    topic.medium_id,
                    topic.reservation_id,
                    new_publish_at,
                )
                self._sync_queued_publication_schedule(website_id, topic_id, new_publish_at)
            if data.get("status") in {"rejected", "archived"}:
                self._mediums().transition_reservation(
                    topic.medium_id,
                    topic.reservation_id,
                    "cancelled",
                )
        if data.get("secondary_keywords") is not None:
            data["secondary_keywords_json"] = data.pop("secondary_keywords")
        if "brief" in data:
            data["brief_json"] = data.pop("brief")
        if data.get("target_url"):
            data["target_url"] = str(data["target_url"])
        if ("title" in data or "focus_keyphrase" in data) and not getattr(topic, "medium_id", None):
            identity = data.get("focus_keyphrase", topic.focus_keyphrase)
            identity = identity or data.get("title", topic.title)
            if not normalize_keyword(identity):
                raise ValidationAppError(
                    "Enter a title or focus keyphrase with letters or numbers."
                )
            data["topic_hash"] = keyword_hash(str(identity))
            other = self.editorial_repo.get_topic_by_hash(website_id, data["topic_hash"])
            if other and other.id != topic.id:
                raise ConflictError(f"This keyword is already assigned to topic #{other.id}.")
        updated = self.editorial_repo.update_topic(topic, data)
        if previous_status != "approved" and updated.status == "approved":
            if is_blog_planner_topic(updated):
                self._trigger_approved_blog_generation(updated, user_id=user_id)
            self._trigger_telegraph_auto_pipeline(updated, user_id=user_id)
        return updated

    def _trigger_approved_blog_generation(
        self, topic: EditorialTopic, *, user_id: int | None
    ) -> None:
        if self.ai_generation_service is None:
            return
        article = self.create_article(topic.website_id, topic.id, user_id=user_id)
        if self.ai_generation_service._article_has_body(article):
            return
        try:
            self.ai_generation_service.enqueue_article_generation(
                topic.website_id,
                article.id,
                provider_id=None,
                user_id=user_id,
                ip_address=None,
                dispatch=True,
                trigger_type="editorial_approval",
                allow_localai_fallback=True,
            )
        except (AiProviderNotConfiguredError, ConflictError, ValidationAppError) as exc:
            raise ValidationAppError(
                f"The topic was approved, but automatic article generation could not start: {exc}"
            ) from exc

    def delete_topic(self, website_id: int, topic_id: int) -> None:
        topic = self.editorial_repo.get_topic(website_id, topic_id, for_update=True)
        if topic is None:
            raise NotFoundError(f"Editorial topic #{topic_id} not found.")
        self._delete_locked_topic(topic)

    def _delete_locked_topic(self, topic: EditorialTopic) -> None:
        if is_website_blog_topic(topic):
            raise ConflictError("Cancel the website blog from its article workspace.")
        if topic.status == "published":
            raise ConflictError(
                "Published editorial topics cannot be deleted; archive them instead."
            )
        article = self.editorial_repo.get_article_for_topic(topic.website_id, topic.id)
        if article is not None:
            if article.status == "published":
                raise ConflictError(
                    "Published articles cannot be deleted; archive the topic instead."
                )
            if any(
                job.status in {"queued", "processing", "verification_required"}
                for job in self.editorial_repo.list_publication_jobs_for_article(article.id)
            ):
                raise ConflictError(
                    "Wait for active article publishing jobs to finish before removing."
                )
            if any(
                rec.status == "published"
                for rec in self.editorial_repo.list_publication_records(article.id)
            ):
                raise ConflictError(
                    "Published articles cannot be deleted; archive the topic instead."
                )
        if getattr(topic, "medium_id", None) and topic.reservation_id:
            reservation_id = topic.reservation_id
            topic.reservation_id = None
            self._mediums().release_reservation(topic.medium_id, reservation_id)
        self.editorial_repo.delete_topic(topic, article=article)

    def reject_article(
        self, website_id: int, article_id: int, *, user_id: int | None = None
    ) -> None:
        """Permanently remove a rejected article and its topic/slot if not published."""
        article = self.editorial_repo.get_article(website_id, article_id, for_update=True)
        if article is None:
            raise NotFoundError(f"Editorial article #{article_id} not found.")
        topic = self.editorial_repo.get_topic(website_id, article.topic_id, for_update=True)
        if topic is not None and is_website_blog_topic(topic):
            from app.services.editorial.website_blog_publication import WebsiteBlogPublication

            WebsiteBlogPublication(self).cancel(
                website_id, article_id, user_id=user_id, reject=True
            )
            return
        if article.status == "published" or (topic is not None and topic.status == "published"):
            raise ConflictError("Published articles cannot be rejected or removed.")
        if any(
            rec.status == "published"
            for rec in self.editorial_repo.list_publication_records(article.id)
        ):
            raise ConflictError("Published articles cannot be rejected or removed.")
        jobs = self.editorial_repo.list_publication_jobs_for_article(article.id)
        for job in jobs:
            if job.status in {"processing", "verification_required", "completed"}:
                raise ConflictError(
                    "Wait for active or completed publication jobs before removing this article."
                )
        for job in jobs:
            if job.status == "queued":
                job.status = "cancelled"
                job.completed_at = utc_now_naive()
        if topic is not None and getattr(topic, "medium_id", None) and topic.reservation_id:
            reservation_id = topic.reservation_id
            topic.reservation_id = None
            self._mediums().release_reservation(topic.medium_id, reservation_id)
        if topic is not None:
            self.editorial_repo.delete_topic(topic, article=article)
        else:
            db = getattr(self.editorial_repo, "db", None)
            if db is not None:
                db.delete(article)
                db.commit()

    def generate_topic_brief(self, website_id: int, topic_id: int) -> EditorialTopic:
        topic = self.editorial_repo.get_topic(website_id, topic_id, for_update=True)
        if topic is None:
            raise NotFoundError(f"Editorial topic #{topic_id} not found.")
        if topic.status != "approved":
            raise ConflictError("Approve the editorial topic before generating its brief.")
        settings = self._settings_dict(website_id)
        focus = topic.focus_keyphrase or topic.title
        intent = topic.search_intent
        if intent == "unknown":
            intent = classify_search_intent(focus)
        outline = [
            f"Introduce {focus} and the reader's main question.",
            "Explain the key concepts using verified facts and examples.",
            "Cover practical steps or decision criteria.",
            "Summarize the main takeaways and next steps.",
        ]
        if topic.article_type == "content_update" and topic.target_url:
            outline.insert(0, "Review the existing target page and identify what needs updating.")
        brief = {
            **(topic.brief_json or {}),
            "source": "editorial_planner",
            "title": topic.title,
            "focus_keyphrase": focus,
            "secondary_keywords": list(topic.secondary_keywords_json or []),
            "search_intent": intent,
            "target_url": topic.target_url,
            "target_word_count": topic.estimated_word_count,
            "language": settings["primary_language"],
            "audience": settings["target_audience"],
            "target_country": settings["target_country"],
            "tone": settings["writing_tone"],
            "editorial_guidelines": settings["editorial_guidelines"],
            "internal_linking_requirements": settings["internal_linking_requirements"],
            "seo_preferences": settings["seo_preferences"],
            "required_disclaimers": settings["required_disclaimers"],
            "outline": outline,
        }
        return self.editorial_repo.update_topic(topic, {"brief_json": brief})

    @staticmethod
    def _validate_topic_transition(current: str, target: str) -> None:
        transitions = {
            "awaiting_source_update": {"planned", "archived", "rejected"},
            "idea": {
                "planned",
                "in_progress",
                "pending_review",
                "approved",
                "archived",
                "rejected",
            },
            "planned": {
                "idea",
                "in_progress",
                "pending_review",
                "approved",
                "archived",
                "rejected",
            },
            "in_progress": {"draft", "pending_review", "approved", "archived"},
            "draft": {"in_progress", "pending_review", "approved", "archived"},
            "pending_review": {"approved", "rejected", "in_progress"},
            "needs_review": {"approved", "archived", "rejected"},
            "approved": {"scheduled", "published", "needs_update", "archived"},
            "scheduled": {"approved", "published"},
            "published": {"needs_update", "archived"},
            "needs_update": {"in_progress", "draft", "archived"},
            "archived": {"idea"},
            "rejected": {"idea", "archived"},
        }
        if target != current and target not in transitions.get(current, set()):
            raise ConflictError(f"Editorial status cannot change from '{current}' to '{target}'.")

    def create_article(
        self, website_id: int, topic_id: int, *, user_id: int | None
    ) -> EditorialArticle:
        topic = self.editorial_repo.get_topic(website_id, topic_id)
        if topic is None:
            raise NotFoundError(f"Editorial topic #{topic_id} not found.")
        if topic.status not in {"approved", "needs_review", "awaiting_source_update"}:
            raise ConflictError("Approve the editorial topic before creating an article.")
        existing = self.editorial_repo.get_article_for_topic(website_id, topic_id)
        if topic.status != "approved" and existing is None:
            raise ConflictError("Approve the editorial topic before creating an article.")
        if existing is not None and topic.status == "awaiting_source_update":
            return existing
        article = existing or self.editorial_repo.save_article(
            None,
            {
                "website_id": website_id,
                "topic_id": topic_id,
                "title": topic.title,
                "slug": self._slug(topic.title),
                "focus_keyphrase": topic.focus_keyphrase,
                "secondary_keywords_json": list(topic.secondary_keywords_json or []),
                "seo_title": topic.title[:255],
                "meta_description": "",
                "body_html": "",
                "body_markdown": "",
                "status": "draft",
                "featured_media_id": None,
            },
            user_id=user_id,
            change_note="Article workspace created",
        )
        if getattr(topic, "source_item_id", None):
            item = self.editorial_repo.get_source_item(topic.source_item_id)
            if item is not None and not any(
                source.source_url == item.source_url
                for source in self.editorial_repo.list_sources(article.id)
            ):
                share = (topic.brief_json or {}).get("source_mode") == "share_original"
                self.editorial_repo.add_source(
                    {
                        "article_id": article.id,
                        "source_hash": hashlib.sha256(item.source_url.encode()).hexdigest(),
                        "source_url": item.source_url,
                        "title": item.title,
                        "published_at": item.published_at,
                        "retrieved_at": item.retrieved_at,
                        "extracted_text": "" if share else item.extracted_text[:12000],
                        "reference_notes": "Verify the source facts and use your own words.",
                    }
                )
        if getattr(topic, "post_type", None) != "random_post" and getattr(
            topic, "target_url", None
        ):
            target_url = str(topic.target_url).strip()
            existing_links = self.editorial_repo.list_links(article.id)
            if target_url and not any(
                (link.target_url or "").strip().rstrip("/").casefold()
                == target_url.rstrip("/").casefold()
                for link in existing_links
            ):
                anchors = (
                    (getattr(topic, "brief_json", None) or {}).get("approved_anchor_text") or []
                )
                anchor_text = (
                    str(anchors[0]).strip()
                    if anchors and str(anchors[0]).strip()
                    else (topic.focus_keyphrase or topic.title or target_url)
                )[:255]
                self.editorial_repo.save_link(
                    {
                        "article_id": article.id,
                        "target_website_content_id": getattr(topic, "target_content_id", None),
                        "target_url": target_url,
                        "anchor_text": anchor_text,
                        "link_type": "internal",
                        "rel_attribute": None,
                        "status": "approved",
                        "evidence_json": {
                            "source": "topic_target_url",
                            "post_type": getattr(topic, "post_type", None) or "article",
                        },
                    }
                )
        return article

    def list_articles(
        self,
        website_id: int,
        *,
        scope: str | None = None,
        medium_id: int | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, Any]:
        self._website(website_id)
        rows = self.editorial_repo.list_articles(website_id, limit=1000)
        if scope in {"website", "medium"} or medium_id is not None:
            topics_by_id = self._topics_by_id_if_needed(website_id, rows)
            filtered: list[Any] = []
            for row in rows:
                row_medium_id = self._article_medium_id(row, topics_by_id)
                if scope == "website" and row_medium_id is not None:
                    continue
                if scope == "medium" and row_medium_id is None:
                    continue
                if medium_id is not None and row_medium_id != medium_id:
                    continue
                filtered.append(row)
            rows = filtered
        first = (page - 1) * page_size
        total = len(rows)
        return {
            "items": rows[first : first + page_size],
            "meta": PaginationMeta(
                page=page,
                page_size=page_size,
                total_items=total,
                total_pages=(total + page_size - 1) // page_size if total else 0,
            ),
        }

    def get_article(self, website_id: int, article_id: int) -> EditorialArticle:
        article = self.editorial_repo.get_article(website_id, article_id)
        if article is None:
            raise NotFoundError(f"Editorial article #{article_id} not found.")
        return article

    def generate_article_image(
        self,
        website_id: int,
        article_id: int,
        *,
        prompt: str | None = None,
        target: str = "featured",
        alt_text: str | None = None,
        user_id: int | None = None,
    ) -> dict[str, Any]:
        """Generate a featured or inline posting image for an editorial medium article."""
        self._website(website_id)
        article = self.editorial_repo.get_article(website_id, article_id, for_update=True)
        if article is None:
            raise NotFoundError(f"Editorial article #{article_id} not found.")
        topic = (
            self.editorial_repo.get_topic(website_id, article.topic_id)
            if getattr(article, "topic_id", None)
            else None
        )
        if topic is None:
            raise NotFoundError(f"Editorial topic for article #{article_id} not found.")

        medium = None
        if getattr(topic, "medium_id", None) is not None and self.medium_service is not None:
            with suppress(NotFoundError):
                medium = self.medium_service.get_medium(topic.medium_id)
        destination_context = None
        dest_fn = getattr(self.editorial_repo, "destination_instructions", None)
        if medium is None and callable(dest_fn) and getattr(topic, "medium_id", None) is not None:
            destination_context = dest_fn(topic)

        if not is_editorial_medium_article(
            topic, medium=medium, destination_context=destination_context
        ):
            raise ConflictError(
                "AI image generation is only available for editorial mediums and articles."
            )
        if article.status in {"published", "archived"}:
            raise ConflictError("Published or archived articles cannot be modified.")

        image_service = self.image_generation_service or getattr(
            self.ai_generation_service, "image_generation_service", None
        )
        if image_service is None:
            raise AiProviderNotConfiguredError(
                "Set an active Gemini provider as the default to generate images."
            )
        if not self.settings.app_encryption_key.strip():
            raise AiProviderNotConfiguredError(
                "Configure APP_ENCRYPTION_KEY before generating public article images."
            )

        clean_title = (article.title or topic.title or "Editorial article").strip()
        if target == "inline":
            resolved_prompt = (
                prompt.strip()[:1500]
                if prompt is not None and prompt.strip()
                else build_editorial_inline_image_prompt(
                    heading=(alt_text or clean_title),
                    title=clean_title,
                )
            )
            image_context = "inline editorial article image"
            resolved_alt = (alt_text or f"Illustration for {clean_title}").strip()[:255]
        else:
            resolved_prompt = build_editorial_featured_image_prompt(
                title=clean_title,
                focus_keyphrase=article.focus_keyphrase or getattr(topic, "focus_keyphrase", ""),
                meta_description=article.meta_description or "",
                custom_prompt=prompt,
            )
            image_context = "featured editorial article image"
            resolved_alt = (alt_text or f"Featured image for {clean_title}").strip()[:255]

        asset = image_service.generate_for_website(
            website_id=website_id,
            prompt=resolved_prompt,
            image_context=image_context,
            alt_text=resolved_alt,
            task_type="editorial_image_generation",
        )
        public_url = editorial_media_url(self.settings, asset.id)
        featured_media_id = getattr(article, "featured_media_id", None)
        if target == "featured":
            saved = self.editorial_repo.save_article(
                article,
                {"featured_media_id": asset.id},
                user_id=user_id,
                change_note="Generated featured image for posting",
            )
            featured_media_id = saved.featured_media_id
        return {
            "media": MediaService.to_response(asset),
            "public_url": public_url,
            "featured_media_id": featured_media_id,
            "target": target,
        }

    def save_article(
        self,
        website_id: int,
        article_id: int,
        data: dict[str, Any],
        *,
        user_id: int | None,
    ) -> EditorialArticle:
        article = self.editorial_repo.get_article(website_id, article_id, for_update=True)
        if article is None:
            raise NotFoundError(f"Editorial article #{article_id} not found.")
        title = str(data["title"]).strip()
        if not title:
            raise ValidationAppError("Enter an article title before saving.")
        body_html = sanitize_article_html(str(data.get("body_html") or ""))
        body_markdown = str(data.get("body_markdown") or "").strip()
        if body_html:
            body_markdown = markdownify(body_html, heading_style="ATX").strip()
        seo_title = str(data.get("seo_title") or "").strip()
        meta_description = str(data.get("meta_description") or "").strip()
        primary = str(data.get("focus_keyphrase") or "").strip()
        managed = is_website_blog_topic(getattr(article, "topic", None))
        if managed:
            if article.status in {"published", "archived"}:
                raise ConflictError("Published or cancelled website blogs cannot be edited.")
            if body_markdown:
                heading, _, remainder = body_markdown.partition("\n")
                if re.match(r"^#[ \t]+\S", heading):
                    body_markdown = remainder.lstrip()
                body_markdown = f"# {title}\n\n{body_markdown}"
                body_html = render_blog_body(body_markdown, website_blog=True)
        active_bans = banned_words_for_repository(self.editorial_repo)
        violations = check_article(
            active_bans, title=title, seo_title=seo_title, meta_description=meta_description,
            body_html=body_html, body_markdown=body_markdown,
        )
        previous_bans = getattr(article, "banned_word_violations_json", None) or []
        if any(item["section"] == "Primary keyword" for item in previous_bans):
            violations.extend(active_bans.check_keyword(primary))
        content_fields = (
            "title",
            "slug",
            "focus_keyphrase",
            "secondary_keywords_json",
            "seo_title",
            "meta_description",
            "body_html",
            "body_markdown",
            "featured_media_id",
        )
        changed = any(
            getattr(article, key)
            != data.get("secondary_keywords" if key == "secondary_keywords_json" else key)
            for key in content_fields
            if ("secondary_keywords" in data if key == "secondary_keywords_json" else key in data)
        )
        status = data.get("status", article.status)
        if changed and article.status in {"approved", "scheduled"}:
            status = "draft"
        request_status = data.get("status")
        if request_status == "approved":
            raise ValidationAppError("Use the explicit article approval action.")
        if request_status == "awaiting_source_update" and article.status != request_status:
            raise ValidationAppError("Only source validation can mark a draft as waiting.")
        slot = None
        if managed:
            from app.services.editorial.website_blog_publication import WebsiteBlogPublication
            from app.services.editorial.weekly_blog_service import keyword_identity

            workflow = WebsiteBlogPublication(self)
            slot = workflow.repo.slot_for_article(website_id, article_id, lock=True)
            if slot is None or keyword_identity(primary) != keyword_identity(slot.keyword):
                raise ValidationAppError(
                    "Keep the reserved keyword or cancel and plan a replacement."
                )
            if request_status == "archived":
                raise ConflictError("Use Cancel or Reject to release the website blog reservation.")
            changed = changed or article.body_markdown != body_markdown
            if slot.approved_revision_id:
                if changed or violations:
                    workflow.invalidate_approval(slot)
                    status = "draft"
                else:
                    status = article.status
        generation = getattr(article, "blog_generation_json", None)
        if status != "archived":
            if article.status == "awaiting_source_update":
                # Saving metadata on an empty draft must leave the explicit retry available.
                status = "needs_review" if body_markdown else "awaiting_source_update"
            elif violations or (generation and generation.get("issues")):
                status = "needs_review"
            elif status == "needs_review" and previous_bans:
                status = "draft"
        if not managed and article.status == "scheduled" and status != "scheduled":
            self._cancel_planned_publication(article.id)
        saved = self.editorial_repo.save_article(
            article,
            {
                "title": title,
                "slug": self._slug(str(data.get("slug") or title)),
                "focus_keyphrase": primary,
                "secondary_keywords_json": list(data.get("secondary_keywords") or []),
                "seo_title": seo_title,
                "meta_description": meta_description,
                "body_html": body_html,
                "body_markdown": body_markdown,
                "status": status,
                "featured_media_id": data.get("featured_media_id"),
                "banned_word_violations_json": violations,
            },
            user_id=user_id,
            change_note=data.get("change_note"),
            **({"commit": False} if managed else {}),
        )
        if slot is not None:
            if body_markdown and not slot.approved_revision_id and self.ai_generation_service:
                state = dict(saved.blog_generation_json or {})
                issues = BlogGenerationWorkflow(self.ai_generation_service).validate_saved(
                    self._website(website_id), saved, saved.topic, state,
                )
                saved.blog_generation_json = {**state, "issues": issues}
                saved.status = "needs_review" if issues or violations else "draft"
                slot.reservation_status = "needs_review" if issues or violations else "in_progress"
                slot.error_message = None
            self.editorial_repo.db.commit()
        return saved

    def _cancel_planned_publication(self, article_id: int) -> None:
        for queued in self.editorial_repo.list_publication_jobs_for_article(article_id):
            if not (queued.result_json or {}).get("approved_revision_id"):
                continue
            job = self.editorial_repo.get_publication_job(queued.id, for_update=True)
            if job is None:
                continue
            if job.status in {"processing", "verification_required"}:
                raise ConflictError("Verify the publication outcome before editing this article.")
            if job.status == "queued":
                job.status = "cancelled"
                job.completed_at = utc_now_naive()
                record = self.editorial_repo.get_publication_record_by_idempotency_key(
                    job.idempotency_key
                )
                if record and record.status == "queued":
                    record.status = "cancelled"

    def _telegraph_auto_profile(self, topic: EditorialTopic) -> Any | None:
        medium_id = getattr(topic, "medium_id", None)
        get_profile = getattr(self.editorial_repo, "get_profile_for_medium", None)
        if not medium_id or get_profile is None:
            return None
        profile = get_profile(medium_id)
        if (
            profile is None
            or profile.platform != "telegraph"
            or not profile.enabled
            or profile.connection_status != "connected"
            or not bool(getattr(profile, "auto_publish_enabled", False))
        ):
            return None
        return profile

    def _trigger_telegraph_auto_pipeline(
        self, topic: EditorialTopic, *, user_id: int | None
    ) -> None:
        profile = self._telegraph_auto_profile(topic)
        if profile is None:
            return
        from app.services.ai.exceptions import AiProviderNotConfiguredError

        article = self.create_article(topic.website_id, topic.id, user_id=user_id)
        has_body = bool(
            BeautifulSoup(
                article.body_html or article.body_markdown or "", "html.parser"
            ).get_text(" ", strip=True)
        )
        scheduled_at = topic.target_publish_at or utc_now_naive()
        if has_body:
            if article.status == "draft":
                self.approve_article(topic.website_id, article.id, user_id=user_id)
            elif article.status == "approved":
                self._maybe_enqueue_article_auto_publish(article, topic=topic, profile=profile)
            return
        if self.ai_generation_service is None:
            return
        try:
            self.ai_generation_service.enqueue_article_generation(
                topic.website_id,
                article.id,
                provider_id=None,
                user_id=user_id,
                ip_address=None,
                dispatch=True,
                trigger_type="auto_plan",
                auto_approve=True,
                auto_publish_profile_id=profile.id,
                scheduled_publish_at=scheduled_at,
                allow_localai_fallback=True,
            )
        except (AiProviderNotConfiguredError, ConflictError, ValidationAppError):
            return

    def _sync_queued_publication_schedule(
        self, website_id: int, topic_id: int, new_publish_at: datetime
    ) -> None:
        list_jobs = getattr(self.editorial_repo, "list_publication_jobs_for_article", None)
        update_job = getattr(self.editorial_repo, "update_publication_job", None)
        if list_jobs is None or update_job is None:
            return
        article = self.editorial_repo.get_article_for_topic(website_id, topic_id)
        if article is None:
            return
        target = new_publish_at.replace(microsecond=0)
        is_future = target > utc_now_naive()
        get_record = getattr(
            self.editorial_repo, "get_publication_record_by_idempotency_key", None
        )
        update_record = getattr(self.editorial_repo, "update_publication_record", None)
        for job in list_jobs(article.id):
            if job.status != "queued" or job.requested_status != "publish":
                continue
            job = self.editorial_repo.get_publication_job(job.id, for_update=True)
            if not job or job.status != "queued":
                raise ConflictError("The publication has started. Refresh its status.")
            result_json = dict(job.result_json or {})
            if result_json.get("website_blog"):
                continue
            result_json["stage"] = "scheduled" if is_future else "queued"
            result_json["scheduled_at"] = target.isoformat() if is_future else None
            update_job(
                job,
                {"available_at": target, "result_json": result_json},
                commit=False,
            )
            if get_record is not None and update_record is not None:
                record = get_record(job.idempotency_key)
                if record is not None and record.status == "queued":
                    update_record(
                        record,
                        {
                            "publication_type": "scheduled" if is_future else "immediate",
                            "scheduled_at": target if is_future else None,
                        },
                        commit=False,
                    )

    def _maybe_enqueue_article_auto_publish(
        self,
        article: EditorialArticle,
        *,
        topic: EditorialTopic | None = None,
        profile: Any | None = None,
    ) -> None:
        if self.article_publishing_service is None or article.status != "approved":
            return
        get_topic = getattr(self.editorial_repo, "get_topic", None)
        resolved_topic = topic or (
            get_topic(article.website_id, article.topic_id)
            if get_topic and getattr(article, "topic_id", None)
            else None
        )
        if resolved_topic is None:
            return
        resolved_profile = profile or self._telegraph_auto_profile(resolved_topic)
        if resolved_profile is None:
            return
        scheduled_at = resolved_topic.target_publish_at or utc_now_naive()
        try:
            self.article_publishing_service.enqueue_publication(
                article.website_id,
                article.id,
                resolved_profile.id,
                requested_status="publish",
                available_at=scheduled_at,
                dispatch=scheduled_at <= utc_now_naive(),
            )
        except (ConflictError, ValidationAppError, NotFoundError):
            return

    def _planned_publication(self, article: EditorialArticle) -> tuple[int, datetime] | None:
        """An explicit draft approval can schedule only the destination assigned to its plan."""
        publisher = self.article_publishing_service
        if publisher is None:
            return None
        topic = self.editorial_repo.get_topic(article.website_id, article.topic_id)
        when = getattr(topic, "target_publish_at", None)
        if when is None:
            return None
        if topic.medium_id:
            profile = self.editorial_repo.get_profile_for_medium(topic.medium_id)
            if not profile or not profile.enabled:
                return None
            profile_id = profile.id
        else:
            profile_id = self.editorial_repo.website_blog_profile_id(article.website_id)
            if profile_id is None:
                return None
            if not publisher.is_website_blog_profile_ready(article.website_id, profile_id):
                raise ConflictError("Verify the website CMS profile or select manual posting.")
        return profile_id, when

    def approve_article(
        self, website_id: int, article_id: int, *, user_id: int | None,
        scheduled_at: datetime | None = None,
    ) -> EditorialArticle:
        existing = self.editorial_repo.get_article(website_id, article_id)
        if existing and is_website_blog_topic(getattr(existing, "topic", None)):
            from app.services.editorial.website_blog_publication import WebsiteBlogPublication

            return WebsiteBlogPublication(self).approve(
                website_id, article_id, user_id=user_id, scheduled_at=scheduled_at,
            )
        article = self.editorial_repo.get_article(website_id, article_id, for_update=True)
        if article is None:
            raise NotFoundError(f"Editorial article #{article_id} not found.")
        if article.status not in {"pending_review", "draft", "needs_review"}:
            raise ConflictError(f"Article cannot be approved while it is '{article.status}'.")
        self._validate_article_match(article, scheduled_at)
        body = article.body_html or article.body_markdown
        if not BeautifulSoup(body, "html.parser").get_text(" ", strip=True):
            raise ValidationAppError("Add article content before approving it.")
        violations = self._article_banned_words(article)
        if violations:
            self.editorial_repo.save_article(
                article, {"status": "needs_review", "banned_word_violations_json": violations},
                user_id=user_id,
            )
            raise ValidationAppError(" ".join(banned_word_messages(violations)))
        updates = {
            **_article_snapshot(article), "status": "approved", "banned_word_violations_json": [],
        }
        generation = getattr(article, "blog_generation_json", None)
        if generation and self.ai_generation_service is not None:
            topic = self.editorial_repo.get_topic(website_id, article.topic_id)
            if topic is not None and getattr(topic, "medium_id", None) is None:
                if topic.status == "needs_review":
                    raise ValidationAppError("Resolve the Blog Planner issues before approval.")
                issues = BlogGenerationWorkflow(self.ai_generation_service).validate_saved(
                    self._website(website_id), article, topic, generation,
                )
                if issues:
                    self.editorial_repo.save_article(article, {
                        "status": "needs_review",
                        "blog_generation_json": {**generation, "issues": issues},
                    }, user_id=user_id)
                    raise ValidationAppError(" ".join(issues))
                updates["blog_generation_json"] = {**generation, "issues": []}
            elif topic is not None:
                updates["blog_generation_json"] = {**generation, "issues": []}
        target = self._planned_publication(article)
        saved = self.editorial_repo.save_article(
            article,
            updates,
            user_id=user_id,
            change_note="Article approved",
            commit=target is None,
        )
        if target is not None:
            profile_id, planned_at = target
            revision_id = self.editorial_repo.latest_article_revision_id(saved.id)
            if not revision_id or self.article_publishing_service is None:
                raise ConflictError("The approved article revision could not be recorded.")
            self.article_publishing_service.enqueue_publication(
                website_id, article_id, profile_id, requested_status="publish",
                available_at=planned_at, dispatch=False, approval_revision_id=revision_id,
            )
        return saved

    def _validate_article_match(
        self,
        article: EditorialArticle,
        scheduled_at: datetime | None = None,
        *,
        rescheduling: bool = False,
        manual: bool = False,
    ) -> None:
        """Approval and manual publication do not go through the publishing worker."""
        from app.services.editorial.website_blog_publication import (
            has_match_reference,
            reference_issues,
        )

        topic = getattr(article, "topic", None)
        if topic is None:
            return
        if not rescheduling and getattr(topic, "status", None) == "awaiting_source_update":
            raise ConflictError(MATCH_REVIEW_MESSAGE)
        medium_match = getattr(topic, "medium_id", None) and (
            getattr(topic, "brief_json", None) or {}
        ).get("match_content_hash")
        if not medium_match and not has_match_reference(article):
            return
        if manual and article.status != "approved":
            raise ConflictError("Approve the article before recording a match preview.")
        when = ensure_utc(scheduled_at if rescheduling else scheduled_at or topic.target_publish_at)
        if when is None:
            raise ConflictError("Choose a publication time for this match.")
        when = max(when.replace(tzinfo=None), utc_now_naive())
        if medium_match:
            valid = self.editorial_repo.topic_reference_is_current(topic, publication_at=when)
        else:
            valid = not reference_issues(
                article, article.blog_generation_json or {},
                as_of=when, repository=self.editorial_repo,
            )
        if not valid:
            if manual:
                self.editorial_repo.save_article(
                    article, {"status": "needs_review"}, user_id=None,
                    change_note=MATCH_REVIEW_MESSAGE,
                )
            raise ConflictError(MATCH_REVIEW_MESSAGE, code="MATCH_REVIEW_REQUIRED")

    def _article_banned_words(self, article: EditorialArticle) -> list[dict[str, Any]]:
        active_bans = banned_words_for_repository(self.editorial_repo)
        violations = check_article(
            active_bans, title=article.title, seo_title=article.seo_title,
            meta_description=article.meta_description, body_html=article.body_html,
            body_markdown=article.body_markdown,
        )
        if any(
            item["section"] == "Primary keyword"
            for item in getattr(article, "banned_word_violations_json", None) or []
        ):
            violations.extend(active_bans.check_keyword(article.focus_keyphrase))
        return violations

    def validate_article(self, website_id: int, article_id: int) -> dict[str, Any]:
        website = self._website(website_id)
        article = self.editorial_repo.get_article(website_id, article_id)
        if article is None:
            raise NotFoundError(f"Editorial article #{article_id} not found.")
        topic = (
            self.editorial_repo.get_topic(website_id, article.topic_id)
            if article.topic_id
            else None
        )
        is_random = getattr(topic, "post_type", None) == "random_post"
        result = validate_article_seo(
            title=article.title,
            seo_title=article.seo_title,
            meta_description=article.meta_description,
            body_html=article.body_html or article.body_markdown,
            focus_keyphrase=article.focus_keyphrase,
            secondary_keywords=list(article.secondary_keywords_json or []),
            website_domain="" if is_random else website.domain,
            settings=self._settings_dict(website_id),
            include_internal_links_check=not is_random,
        )
        result["banned_word_violations"] = self._article_banned_words(article)
        generation = getattr(article, "blog_generation_json", None)
        if generation and self.ai_generation_service is not None:
            if topic is not None and topic.status == "needs_review":
                result["generation_issues"] = generation.get("issues", [])
            elif topic is not None:
                result["generation_issues"] = BlogGenerationWorkflow(
                    self.ai_generation_service,
                ).validate_saved(website, article, topic, generation)
        return result

    def list_revisions(self, website_id: int, article_id: int) -> list[Any]:
        if self.editorial_repo.get_article(website_id, article_id) is None:
            raise NotFoundError(f"Editorial article #{article_id} not found.")
        return self.editorial_repo.list_article_revisions(article_id)

    def add_source(
        self,
        website_id: int,
        article_id: int,
        *,
        source_url: str | None,
        reference_notes: str | None,
    ) -> Any:
        article = self.editorial_repo.get_article(website_id, article_id)
        if article is None:
            raise NotFoundError(f"Editorial article #{article_id} not found.")
        source_text = ""
        title = ""
        publisher = None
        retrieved_at = None
        if source_url:
            try:
                response = self.fetcher.fetch(
                    source_url,
                    accept="text/html,text/plain;q=0.9",
                    max_bytes=self.settings.scanner_max_response_bytes,
                    timeout_seconds=self.settings.scanner_request_timeout_seconds,
                    stop_on_redirect=False,
                )
            except SSRFBlockedError as exc:
                raise ValidationAppError(
                    "The reference URL was blocked by outbound URL policy."
                ) from exc
            except ScannerError as exc:
                raise ValidationAppError("The reference could not be retrieved safely.") from exc
            parsed = BeautifulSoup(response.text, "html.parser")
            title = parsed.title.get_text(" ", strip=True)[:500] if parsed.title else ""
            publisher = urlparse(response.final_url).hostname
            extracted = trafilatura.extract(
                response.text, include_comments=False, include_tables=True
            )
            source_text = (extracted or parsed.get_text(" ", strip=True))[:6000]
            retrieved_at = utc_now_naive()
        notes = (reference_notes or "").strip()[:4000] or None
        identity = source_url or f"{article_id}:{notes}"
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        existing = self.editorial_repo.list_sources(article_id)
        if any(row.source_hash == digest for row in existing):
            raise ConflictError("This research source is already attached to the article.")
        return self.editorial_repo.add_source(
            {
                "article_id": article_id,
                "source_hash": digest,
                "source_url": source_url,
                "title": title,
                "publisher": publisher,
                "retrieved_at": retrieved_at,
                "extracted_text": source_text,
                "reference_notes": notes,
            }
        )

    def list_sources(self, website_id: int, article_id: int) -> list[Any]:
        if self.editorial_repo.get_article(website_id, article_id) is None:
            raise NotFoundError(f"Editorial article #{article_id} not found.")
        return self.editorial_repo.list_sources(article_id)

    def recommend_internal_links(self, website_id: int, article_id: int) -> list[Any]:
        article = self.editorial_repo.get_article(website_id, article_id)
        if article is None:
            raise NotFoundError(f"Editorial article #{article_id} not found.")
        reuse = KeywordReuseService(
            keyword_approval_repo=self.keyword_repo,
            content_repo=self.content_repo,
            website_repo=self.website_repo,
        )
        phrases = [
            article.title,
            article.focus_keyphrase,
            *list(article.secondary_keywords_json or []),
        ]
        candidates = reuse.find_relevant_internal_links(
            website_id=website_id,
            exclude_content_id=0,
            query_phrases=phrases,
            limit=5,
        )
        existing_keywords, _total = self.keyword_repo.list_approved_keyword_entries(
            page=1,
            page_size=100,
            website_id=website_id,
            approved_only=True,
            exclude_backlink_excluded=True,
        )
        id_by_url = {content.canonical_url: content.id for content, _kw, _ap in existing_keywords}
        topic = (
            self.editorial_repo.get_topic(website_id, article.topic_id)
            if article.topic_id
            else None
        )
        skip_self_url = (
            topic.target_url.rstrip("/").casefold()
            if (
                topic is not None
                and topic.target_url
                and getattr(topic, "article_type", None) == "content_update"
            )
            else None
        )
        seen_urls: set[str] = set()
        saved = []

        def _append_link(
            *,
            target_url: str,
            anchor_text: str,
            content_id: int | None,
            focus_kw: str,
            status_val: str = "suggested",
        ) -> None:
            norm_url = target_url.strip().rstrip("/").casefold()
            if (
                not norm_url
                or norm_url in seen_urls
                or (skip_self_url and norm_url == skip_self_url)
            ):
                return
            seen_urls.add(norm_url)
            saved.append(
                self.editorial_repo.save_link(
                    {
                        "article_id": article_id,
                        "target_website_content_id": content_id,
                        "target_url": target_url.strip(),
                        "anchor_text": anchor_text.strip()[:255] or target_url.strip(),
                        "link_type": "internal",
                        "rel_attribute": None,
                        "status": status_val,
                        "evidence_json": {
                            "source": "approved_keyword_mapping",
                            "focus_keyphrase": focus_kw,
                            "notice": "Review relevance and approve before inserting this link.",
                        },
                    }
                )
            )

        # Include topic's dedicated backlink target first when applicable.
        if (
            topic is not None
            and getattr(topic, "post_type", None) == "backlink_post"
            and topic.target_url
        ):
            anchors = (getattr(topic, "brief_json", None) or {}).get("approved_anchor_text") or []
            anchor = (
                str(anchors[0]).strip()
                if anchors and str(anchors[0]).strip()
                else (topic.focus_keyphrase or topic.title or topic.target_url)
            )
            _append_link(
                target_url=str(topic.target_url),
                anchor_text=anchor,
                content_id=getattr(topic, "target_content_id", None)
                or id_by_url.get(str(topic.target_url)),
                focus_kw=topic.focus_keyphrase or "",
                status_val="approved",
            )

        for item in candidates:
            if len(saved) >= 5:
                break
            target_url = str(item["url"])
            _append_link(
                target_url=target_url,
                anchor_text=str(item["recommended_anchor"]),
                content_id=id_by_url.get(target_url),
                focus_kw=str(item.get("focus_keyphrase") or ""),
            )

        # If token-overlap candidates are sparse, backfill from approved pages (homepage first).
        if len(saved) < 5:
            for content, kw, _ap in existing_keywords:
                if len(saved) >= 5:
                    break
                anchors = list(kw.anchor_text_variations_json or [])
                anchor = (
                    str(anchors[0]).strip()
                    if anchors and str(anchors[0]).strip()
                    else (kw.focus_keyphrase or content.title or content.canonical_url)
                )
                _append_link(
                    target_url=content.canonical_url or content.url,
                    anchor_text=anchor,
                    content_id=content.id,
                    focus_kw=kw.focus_keyphrase or "",
                )
        logger.info(
            "Recommended %s internal link(s) for article #%s on website #%s",
            len(saved),
            article_id,
            website_id,
            extra={
                "structured_extra": {
                    "website_id": website_id,
                    "article_id": article_id,
                    "recommended_links": len(saved),
                }
            },
        )
        return saved

    def list_links(self, website_id: int, article_id: int) -> list[Any]:
        if self.editorial_repo.get_article(website_id, article_id) is None:
            raise NotFoundError(f"Editorial article #{article_id} not found.")
        return self.editorial_repo.list_links(article_id)

    def list_publication_records(self, website_id: int, article_id: int) -> list[Any]:
        if self.editorial_repo.get_article(website_id, article_id) is None:
            raise NotFoundError(f"Editorial article #{article_id} not found.")
        return self.editorial_repo.list_publication_records(article_id)

    def record_manual_publication(
        self,
        website_id: int,
        article_id: int,
        published_url: str,
        *,
        user_id: int | None,
    ) -> Any:
        article = self.editorial_repo.get_article(website_id, article_id)
        if article is None:
            raise NotFoundError(f"Editorial article #{article_id} not found.")
        if is_website_blog_topic(getattr(article, "topic", None)):
            from app.services.editorial.website_blog_publication import WebsiteBlogPublication

            return WebsiteBlogPublication(self).record_manual(
                website_id, article_id, published_url.strip(), user_id=user_id,
            )
        normalized_url = published_url.strip()
        identity = hashlib.sha256(f"{article_id}:{normalized_url}".encode()).hexdigest()
        for record in self.editorial_repo.list_publication_records(article_id):
            if record.idempotency_key == identity:
                raise ConflictError("This published URL is already recorded for the article.")
        topic_id = getattr(article, "topic_id", None)
        topic = self.editorial_repo.get_topic(website_id, topic_id) if topic_id else None
        medium_id = getattr(topic, "medium_id", None)
        if not medium_id:
            self._validate_article_match(article, manual=True)
        else:
            if article.status != "approved" or not topic.reservation_id:
                raise ConflictError("Approve the article and reserve its medium slot first.")
            if getattr(topic, "post_type", None) == "random_post":
                if (topic.brief_json or {}).get("match_content_hash"):
                    self._validate_article_match(article, manual=True)
                elif not self.editorial_repo.topic_reference_is_current(
                    topic, publication_at=utc_now_naive(),
                ):
                    raise ConflictError(MATCH_REVIEW_MESSAGE)
            self._mediums().validate_assignment(
                medium_id, website_id, expected_category="editorial"
            )
            self._mediums().transition_reservation(
                medium_id,
                topic.reservation_id,
                "published",
                published_url=normalized_url,
                published_at=utc_now_naive(),
            )
        record = self.editorial_repo.create_publication_record(
            {
                "article_id": article_id,
                "medium_id": medium_id,
                "profile_id": None,
                "job_id": None,
                "idempotency_key": identity,
                "platform": "manual",
                "external_id": None,
                "published_url": normalized_url,
                "status": "published",
                "api_verified": False,
                "administrator_reported": True,
                "published_at": utc_now_naive(),
                "response_json": {
                    "verification": "administrator_reported",
                    "notice": "The application has not independently verified this URL.",
                    "reported_by": user_id,
                },
            }
        )
        if article.status != "published":
            self.editorial_repo.save_article(
                article,
                {**_article_snapshot(article), "status": "published"},
                user_id=user_id,
                change_note="Administrator recorded manual publication",
            )
        return record

    def check_keyword_usage(
        self,
        website_id: int,
        keyword: str,
        *,
        exclude_article_id: int | None = None,
        exclude_topic_id: int | None = None,
        scope: str | None = None,
    ) -> dict[str, Any]:
        website = self._website(website_id)
        cleaned = " ".join(keyword.split()).strip()
        normalized = normalize_keyword(cleaned)
        if not cleaned or not normalized:
            raise ValidationAppError("Enter a keyword to check.")

        matches: list[dict[str, Any]] = []
        seen_matches: set[tuple[str, int | None, str | None, str]] = set()

        def record_match(
            *,
            source: str,
            label: str,
            matched_keyword: str,
            item_id: int | None = None,
            title: str | None = None,
            url: str | None = None,
            status_val: str | None = None,
        ) -> None:
            sig = (source, item_id, url, normalize_keyword(matched_keyword))
            if sig in seen_matches:
                return
            seen_matches.add(sig)
            matches.append(
                {
                    "source": source,
                    "label": label,
                    "id": item_id,
                    "title": title,
                    "url": url,
                    "status": status_val,
                    "matched_keyword": matched_keyword,
                }
            )

        # 1. Website manual keyword_bank
        for phrase in getattr(website, "keyword_bank", None) or []:
            if normalize_keyword(str(phrase)) == normalized:
                record_match(
                    source="keyword_bank",
                    label="Keyword Bank",
                    title=getattr(website, "name", None),
                    matched_keyword=str(phrase).strip(),
                )

        # 2. Website extracted/approved content keywords
        db = getattr(self.editorial_repo, "db", None)
        if db is not None:
            from app.models.blog_generation import WebsiteBlogSlot
            from app.models.content_keyword import ContentKeyword
            from app.models.website_content import WebsiteContent

            content_rows = db.execute(
                select(
                    WebsiteContent.id,
                    WebsiteContent.title,
                    WebsiteContent.url,
                    WebsiteContent.status,
                    WebsiteContent.keywords,
                    ContentKeyword.focus_keyphrase,
                    ContentKeyword.secondary_keywords_json,
                )
                .outerjoin(
                    ContentKeyword,
                    ContentKeyword.website_content_id == WebsiteContent.id,
                )
                .where(
                    WebsiteContent.website_id == website_id,
                    WebsiteContent.is_excluded.is_(False),
                )
            ).all()
            for cid, ctitle, curl, cstatus, ckeywords, focus_kw, sec_kws in content_rows:
                candidates_for_row: list[str] = []
                if focus_kw:
                    candidates_for_row.append(str(focus_kw))
                for kw in sec_kws or []:
                    candidates_for_row.append(str(kw))
                for kw in ckeywords or []:
                    candidates_for_row.append(str(kw))
                for candidate_kw in candidates_for_row:
                    if normalize_keyword(candidate_kw) == normalized:
                        record_match(
                            source="website_content",
                            label="Website Content",
                            item_id=int(cid),
                            title=str(ctitle or ""),
                            url=str(curl or "") or None,
                            status_val=str(cstatus or "") or None,
                            matched_keyword=candidate_kw.strip(),
                        )
                        break

            # 5. Active blog generation slots (website blog scope)
            if scope in (None, "website"):
                slots = db.scalars(
                    select(WebsiteBlogSlot).where(
                        WebsiteBlogSlot.website_id == website_id,
                        WebsiteBlogSlot.active_keyword_hash.is_not(None),
                    )
                ).all()
                for slot in slots:
                    if exclude_article_id is not None and slot.article_id == exclude_article_id:
                        continue
                    if exclude_topic_id is not None and slot.topic_id == exclude_topic_id:
                        continue
                    if normalize_keyword(slot.keyword) == normalized:
                        record_match(
                            source="blog_slot",
                            label="Blog Generation Slot",
                            item_id=int(slot.id),
                            title=slot.keyword,
                            status_val=slot.reservation_status,
                            matched_keyword=slot.keyword,
                        )
        else:
            list_sources = getattr(self.keyword_repo, "list_content_keyword_sources", None)
            if callable(list_sources):
                for focus_kw, sec_kws, extracted_kws in list_sources(website_id):
                    for candidate_kw in (
                        [focus_kw] if focus_kw else []
                    ) + list(sec_kws or []) + list(extracted_kws or []):
                        if normalize_keyword(str(candidate_kw)) == normalized:
                            record_match(
                                source="website_content",
                                label="Website Content",
                                matched_keyword=str(candidate_kw).strip(),
                            )
                            break

        # 3. Other editorial articles on this website (filtered by scope when provided)
        articles = self.editorial_repo.list_articles(website_id, limit=1000)
        topics_for_articles = self._topics_by_id_if_needed(website_id, articles)
        for art in articles:
            if exclude_article_id is not None and getattr(art, "id", None) == exclude_article_id:
                continue
            if getattr(art, "status", None) == "archived":
                continue
            art_medium_id = self._article_medium_id(art, topics_for_articles)
            if scope == "website" and art_medium_id is not None:
                continue
            if scope == "medium" and art_medium_id is None:
                continue
            art_kw = str(getattr(art, "focus_keyphrase", "") or "").strip()
            if art_kw and normalize_keyword(art_kw) == normalized:
                record_match(
                    source="editorial_article",
                    label="Medium Blog" if art_medium_id is not None else "Website Blog",
                    item_id=getattr(art, "id", None),
                    title=str(getattr(art, "title", "") or ""),
                    status_val=str(getattr(art, "status", "") or "") or None,
                    matched_keyword=art_kw,
                )

        # 4. Other editorial topics on this website (filtered by scope when provided)
        for topic in self.editorial_repo.list_topics(website_id, limit=1000):
            if exclude_topic_id is not None and getattr(topic, "id", None) == exclude_topic_id:
                continue
            if getattr(topic, "status", None) in {"archived", "cancelled", "rejected"}:
                continue
            topic_medium_id = getattr(topic, "medium_id", None)
            if scope == "website" and topic_medium_id is not None:
                continue
            if scope == "medium" and topic_medium_id is None:
                continue
            topic_kw = str(getattr(topic, "focus_keyphrase", "") or "").strip()
            if topic_kw and normalize_keyword(topic_kw) == normalized:
                record_match(
                    source="editorial_topic",
                    label="Medium Topic" if topic_medium_id is not None else "Website Topic",
                    item_id=getattr(topic, "id", None),
                    title=str(getattr(topic, "title", "") or ""),
                    status_val=str(getattr(topic, "status", "") or "") or None,
                    matched_keyword=topic_kw,
                )

        in_planned = any(
            normalize_keyword(str(item)) == normalized
            for item in (getattr(website, "planned_keyword_bank", None) or [])
        )

        return {
            "keyword": cleaned,
            "normalized_keyword": normalized,
            "website_id": website_id,
            "already_used": len(matches) > 0,
            "in_planned_bank": in_planned,
            "match_count": len(matches),
            "matches": matches,
        }

    @staticmethod
    def _slug(value: str) -> str:
        normalized = normalize_keyword(value)
        slug = "-".join(normalized.split())[:255].strip("-")
        return slug or "article"
