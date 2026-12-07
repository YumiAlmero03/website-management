from __future__ import annotations

import hashlib
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import trafilatura
from bs4 import BeautifulSoup
from markdownify import markdownify
from rapidfuzz import fuzz

from app.config import Settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.models.base import utc_now_naive
from app.models.editorial import EditorialArticle, EditorialTopic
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
from app.services.ai.localai import LocalAiProvider, LocalAiTopicSuggestion
from app.services.content_approval_service import KeywordReuseService
from app.services.medium_scheduling import cadence_slots, cadence_window, publication_slot
from app.services.scanner.exceptions import ScannerError, SSRFBlockedError
from app.services.scanner.security import SafeHttpFetcher
from app.services.seo.analysis import classify_search_intent, keyword_hash, normalize_keyword

if TYPE_CHECKING:
    from app.services.ai.generation_service import AiGenerationService
    from app.services.editorial.article_publishing_service import ArticlePublishingService
    from app.services.mediums import MediumService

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
    internal_links = 0
    external_links = 0
    for link in soup.find_all("a", href=True):
        parsed = urlparse(str(link["href"]))
        host = (parsed.hostname or "").lower()
        if not host or host == domain or host.endswith(f".{domain}"):
            internal_links += 1
        else:
            external_links += 1
    add(
        "internal_links",
        "passed" if internal_links else "warning",
        f"Found {internal_links} internal link(s); {external_links} external link(s).",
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

        opportunities = self.editorial_repo.list_opportunities(website_id, limit=500)
        opportunities.sort(key=lambda item: (-float(item.score), item.keyword.casefold()))
        for row in opportunities:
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
        for index, topic in enumerate(candidates, start=1):
            scheduled = start + (end - start) * (index / (len(candidates) + 1))
            local = scheduled.replace(tzinfo=UTC).astimezone(local_tz)
            preferred = self._preferred_publication_time(local, settings)
            topic["target_publish_at"] = preferred if start <= preferred <= end else scheduled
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
        remaining = min(limit, max(0, budget - sum(used.values())))
        per_day = getattr(medium, f"{post_type}s_per_day", None)
        slots = []
        while len(slots) < remaining:
            previous_total = len(slots)
            for day in days:
                offset = used[day.date()]
                if per_day is not None and offset >= per_day:
                    continue
                slots.append((day, offset))
                used[day.date()] += 1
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
        return {"custom_social": "custom", "x": "twitter", "x_twitter": "twitter"}.get(raw, raw)

    def _approved_backlink_entries(self, website_id: int) -> list[tuple[Any, Any, Any]]:
        entries, _ = self.keyword_repo.list_approved_keyword_entries(
            website_id=website_id,
            approved_only=True,
            exclude_backlink_excluded=True,
            page=1,
            page_size=100,
        )
        return [
            (content, mapping, approval)
            for content, mapping, approval in entries
            if approval
            and not getattr(approval, "exclude_from_backlinks", False)
            and approval.submitted_content_hash == content.content_hash
            and mapping.focus_keyphrase
        ]

    def _localai_providers(self) -> list[dict[str, Any]]:
        ai_repo = self._ai_repository()
        configs: list[dict[str, Any]] = []
        seen_urls: set[tuple[str, str]] = set()
        if ai_repo is not None:
            from app.core.security import decrypt_secret

            providers = sorted(
                (
                    item
                    for item in ai_repo.list_providers()
                    if item.provider_type == "localai"
                    and item.is_active
                    and item.generation_enabled
                ),
                key=lambda item: (
                    not getattr(item, "is_default", False),
                    getattr(item, "last_test_status", None) != "connected",
                    item.id,
                ),
            )
            enc_key = getattr(self.settings, "app_encryption_key", "")
            for provider in providers:
                api_key = ""
                if provider.encrypted_api_key and enc_key:
                    api_key = decrypt_secret(provider.encrypted_api_key, enc_key)
                base_url = provider.base_url or "http://127.0.0.1:8081/v1"
                model_name = provider.selected_model or "localai"
                timeout = min(max(int(getattr(provider, "request_timeout_seconds", 30)), 8), 45)
                configs.append(
                    {
                        "base_url": base_url,
                        "api_key": api_key,
                        "model_name": model_name,
                        "timeout_seconds": timeout,
                    }
                )
                seen_urls.add((base_url.rstrip("/"), model_name))
        if getattr(self.settings, "localai_enabled", False) and getattr(
            self.settings, "localai_model", ""
        ):
            base_url = getattr(self.settings, "localai_base_url", "http://127.0.0.1:8081/v1")
            model_name = self.settings.localai_model
            if (base_url.rstrip("/"), model_name) not in seen_urls:
                configs.append(
                    {
                        "base_url": base_url,
                        "api_key": getattr(self.settings, "localai_api_key", ""),
                        "model_name": model_name,
                        "timeout_seconds": min(
                            max(int(getattr(self.settings, "localai_timeout_seconds", 30)), 8),
                            45,
                        ),
                    }
                )
        return configs

    def _call_localai_topics(
        self,
        *,
        system_instruction: str,
        user_prompt: str,
        max_output_tokens: int = 1024,
        temperature: float = 0.4,
    ) -> tuple[list[LocalAiTopicSuggestion], str | None]:
        client = LocalAiProvider()
        for cfg in self._localai_providers():
            items = client.generate_topics(
                base_url=cfg["base_url"],
                api_key=cfg["api_key"],
                model_name=cfg["model_name"],
                system_instruction=system_instruction,
                user_prompt=user_prompt,
                temperature=temperature,
                max_output_tokens=max_output_tokens,
                timeout_seconds=cfg["timeout_seconds"],
            )
            if items:
                return items, cfg["model_name"]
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
        if needed <= 0 or not self._localai_providers():
            return [], None
        seeds = [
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
        )

    def _localai_backlink_copies(
        self,
        site: Any,
        medium: MediumResponse,
        targets: list[tuple[Any, Any, Any]],
    ) -> dict[int, LocalAiTopicSuggestion]:
        if not targets or not self._localai_providers():
            return {}
        batch = targets[:8]
        target_lines = [
            f"{idx + 1}. keyword='{mapping.focus_keyphrase}', "
            f"page_title='{(content.title or mapping.focus_keyphrase)[:100]}'"
            for idx, (content, mapping, _approval) in enumerate(batch)
        ]
        instructions = (medium.ai_instructions or medium.notes or "").strip()
        sys_inst = (
            "Write distinct, engaging titles and short promotional captions for backlink posts "
            "preserving each target's topic. Return JSON object "
            '{"topics": [{"title": "...", "caption": "...", "angle": "..."}]} '
            "with one entry per numbered target in order."
        )
        user_prompt = (
            f"Website: {site.brand_name or site.name} ({site.domain}). "
            f"Platform: {medium.platform_name} ({medium.category}, {medium.account_name}). "
            f"Instructions: {instructions or 'Clear, persuasive, natural tone'}.\n"
            + "\n".join(target_lines)
        )
        items, _ = self._call_localai_topics(
            system_instruction=sys_inst,
            user_prompt=user_prompt,
            max_output_tokens=900,
        )
        return {
            idx: item
            for idx, item in enumerate(items[: len(batch)])
            if item.title or item.caption
        }

    def _request_localai_random_ideas(
        self,
        site: Any,
        medium: MediumResponse,
        count: int,
        *,
        source_titles: list[str] | None = None,
    ) -> list[dict[str, str]]:
        if count <= 0:
            return []
        subjects = list(site.target_keywords or site.keyword_bank or [])[:6]
        subject_hint = ", ".join(str(item) for item in subjects) or site.domain
        instructions = (medium.ai_instructions or medium.notes or "").strip()
        source_context = (
            " Base each idea in order on these source headlines: "
            + "; ".join(title[:90] for title in source_titles[:count])
            + "."
            if source_titles
            else ""
        )
        sys_inst = (
            "Generate non-promotional random content ideas (NO backlinks, NO target URLs). "
            'Return JSON object {"topics": [{"title": "...", "caption": "...", "angle": "..."}]} '
            "tailored to the site niche and medium instructions."
        )
        user_prompt = (
            f"Brand: {site.brand_name or site.name} ({site.domain}). "
            f"Topics/Niche: {subject_hint}. "
            f"Platform: {medium.platform_name} ({medium.category}, account {medium.account_name}). "
            f"Instructions: {instructions or 'Engaging, informative, natural value post'}. "
            f"{source_context} Generate {count} distinct ideas."
        )
        client = LocalAiProvider()
        for cfg in self._localai_providers():
            items = client.generate_random_topics(
                base_url=cfg["base_url"],
                api_key=cfg["api_key"],
                model_name=cfg["model_name"],
                system_instruction=sys_inst,
                user_prompt=user_prompt,
                timeout_seconds=cfg["timeout_seconds"],
            )
            if items:
                return [
                    {
                        "title": item.title or item.caption[:120],
                        "caption": item.caption or item.title,
                        "angle": item.angle or (instructions or "Audience engagement"),
                        "source": "localai",
                    }
                    for item in items[:count]
                ]
        return []

    @staticmethod
    def _website_context_random_ideas(
        site: Any,
        medium: MediumResponse,
        count: int,
        settings: dict[str, Any],
        *,
        offset: int = 0,
    ) -> list[dict[str, str]]:
        brand = (getattr(site, "brand_name", "") or site.name or site.domain).strip()
        raw_seeds = [
            *(getattr(site, "target_keywords", None) or []),
            *(getattr(site, "keyword_bank", None) or []),
            *(settings.get("content_categories") or []),
        ]
        seeds = [str(item).strip() for item in raw_seeds if str(item).strip()]
        if not seeds:
            seeds = [brand, site.domain]
        instructions = (medium.ai_instructions or medium.notes or "").strip()
        templates = [
            "Practical checklist: getting more value from {seed}",
            "Common myths around {seed} worth clearing up",
            "How smart teams approach {seed} today",
            "Behind the scenes of building better {seed} habits",
            "Quick comparison: what matters most with {seed}",
            "Key questions beginners ask about {seed}",
            "Weekly roundup: lessons learned exploring {seed}",
        ]
        ideas: list[dict[str, str]] = []
        for idx in range(count):
            pos = offset + idx
            seed = seeds[pos % len(seeds)]
            title = templates[pos % len(templates)].format(seed=seed)
            note_suffix = f" ({instructions[:90]})" if instructions else ""
            caption = (
                f"{title} — helpful takeaways for {brand}'s {medium.platform_name} community"
                f"{note_suffix}."
            )
            ideas.append(
                {
                    "title": title[:240],
                    "caption": caption[:600],
                    "angle": instructions or f"{medium.platform_name} community engagement",
                    "source": "website_context",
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
    ) -> list[dict[str, Any]]:
        sources = self.editorial_repo.medium_sources(website_id, medium.id)
        sources_by_id = {source.id: source for source in sources}
        items = self.editorial_repo.available_source_items(
            list(sources_by_id),
            medium.id,
            utc_now_naive() - timedelta(days=30),
        )
        candidates: list[dict[str, Any]] = []
        source_items = items[:count]
        source_ai_ideas = (
            self._request_localai_random_ideas(
                site,
                medium,
                len(source_items),
                source_titles=[item.title for item in source_items],
            )
            if source_items
            else []
        )
        for idx, item in enumerate(items):
            ai_match = source_ai_ideas[idx] if idx < len(source_ai_ideas) else None
            candidates.append(
                {
                    "title": (ai_match["title"] if ai_match else f"Discussion: {item.title}")[:500],
                    "caption": (
                        ai_match["caption"]
                        if ai_match
                        else (
                            f"{item.title} — {item.summary}"[:600]
                            if getattr(item, "summary", None)
                            else item.title[:500]
                        )
                    ),
                    "focus_keyphrase": "",
                    "secondary_keywords_json": [],
                    "content_source_id": item.source_id,
                    "source_item_id": item.id,
                    "topic_hash": self._medium_topic_key(medium.id, "random_post", str(item.id)),
                    "brief_json": {
                        "evidence_url": item.source_url,
                        "source_mode": "share_original"
                        if ("share_original" in sources_by_id[item.source_id].usage_modes)
                        else "reference",
                        **(
                            {"generation_source": "localai", "angle": ai_match["angle"]}
                            if ai_match
                            else {}
                        ),
                    },
                }
            )
        shortfall = max(0, count - len(candidates))
        if shortfall > 0:
            ai_ideas = self._request_localai_random_ideas(site, medium, shortfall)
            if len(ai_ideas) < shortfall:
                ai_ideas.extend(
                    self._website_context_random_ideas(
                        site,
                        medium,
                        shortfall - len(ai_ideas),
                        settings,
                        offset=seed_offset + len(ai_ideas),
                    )
                )
            for idx, idea in enumerate(ai_ideas):
                candidates.append(
                    {
                        "title": idea["title"][:500],
                        "caption": idea["caption"],
                        "focus_keyphrase": "",
                        "secondary_keywords_json": [],
                        "content_source_id": None,
                        "source_item_id": None,
                        "topic_hash": self._medium_topic_key(
                            medium.id,
                            "random_post",
                            f"ai:{week_tag}:{website_id}:{seed_offset + idx}",
                        ),
                        "brief_json": {
                            "source_mode": "ai_random",
                            "generation_source": idea["source"],
                            "angle": idea["angle"],
                        },
                    }
                )
        return candidates

    def _build_backlink_candidates(
        self,
        website_id: int,
        site: Any,
        medium: MediumResponse,
        *,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        entries = self._approved_backlink_entries(website_id)[:limit]
        unused: list[tuple[Any, Any, Any, str]] = []
        for content, mapping, approval in entries:
            th = self._medium_topic_key(medium.id, "backlink_post", str(content.id))
            if not self.editorial_repo.get_topic_by_hash(website_id, th):
                unused.append((content, mapping, approval, th))
        ai_copies = (
            self._localai_backlink_copies(
                site, medium, [(c, m, a) for c, m, a, _ in unused]
            )
            if unused
            else {}
        )
        candidates: list[dict[str, Any]] = []
        for idx, (content, mapping, _approval, th) in enumerate(unused):
            ai_item = ai_copies.get(idx)
            fields = self._backlink_fields(website_id, content.id)
            if ai_item and ai_item.angle:
                fields["brief_json"] = {**fields.get("brief_json", {}), "angle": ai_item.angle}
            candidates.append(
                {
                    **fields,
                    "title": (
                        ai_item.title
                        if ai_item and ai_item.title
                        else f"Guide to {mapping.focus_keyphrase}"
                    )[:500],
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
        occupied = set(existing)

        site = self._website(website_id)
        zone = ZoneInfo("Asia/Manila")
        week_tag = start.replace(tzinfo=UTC).astimezone(zone).strftime("%Y-W%W")
        if post_type == "backlink_post":
            candidates = self._build_backlink_candidates(website_id, site, medium)
        else:
            candidates = self._gather_random_candidates(
                website_id,
                site,
                medium,
                len(slots) + 2,
                settings,
                week_tag=week_tag,
                seed_offset=len(existing),
            )

        begin = max(start, utc_now_naive())
        selected: list[dict[str, Any]] = []
        unused = iter(
            item
            for item in candidates
            if not self.editorial_repo.get_topic_by_hash(website_id, item["topic_hash"])
        )
        candidate = next(unused, None)
        for day, offset in slots:
            if candidate is None:
                break
            scheduled = self._slot_utc_for_day(day, settings, offset, begin, end, occupied)
            if scheduled is None:
                continue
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
                    "status": "planned",
                    "created_by": user_id,
                }
            )
            occupied.add(scheduled)
            candidate = next(unused, None)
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

    def _resolve_social_profile_for_medium(
        self, site: Any, medium: MediumResponse
    ) -> tuple[Any, int] | None:
        profile_repo = self._social_profile_repository()
        db = self._session()
        if profile_repo is None:
            return None
        target_key = self._normalize_platform_key(medium.platform_key)
        all_profiles = profile_repo.list_all(website_id=site.id)
        for profile in all_profiles:
            if profile.medium_id == medium.id:
                if profile.is_active and profile.generation_enabled:
                    return profile, profile.platform_id
                return None
        if db is None:
            return None
        plat = None
        lookups = (
            medium.platform_key,
            target_key,
            "x" if target_key == "twitter" else None,
            "custom_social",
        )
        for lookup in lookups:
            if lookup:
                plat = profile_repo.get_platform_by_key(lookup)
                if plat is not None:
                    break
        if plat is None:
            return None
        profile = SocialProfile(
            website_id=site.id,
            platform_id=plat.id,
            medium_id=medium.id,
            profile_name=medium.account_name,
            profile_url=medium.profile_url,
            publishing_method="manual",
            credential_status="not_configured",
            is_active=True,
            generation_enabled=True,
            publishing_enabled=True,
            display_timezone="Asia/Manila",
        )
        db.add(profile)
        db.flush()
        return profile, plat.id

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
    ) -> int:
        mediums = self._mediums()
        needed = len(slots)
        existing = self.planned_medium_times(medium.id, post_type, start, end)
        occupied = set(existing)
        per_site_queue: dict[int, list[dict[str, Any]]] = {}
        for site in sites:
            if post_type == "backlink_post":
                per_site_queue[site.id] = self._build_backlink_candidates(site.id, site, medium)
            else:
                per_site_queue[site.id] = [
                    item
                    for item in self._gather_random_candidates(
                        site.id,
                        site,
                        medium,
                        needed + 2,
                        settings_map[site.id],
                        week_tag=week_tag,
                        seed_offset=len(existing),
                    )
                    if not self.editorial_repo.get_topic_by_hash(site.id, item["topic_hash"])
                ]

        created_by_site: dict[int, list[dict[str, Any]]] = {}
        created_total = 0
        for slot_index, (day_local, offset) in enumerate(slots):
            if not any(per_site_queue.values()):
                break
            for step in range(len(sites)):
                site = sites[(slot_index + step) % len(sites)]
                queue = per_site_queue.get(site.id) or []
                if not queue:
                    continue
                candidate = queue[0]
                scheduled = self._slot_utc_for_day(
                    day_local,
                    settings_map[site.id],
                    offset,
                    begin,
                    end,
                    occupied,
                )
                if scheduled is None:
                    continue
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
                        "status": "planned",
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
        if not created_total and post_type == "backlink_post" and not any(per_site_queue.values()):
            skipped_reasons.append(
                f"{medium.account_name} backlink editorial skipped (no unused approved pages)."
            )
        return created_total

    def _plan_weekly_social_medium(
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
    ) -> int:
        mediums = self._mediums()
        social_post_repo = self._social_post_repository()
        db = self._session()
        if social_post_repo is None or db is None:
            return 0
        resolved_targets: list[tuple[Any, Any, int]] = []
        for site in sites:
            resolved = self._resolve_social_profile_for_medium(site, medium)
            if resolved is not None:
                profile, platform_id = resolved
                resolved_targets.append((site, profile, platform_id))
        if not resolved_targets:
            return 0

        existing = self.planned_medium_times(medium.id, post_type, start, end)
        occupied = set(existing)
        needed = len(slots)

        random_pool_by_site: dict[int, list[dict[str, Any]]] = {}
        if post_type == "random_post":
            for site, _, _ in resolved_targets:
                random_pool_by_site[site.id] = self._gather_random_candidates(
                    site.id,
                    site,
                    medium,
                    needed + 2,
                    settings_map[site.id],
                    week_tag=week_tag,
                    seed_offset=len(existing),
                )

        backlink_ai_by_site: dict[int, dict[int, LocalAiTopicSuggestion]] = {}
        if post_type == "backlink_post":
            for site, _, _ in resolved_targets:
                approved_list = approved_map.get(site.id) or []
                if approved_list:
                    backlink_ai_by_site[site.id] = self._localai_backlink_copies(
                        site, medium, approved_list
                    )

        created = 0
        backlink_cursor: dict[int, int] = {}
        random_cursor: dict[int, int] = {}
        now_naive = utc_now_naive()
        for slot_index, (day_local, offset) in enumerate(slots):
            day_iso = day_local.date().isoformat()
            for step in range(len(resolved_targets)):
                target_idx = (slot_index + step) % len(resolved_targets)
                site, profile, platform_id = resolved_targets[target_idx]
                if post_type == "backlink_post":
                    approved_list = approved_map.get(site.id) or []
                    if not approved_list:
                        continue
                    idx = backlink_cursor.get(site.id, 0)
                    slot_target_idx = idx % len(approved_list)
                    content, mapping, _approval = approved_list[slot_target_idx]
                    ai_copy = backlink_ai_by_site.get(site.id, {}).get(slot_target_idx)
                    title = (
                        (ai_copy.title if ai_copy and ai_copy.title else None)
                        or content.title
                        or mapping.focus_keyphrase
                    )[:300]
                    hint = f" ({medium.ai_instructions[:80]})" if medium.ai_instructions else ""
                    caption = (
                        ai_copy.caption
                        if ai_copy and ai_copy.caption
                        else f"{title}: Read our breakdown on {mapping.focus_keyphrase}{hint}."
                    )
                    hashtags = [re.sub(r"[^a-zA-Z0-9]", "", mapping.focus_keyphrase)[:32]]
                    hashtags = [f"#{tag}" for tag in hashtags if tag]
                    content_id = content.id
                    source_url = content.url
                    target_utm = content.url
                    gen_model = "localai" if ai_copy else "planner_context"
                else:
                    pool = random_pool_by_site.get(site.id) or []
                    idx = random_cursor.get(site.id, 0)
                    if idx >= len(pool):
                        continue
                    cand = pool[idx]
                    title = cand["title"][:300]
                    caption = cand.get("caption") or title
                    hashtags = [
                        f"#{re.sub(r'[^a-zA-Z0-9]', '', str(tag))[:28]}"
                        for tag in (getattr(site, "default_hashtags", None) or [])[:3]
                        if re.sub(r"[^a-zA-Z0-9]", "", str(tag))
                    ]
                    content_id = None
                    source_url = None
                    target_utm = None
                    gen_model = (cand.get("brief_json") or {}).get("generation_source", "planner")

                dedupe_raw = (
                    f"weekly:{medium.id}:{profile.id}:{site.id}:{post_type}:{day_iso}:{offset}"
                )
                dedupe_key = hashlib.sha256(dedupe_raw.encode("utf-8")).hexdigest()[:64]
                if social_post_repo.get_by_dedupe_key(dedupe_key) is not None:
                    continue

                scheduled = self._slot_utc_for_day(
                    day_local,
                    settings_map[site.id],
                    offset,
                    begin,
                    end,
                    occupied,
                )
                if scheduled is None:
                    continue
                idemp_key = f"weekly_social:{dedupe_key[:96]}"
                try:
                    with db.begin_nested():
                        mediums.reserve(
                            medium.id,
                            site.id,
                            post_type,
                            scheduled,
                            idemp_key,
                            planned=True,
                            commit=False,
                            allow_existing=False,
                            planned_slot_offset=offset,
                        )
                        assembled = caption
                        if source_url:
                            assembled = f"{caption}\n\n{source_url}"
                        if hashtags:
                            assembled = f"{assembled}\n\n{' '.join(hashtags)}"
                        post = SocialPost(
                            website_id=site.id,
                            website_content_id=content_id,
                            social_profile_id=profile.id,
                            platform_id=platform_id,
                            title=title,
                            caption=caption,
                            assembled_content=assembled,
                            hashtags_json=hashtags,
                            source_url=source_url,
                            target_url_with_utm=target_utm,
                            language=getattr(site, "primary_language", "en") or "en",
                            character_count=len(assembled),
                            validation_warnings_json=[],
                            status="pending_review",
                            publishing_status="unscheduled",
                            scheduled_for=scheduled,
                            display_timezone="Asia/Manila",
                            generation_model=str(gen_model)[:120],
                            generated_at=now_naive,
                            dedupe_key=dedupe_key,
                            current_version=1,
                            created_at=now_naive,
                            updated_at=now_naive,
                        )
                        db.add(post)
                        db.flush()
                        db.add(
                            SocialPostRevision(
                                social_post_id=post.id,
                                version_number=1,
                                title=post.title,
                                caption=post.caption,
                                assembled_content=post.assembled_content,
                                hashtags_json=list(post.hashtags_json or []),
                                generation_model=post.generation_model,
                                change_type="initial_generated",
                                created_at=now_naive,
                            )
                        )
                    db.commit()
                except ConflictError as exc:
                    if exc.code not in _FULL_SLOT_CODES:
                        raise
                    continue

                cursor = backlink_cursor if post_type == "backlink_post" else random_cursor
                cursor[site.id] = idx + 1
                created += 1
                occupied.add(scheduled)
                break

        if (
            not created
            and post_type == "backlink_post"
            and not any(approved_map.get(site.id) for site, _, _ in resolved_targets)
        ):
            skipped_reasons.append(
                f"{medium.account_name} backlink social skipped (no approved keywords)."
            )
        return created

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
    ) -> int:
        mediums = self._mediums()
        existing = self.planned_medium_times(medium.id, post_type, start, end)
        occupied = set(existing)
        needed = len(slots)

        random_pool_by_site: dict[int, list[dict[str, Any]]] = {}
        if post_type == "random_post":
            for site in sites:
                random_pool_by_site[site.id] = self._gather_random_candidates(
                    site.id,
                    site,
                    medium,
                    needed + 2,
                    settings_map[site.id],
                    week_tag=week_tag,
                    seed_offset=len(existing),
                )

        backlink_ai_by_site: dict[int, dict[int, LocalAiTopicSuggestion]] = {}
        if post_type == "backlink_post":
            for site in sites:
                approved_list = approved_map.get(site.id) or []
                if approved_list:
                    backlink_ai_by_site[site.id] = self._localai_backlink_copies(
                        site, medium, approved_list
                    )

        created = 0
        backlink_cursor: dict[int, int] = {}
        random_cursor: dict[int, int] = {}
        for slot_index, (day_local, offset) in enumerate(slots):
            day_iso = day_local.date().isoformat()
            for step in range(len(sites)):
                site = sites[(slot_index + step) % len(sites)]
                if post_type == "backlink_post":
                    approved_list = approved_map.get(site.id) or []
                    if not approved_list:
                        continue
                    idx = backlink_cursor.get(site.id, 0)
                    slot_target_idx = idx % len(approved_list)
                    content, mapping, _approval = approved_list[slot_target_idx]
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
                    pool = random_pool_by_site.get(site.id) or []
                    idx = random_cursor.get(site.id, 0)
                    if idx >= len(pool):
                        continue
                    cand = pool[idx]
                    caption = cand.get("caption") or cand["title"]
                    target_url = None

                idemp_key = f"weekly_manual:{medium.id}:{site.id}:{post_type}:{day_iso}:{offset}"[
                    :128
                ]
                if mediums.repo.reservation_by_key(medium.id, idemp_key) is not None:
                    continue

                scheduled = self._slot_utc_for_day(
                    day_local,
                    settings_map[site.id],
                    offset,
                    begin,
                    end,
                    occupied,
                )
                if scheduled is None:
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

                cursor = backlink_cursor if post_type == "backlink_post" else random_cursor
                cursor[site.id] = idx + 1
                created += 1
                occupied.add(scheduled)
                break

        if (
            not created
            and post_type == "backlink_post"
            and not any(approved_map.get(site.id) for site in sites)
        ):
            skipped_reasons.append(
                f"{medium.account_name} backlink manual skipped (no approved keywords)."
            )
        return created

    def generate_weekly_plan(
        self,
        *,
        starts_at: datetime,
        ends_at: datetime,
        website_id: int | None = None,
        user_id: int | None = None,
    ) -> dict[str, Any]:
        """Generate Backlink + Random weekly schedule items across active websites and mediums."""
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
            sites, _total = self.website_repo.list_paginated(page=1, page_size=100, status="active")
        if not sites:
            raise ValidationAppError("No active websites are available for weekly planning.")

        mediums = self._mediums()
        active_mediums = [
            item
            for item in mediums.list_mediums()
            if item.is_active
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
        for medium in active_mediums:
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
                    )
                elif medium.category == "social":
                    n = self._plan_weekly_social_medium(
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
                        skipped_reasons=skipped_reasons,
                    )
                else:
                    n = self._plan_weekly_manual_medium(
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
                        skipped_reasons=skipped_reasons,
                    )
                kind = "backlink" if post_type == "backlink_post" else "random"
                counts[f"{medium.category}_{kind}_created"] += n

        total_created = sum(counts.values())
        return {
            "starts_at": start.replace(tzinfo=UTC),
            "ends_at": end.replace(tzinfo=UTC),
            "websites_processed": len(sites),
            **counts,
            "total_created": total_created,
            "skipped_reasons": skipped_reasons,
        }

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
        restricted = {
            normalize_keyword(term)
            for term in settings["restricted_topics"]
            if normalize_keyword(term)
        }
        approved = self._approved_backlink_entries(website_id)[:6]
        opportunities = [
            row
            for row in self.editorial_repo.list_opportunities(website_id, limit=25)
            if row.status in {"suggested", "accepted", "saved"}
        ][:8]
        sources = self.editorial_repo.medium_sources(website_id, medium.id if medium else 0)[:5]

        kw_hints = [
            *[mapping.focus_keyphrase for _, mapping, _ in approved],
            *[row.keyword for row in opportunities],
            *(getattr(site, "target_keywords", None) or []),
            *(getattr(site, "keyword_bank", None) or []),
            *(settings.get("content_categories") or []),
        ]
        source_hints = [source.name for source in sources]
        medium_context = (
            f"Destination: {medium.platform_name} ({medium.account_name}). "
            f"Medium AI instructions: {medium.ai_instructions or medium.notes or 'none'}. "
            if medium
            else ""
        )
        post_mode_note = (
            "Focus on topics that naturally link back to approved website targets."
            if post_type == "backlink_post"
            else "Focus on engaging non-promotional standalone topics."
            if post_type == "random_post"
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
            seen_norm.add(key)
            matched_target = approved_by_kw.get(norm_focus)
            resolved_url = target_url or (matched_target[0].url if matched_target else None)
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
            fallback_seeds: list[tuple[str, str, str | None, str]] = (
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
                        seed_hint.strip(),
                        None,
                        default_pt,
                    ),
                )
            default_angle = (
                medium.ai_instructions
                if medium and medium.ai_instructions
                else "Website keyword suggestion"
            )
            for fb_title, fb_focus, fb_url, fb_pt in fallback_seeds:
                if len(items) >= count:
                    break
                append_item(
                    title=fb_title,
                    focus=fb_focus,
                    secondary=[],
                    category=(settings.get("content_categories") or [None])[0],
                    angle=default_angle,
                    source="context_fallback",
                    target_url=fb_url,
                    suggested_post_type=fb_pt,
                )

        fallback_msg = (
            "LocalAI is currently unavailable; showing grounded suggestions "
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
        return key if key in {"wordpress", "telegraph", "blogger", "hashnode"} else "manual"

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

    def list_topics(
        self,
        website_id: int,
        *,
        status: str | None = None,
        starts_at: datetime | None = None,
        ends_at: datetime | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, Any]:
        self._website(website_id)
        start = self._to_utc_naive(starts_at) if starts_at else None
        end = self._to_utc_naive(ends_at) if ends_at else None
        rows = self.editorial_repo.list_topics(
            website_id, status=status, starts_at=start, ends_at=end, limit=1000
        )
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
                values.update(self._backlink_fields(website_id, data["target_content_id"]))
            else:
                source_id = data.get("content_source_id")
                if (
                    not source_id
                    or target_url
                    or data.get("target_content_id")
                    or not self.editorial_repo.medium_sources(website_id, medium_id, source_id)
                ):
                    raise ValidationAppError(
                        "A random post requires an active assigned content source."
                    )
                values["content_source_id"] = source_id
                items = self.editorial_repo.available_source_items(
                    [source_id],
                    medium_id,
                    utc_now_naive() - timedelta(days=30),
                )
                if items:
                    values["source_item_id"] = items[0].id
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
        if getattr(topic, "medium_id", None) and topic.reservation_id:
            if "target_url" in data and str(data["target_url"]) != topic.target_url:
                raise ValidationAppError("The selected medium topic uses its approved target URL.")
            if "target_publish_at" in data and data["target_publish_at"] != topic.target_publish_at:
                raise ValidationAppError("Cancel this slot before planning a different date.")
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
            self._trigger_telegraph_auto_pipeline(updated, user_id=user_id)
        return updated

    def delete_topic(self, website_id: int, topic_id: int) -> None:
        topic = self.editorial_repo.get_topic(website_id, topic_id, for_update=True)
        if topic is None:
            raise NotFoundError(f"Editorial topic #{topic_id} not found.")
        if topic.status == "published":
            raise ConflictError(
                "Published editorial topics cannot be deleted; archive them instead."
            )
        article = self.editorial_repo.get_article_for_topic(website_id, topic_id)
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
        if topic.status != "approved":
            raise ConflictError("Approve the editorial topic before creating an article.")
        existing = self.editorial_repo.get_article_for_topic(website_id, topic_id)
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
        return article

    def list_articles(
        self, website_id: int, *, page: int = 1, page_size: int = 50
    ) -> dict[str, Any]:
        self._website(website_id)
        rows = self.editorial_repo.list_articles(website_id, limit=1000)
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
        return self.editorial_repo.save_article(
            article,
            {
                "title": title,
                "slug": self._slug(str(data.get("slug") or title)),
                "focus_keyphrase": str(data.get("focus_keyphrase") or "").strip(),
                "secondary_keywords_json": list(data.get("secondary_keywords") or []),
                "seo_title": str(data.get("seo_title") or "").strip(),
                "meta_description": str(data.get("meta_description") or "").strip(),
                "body_html": body_html,
                "body_markdown": body_markdown,
                "status": status,
                "featured_media_id": data.get("featured_media_id"),
            },
            user_id=user_id,
            change_note=data.get("change_note"),
        )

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

    def approve_article(
        self, website_id: int, article_id: int, *, user_id: int | None
    ) -> EditorialArticle:
        article = self.editorial_repo.get_article(website_id, article_id, for_update=True)
        if article is None:
            raise NotFoundError(f"Editorial article #{article_id} not found.")
        if article.status not in {"pending_review", "draft"}:
            raise ConflictError(f"Article cannot be approved while it is '{article.status}'.")
        body = article.body_html or article.body_markdown
        if not BeautifulSoup(body, "html.parser").get_text(" ", strip=True):
            raise ValidationAppError("Add article content before approving it.")
        saved = self.editorial_repo.save_article(
            article,
            {**_article_snapshot(article), "status": "approved"},
            user_id=user_id,
            change_note="Article approved",
        )
        self._maybe_enqueue_article_auto_publish(saved)
        return saved

    def validate_article(self, website_id: int, article_id: int) -> dict[str, Any]:
        website = self._website(website_id)
        article = self.editorial_repo.get_article(website_id, article_id)
        if article is None:
            raise NotFoundError(f"Editorial article #{article_id} not found.")
        return validate_article_seo(
            title=article.title,
            seo_title=article.seo_title,
            meta_description=article.meta_description,
            body_html=article.body_html or article.body_markdown,
            focus_keyphrase=article.focus_keyphrase,
            secondary_keywords=list(article.secondary_keywords_json or []),
            website_domain=website.domain,
            settings=self._settings_dict(website_id),
        )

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
            limit=10,
        )
        existing_keywords, _total = self.keyword_repo.list_approved_keyword_entries(
            page=1,
            page_size=100,
            website_id=website_id,
            approved_only=True,
            exclude_backlink_excluded=True,
        )
        id_by_url = {content.canonical_url: content.id for content, _kw, _ap in existing_keywords}
        saved = []
        for item in candidates:
            target_url = str(item["url"])
            if article.topic_id:
                topic = self.editorial_repo.get_topic(website_id, article.topic_id)
                if (
                    topic
                    and topic.target_url
                    and target_url.rstrip("/") == topic.target_url.rstrip("/")
                ):
                    continue
            saved.append(
                self.editorial_repo.save_link(
                    {
                        "article_id": article_id,
                        "target_website_content_id": id_by_url.get(target_url),
                        "target_url": target_url,
                        "anchor_text": str(item["recommended_anchor"]),
                        "link_type": "internal",
                        "rel_attribute": None,
                        "status": "suggested",
                        "evidence_json": {
                            "source": "approved_keyword_mapping",
                            "focus_keyphrase": item["focus_keyphrase"],
                            "notice": "Review relevance and approve before inserting this link.",
                        },
                    }
                )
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
        normalized_url = published_url.strip()
        identity = hashlib.sha256(f"{article_id}:{normalized_url}".encode()).hexdigest()
        for record in self.editorial_repo.list_publication_records(article_id):
            if record.idempotency_key == identity:
                raise ConflictError("This published URL is already recorded for the article.")
        topic_id = getattr(article, "topic_id", None)
        topic = self.editorial_repo.get_topic(website_id, topic_id) if topic_id else None
        medium_id = getattr(topic, "medium_id", None)
        if medium_id:
            if article.status != "approved" or not topic.reservation_id:
                raise ConflictError("Approve the article and reserve its medium slot first.")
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

    @staticmethod
    def _slug(value: str) -> str:
        normalized = normalize_keyword(value)
        slug = "-".join(normalized.split())[:255].strip("-")
        return slug or "article"
