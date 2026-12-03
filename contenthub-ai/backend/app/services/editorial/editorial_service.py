from __future__ import annotations

import hashlib
import re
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
from app.repositories.content_repo import ContentRepositoryProtocol
from app.repositories.editorial_repo import EditorialRepositoryProtocol
from app.repositories.keyword_approval_repo import KeywordApprovalRepositoryProtocol
from app.repositories.website_repo import WebsiteRepositoryProtocol
from app.schemas.common import PaginationMeta
from app.schemas.editorial import EditorialSettings
from app.services.content_approval_service import KeywordReuseService
from app.services.scanner.exceptions import ScannerError, SSRFBlockedError
from app.services.scanner.security import SafeHttpFetcher
from app.services.seo.analysis import classify_search_intent, keyword_hash, normalize_keyword

if TYPE_CHECKING:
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
    ) -> None:
        self.settings = settings
        self.website_repo = website_repo
        self.content_repo = content_repo
        self.keyword_repo = keyword_repo
        self.editorial_repo = editorial_repo
        self.fetcher = fetcher
        self.medium_service = medium_service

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
                    website_id=website_id, approved_only=True, page=page, page_size=100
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
        if not (
            content
            and content.website_id == website_id
            and not content.is_excluded
            and approval
            and approval.status == "approved"
            and approval.submitted_content_hash == content.content_hash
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
        count = (
            article_count
            or settings["articles_per_month" if plan_type == "monthly" else "articles_per_week"]
        )
        if not count:
            raise ValidationAppError("Set a target count before generating the plan.")

        candidates: list[dict[str, Any]] = []
        if post_type == "backlink_post":
            entries, _ = self.keyword_repo.list_approved_keyword_entries(
                website_id=website_id,
                approved_only=True,
                page=1,
                page_size=100,
            )
            for content, mapping, approval in entries:
                if not approval or approval.submitted_content_hash != content.content_hash:
                    continue
                fields = self._backlink_fields(website_id, content.id)
                candidates.append(
                    {
                        **fields,
                        "title": f"Guide to {mapping.focus_keyphrase}",
                        "topic_hash": self._medium_topic_key(medium_id, post_type, str(content.id)),
                    }
                )
        else:
            sources = self.editorial_repo.medium_sources(website_id, medium_id)
            sources_by_id = {source.id: source for source in sources}
            items = self.editorial_repo.available_source_items(
                list(sources_by_id),
                medium_id,
                utc_now_naive() - timedelta(days=30),
            )
            for item in items:
                candidates.append(
                    {
                        "title": f"Discussion: {item.title}"[:500],
                        "focus_keyphrase": "",
                        "secondary_keywords_json": [],
                        "content_source_id": item.source_id,
                        "source_item_id": item.id,
                        "topic_hash": self._medium_topic_key(medium_id, post_type, str(item.id)),
                        "brief_json": {
                            "evidence_url": item.source_url,
                            "source_mode": "share_original"
                            if ("share_original" in sources_by_id[item.source_id].usage_modes)
                            else "reference",
                        },
                    }
                )

        zone = ZoneInfo("Asia/Manila")
        begin = max(start, utc_now_naive())
        selected: list[dict[str, Any]] = []
        slot = begin
        for candidate in candidates:
            if self.editorial_repo.get_topic_by_hash(website_id, candidate["topic_hash"]):
                continue
            while slot <= end:
                local = slot.replace(tzinfo=UTC).astimezone(zone)
                preferred = self._preferred_publication_time(local, settings)
                scheduled = preferred if slot <= preferred <= end else slot
                try:
                    reservation = mediums.reserve(
                        medium_id,
                        website_id,
                        post_type,
                        scheduled,
                        f"editorial:{website_id}:{candidate['topic_hash']}",
                        planned=True,
                    )
                except ConflictError as exc:
                    if exc.code not in {"MEDIUM_POSTING_LIMIT", "MEDIUM_LIMIT_REACHED"}:
                        raise
                    slot = (
                        (local + timedelta(days=1))
                        .replace(
                            hour=0,
                            minute=0,
                            second=0,
                            microsecond=0,
                        )
                        .astimezone(UTC)
                        .replace(tzinfo=None)
                    )
                    continue
                selected.append(
                    {
                        **candidate,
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
                break
            if slot > end or len(selected) >= count:
                break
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

    def update_topic(self, website_id: int, topic_id: int, data: dict[str, Any]) -> EditorialTopic:
        topic = self.editorial_repo.get_topic(website_id, topic_id, for_update=True)
        if topic is None:
            raise NotFoundError(f"Editorial topic #{topic_id} not found.")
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
        return self.editorial_repo.update_topic(topic, data)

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
                        "reference_notes": "External reference. Verify facts and use your own words.",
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
        return self.editorial_repo.save_article(
            article,
            {**_article_snapshot(article), "status": "approved"},
            user_id=user_id,
            change_note="Article approved",
        )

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
            page=1, page_size=100, website_id=website_id, approved_only=True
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
