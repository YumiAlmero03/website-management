from __future__ import annotations

import calendar
import hashlib
import re
import unicodedata
from datetime import UTC, date, datetime, time, timedelta
from math import ceil
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.core.logging import redact_text
from app.models.base import ensure_utc, utc_now_naive
from app.models.blog_generation import (
    WebsiteBlogCategory,
    WebsiteBlogGenerationSettings,
    WebsiteBlogSlot,
)
from app.models.editorial import EditorialTopic
from app.models.website import Website
from app.repositories.blog_generation_repo import SQLAlchemyBlogGenerationRepository
from app.schemas.blog_generation import (
    BlogGenerationArticleResponse,
    BlogGenerationSettings,
    BlogGenerationSettingsResponse,
    BlogGenerationWeekResponse,
)
from app.services.ai.banned_word_matching import BannedWordMatcher
from app.services.ai.banned_word_policy import banned_words_for_repository
from app.services.ai.exceptions import AiError
from app.services.ai.generation_service import AiGenerationService
from app.services.editorial.blog_category_service import BlogCategoryService
from app.services.editorial.blog_keyword_research import (
    BlogKeywordResearchService,
    CandidateDecision,
    ExistingPageSnapshot,
    LocalAiKeywordCandidate,
    ResearchedBlogCandidate,
    WebsiteKeywordInventory,
    build_website_keyword_inventory,
    evaluate_candidate_deterministic,
    select_balanced_random_category,
)
from app.services.editorial.editorial_service import EditorialService
from app.services.scanner.url_normalizer import hash_url, normalize_url

MANILA = ZoneInfo("Asia/Manila")
_ACTIVE_GENERATION = {"queued", "processing", "deferred"}
MAX_ATTEMPTS_PER_CATEGORY = 2
MAX_RESEARCH_CALLS_PER_WEEK = 18


def keyword_identity(value: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", value).casefold()))


def local_utc(day: date, at: time = time.min) -> datetime:
    return datetime.combine(day, at, MANILA).astimezone(UTC).replace(tzinfo=None)


def as_local_date(timestamp: datetime) -> date:
    return ensure_utc(timestamp).astimezone(MANILA).date()


def monday_for(day: date) -> date:
    return day - timedelta(days=day.weekday())


def frequency_period(day: date, frequency: str) -> tuple[date, date]:
    if frequency == "daily":
        return day, day + timedelta(days=1)
    if frequency == "weekly":
        start = monday_for(day)
        return start, start + timedelta(days=7)
    start = day.replace(day=1)
    return start, start + timedelta(days=calendar.monthrange(day.year, day.month)[1])


def planned_times(monday: date, settings: BlogGenerationSettings) -> list[datetime]:
    end = monday + timedelta(days=7)
    result = []
    preference = settings.publication_time.hour * 60 + settings.publication_time.minute
    start, next_period = frequency_period(monday, settings.frequency)
    while start < end:
        days = (next_period - start).days
        for index in range(settings.posts):
            day_index = index * days // settings.posts
            day = start + timedelta(days=day_index)
            if monday <= day < end:
                first_index = (day_index * settings.posts + days - 1) // days
                next_index = ((day_index + 1) * settings.posts + days - 1) // days
                lead = min(preference, 1439 - (next_index - first_index - 1) * 15)
                result.append(
                    local_utc(day) + timedelta(minutes=lead + (index - first_index) * 15)
                )
        start, next_period = frequency_period(next_period, settings.frequency)
    return result


class WeeklyBlogService:
    def __init__(
        self,
        repository: SQLAlchemyBlogGenerationRepository,
        editorial_service: EditorialService,
        ai_generation_service: AiGenerationService | None = None,
    ) -> None:
        self.repository = repository
        self.editorial = editorial_service
        self.ai = ai_generation_service
        self._next_retry_at: datetime | None = None

    @property
    def ready_for_retry(self) -> bool:
        return self._next_retry_at is not None

    @property
    def retry_after_seconds(self) -> int:
        if self._next_retry_at is None:
            return 30
        return max(30, ceil((self._next_retry_at - utc_now_naive()).total_seconds()))

    def _wait_for_generation(self, retry_at: datetime | None = None) -> None:
        stamp = (
            ensure_utc(retry_at).replace(tzinfo=None)
            if retry_at is not None
            else utc_now_naive() + timedelta(seconds=60)
        )
        if self._next_retry_at is None or stamp < self._next_retry_at:
            self._next_retry_at = stamp

    def website(self, website_id: int, *, lock: bool = False) -> Website:
        site = self.repository.website(website_id, lock=lock)
        if site is None:
            raise NotFoundError("Website not found.")
        return site

    @staticmethod
    def validate_week(monday: date) -> None:
        if monday.weekday() != 0:
            raise ValidationAppError("Select the Monday that starts the planning week.")

    def _category_service(self) -> BlogCategoryService:
        return BlogCategoryService(self.repository.db, self.editorial.settings)

    def _keyword_research_service(self) -> BlogKeywordResearchService:
        return BlogKeywordResearchService(self.repository.db, self.editorial.settings)

    def _active_categories(self, website_id: int) -> list[WebsiteBlogCategory]:
        return self._category_service().list_active_approved(website_id)

    def _all_categories(self, website_id: int) -> list[WebsiteBlogCategory]:
        return list(self._category_service().list_categories(website_id))

    def _build_inventory(
        self, site: Website, active: list[WebsiteBlogSlot],
    ) -> WebsiteKeywordInventory:
        return build_website_keyword_inventory(self.repository.db, site, active_slots=active)

    def _research_category_candidates(
        self,
        *,
        site: Website,
        category: WebsiteBlogCategory,
        inventory: WebsiteKeywordInventory,
        banned: BannedWordMatcher,
        language: str,
        count: int,
        already_rejected_keywords: list[str],
    ) -> tuple[list[LocalAiKeywordCandidate], str | None]:
        """Research candidate keywords via OpenRouter or LocalAI."""
        return self._keyword_research_service().research_for_category(
            site=site,
            category=category,
            inventory=inventory,
            banned=banned,
            language=language,
            count=count,
            already_rejected_keywords=already_rejected_keywords,
        )

    def _prepare_planned_candidates(
        self,
        *,
        site: Website,
        planned_keywords: list[str],
        categories: list[WebsiteBlogCategory],
        inventory: WebsiteKeywordInventory,
        banned: BannedWordMatcher,
        language: str,
        limit: int,
    ) -> list[LocalAiKeywordCandidate]:
        """Match queued planned keywords to active Blog Categories via OpenRouter or LocalAI."""
        return self._keyword_research_service().prepare_planned_keywords(
            site=site,
            planned_keywords=planned_keywords,
            categories=categories,
            inventory=inventory,
            banned=banned,
            language=language,
            limit=limit,
        )

    def _verify_semantic_uniqueness(
        self,
        *,
        candidate: LocalAiKeywordCandidate,
        borderline_pages: tuple[ExistingPageSnapshot, ...],
        language: str,
        website_id: int | None = None,
    ) -> CandidateDecision:
        return self._keyword_research_service().verify_semantic_uniqueness(
            candidate=candidate,
            borderline_pages=borderline_pages,
            language=language,
            website_id=website_id,
        )

    def settings(self, website_id: int) -> BlogGenerationSettingsResponse:
        site = self.website(website_id)
        row = self.repository.settings(website_id)
        if row:
            return BlogGenerationSettingsResponse.model_validate(row)
        return BlogGenerationSettingsResponse(article_language=site.primary_language or "en")

    def save_settings(
        self, website_id: int, data: BlogGenerationSettings,
    ) -> BlogGenerationSettingsResponse:
        self.website(website_id, lock=True)
        if data.publishing_profile_id is not None:
            publishing = self.editorial.article_publishing_service
            if not publishing or not publishing.is_website_blog_profile_ready(
                website_id, data.publishing_profile_id
            ):
                raise ValidationAppError("Choose a verified publishing profile for this website.")
        row = self.repository.settings(website_id)
        values = data.model_dump()
        if row is None:
            row = WebsiteBlogGenerationSettings(website_id=website_id, **values)
            self.repository.db.add(row)
        else:
            for name, value in values.items():
                setattr(row, name, value)
        self.repository.db.flush()
        return BlogGenerationSettingsResponse.model_validate(row)

    def _available_times(
        self, website_id: int, monday: date, settings: BlogGenerationSettings,
        active: list[WebsiteBlogSlot], topics: list[tuple], now: datetime,
    ) -> list[datetime]:
        occupied = set()
        allocations = [row[-1] for row in topics if row[-1] is not None]
        start, _ = frequency_period(monday, settings.frequency)
        _, end = frequency_period(monday + timedelta(days=6), settings.frequency)
        allocations.extend(self.repository.visible_publication_times(
            website_id, local_utc(start), local_utc(end),
        ))
        for slot in active:
            effective = slot.actual_published_at or slot.scheduled_at or slot.planned_at
            allocations.append(effective)
            if monday_for(as_local_date(effective)) == monday_for(as_local_date(slot.planned_at)):
                occupied.add(slot.planned_at)
            if slot.active_slot_key:
                occupied.add(datetime.fromisoformat(slot.active_slot_key))
        nominal_times = planned_times(monday, settings)
        choices = nominal_times
        if settings.frequency == "weekly" and any(stamp <= now for stamp in nominal_times):
            # Keep available original dates and place missed weekly posts later in the week.
            daily = settings.model_copy(update={"frequency": "daily"})
            choices = [*nominal_times, *planned_times(monday, daily)]
        result = []
        for stamp in choices:
            if stamp <= now or stamp in occupied or stamp in allocations:
                continue
            start, end = frequency_period(as_local_date(stamp), settings.frequency)
            period_start, period_end = local_utc(start), local_utc(end)
            if sum(period_start <= other < period_end for other in allocations) < settings.posts:
                allocations.append(stamp)
                result.append(stamp)
        return sorted(result)

    def _evaluate_and_accept_candidate(
        self,
        *,
        raw: LocalAiKeywordCandidate,
        category: WebsiteBlogCategory,
        site: Website,
        inventory: WebsiteKeywordInventory,
        banned: BannedWordMatcher,
        language: str,
        rejected_records: list[dict[str, Any]],
        rejected_keywords: list[str],
    ) -> ResearchedBlogCandidate | None:
        decision = evaluate_candidate_deterministic(
            raw,
            category_name=category.name,
            inventory=inventory,
            banned=banned,
            restricted_keywords=list(site.restricted_keywords or []),
        )
        if decision.accepted and decision.borderline_pages:
            sem = self._verify_semantic_uniqueness(
                candidate=raw,
                borderline_pages=decision.borderline_pages,
                language=language,
                website_id=site.id,
            )
            if not sem.accepted:
                decision = sem
            else:
                decision = CandidateDecision(
                    accepted=True,
                    reason=f"{decision.reason} {sem.reason}".strip(),
                    verified_by_localai=True,
                )

        if not decision.accepted:
            rejected_keywords.append(raw.primary_keyword)
            if len(rejected_records) < 40:
                rejected_records.append(
                    {
                        "category_id": category.id,
                        "category_name": category.name,
                        "primary_keyword": raw.primary_keyword,
                        "topic": raw.topic,
                        "reason": decision.reason,
                        "matched_source": decision.matched_source,
                        "similarity_score": decision.similarity_score,
                    }
                )
            return None

        primary = " ".join(raw.primary_keyword.split()).strip()
        seo_title = " ".join(raw.seo_title.split()).strip()
        blog_title = " ".join(raw.blog_title.split()).strip()
        topic_text = " ".join(raw.topic.split()).strip()
        primary_id = keyword_identity(primary)
        supporting = tuple(
            dict.fromkeys(
                " ".join(item.split()).strip()
                for item in raw.supporting_keywords
                if item.strip()
                and keyword_identity(item) != primary_id
                and not banned.check_keyword(item)
            )
        )[:6]
        planned_bank_ids = {
            keyword_identity(item) for item in (getattr(site, "planned_keyword_bank", None) or [])
        }
        selection_reason = (
            f"Category '{category.name}': {raw.relevance_reason or topic_text}. "
            f"{decision.reason}"
        ).strip()[:500]
        return ResearchedBlogCandidate(
            category_id=category.id,
            category_name=category.name,
            primary_keyword=primary,
            supporting_keywords=supporting,
            topic=topic_text,
            search_intent=(raw.search_intent or "informational").strip()[:32],
            seo_title=seo_title,
            blog_title=blog_title,
            relevance_reason=(raw.relevance_reason or "").strip()[:400],
            research_required=bool(raw.research_required),
            reference_urls=tuple(raw.reference_urls[:6]),
            selection_reason=selection_reason,
            from_planned=primary_id in planned_bank_ids,
            research_provider=raw._research_provider,
        )

    def _plan_category_candidates(
        self,
        *,
        site: Website,
        categories: list[WebsiteBlogCategory],
        existing_week_slots: list[WebsiteBlogSlot],
        inventory: WebsiteKeywordInventory,
        banned: BannedWordMatcher,
        language: str,
        needed: int,
    ) -> tuple[
        list[tuple[ResearchedBlogCandidate, LocalAiKeywordCandidate]],
        list[dict[str, Any]],
        list[str],
    ]:
        accepted: list[tuple[ResearchedBlogCandidate, LocalAiKeywordCandidate]] = []
        rejected_records: list[dict[str, Any]] = []
        shortage_reasons: list[str] = []

        if needed <= 0:
            return accepted, rejected_records, shortage_reasons
        if not categories:
            shortage_reasons.append(
                "No active approved Blog Categories configured for this website. "
                "Add or approve categories under Websites > Settings & Brand Profile > "
                "Blog Generation."
            )
            return accepted, rejected_records, shortage_reasons

        usage_counts: dict[int, int] = {cat.id: 0 for cat in categories}
        for slot in existing_week_slots:
            if slot.active_keyword_hash is not None and slot.category_id in usage_counts:
                usage_counts[slot.category_id] += 1

        attempts_per_category: dict[int, int] = {}
        exhausted_ids: set[int] = set()
        cached_pool: dict[int, list[LocalAiKeywordCandidate]] = {}
        rejected_keywords: list[str] = []

        # 0. Prioritize unused queued Planned Keywords first (matched to active Blog Categories)
        queued_planned = list(getattr(site, "planned_keyword_bank", None) or [])
        if queued_planned:
            cat_by_id = {cat.id: cat for cat in categories}
            prepared_planned = self._prepare_planned_candidates(
                site=site,
                planned_keywords=queued_planned,
                categories=categories,
                inventory=inventory,
                banned=banned,
                language=language,
                limit=needed + 4,
            )
            for raw in prepared_planned:
                if len(accepted) >= needed:
                    break
                cat = cat_by_id.get(raw.category_id) or categories[0]
                candidate = self._evaluate_and_accept_candidate(
                    raw=raw,
                    category=cat,
                    site=site,
                    inventory=inventory,
                    banned=banned,
                    language=language,
                    rejected_records=rejected_records,
                    rejected_keywords=rejected_keywords,
                )
                if candidate is not None:
                    accepted.append((candidate, raw))
                    usage_counts[cat.id] = usage_counts.get(cat.id, 0) + 1
                    inventory.register_blocked(
                        candidate.primary_keyword,
                        f"Selected from Planned Keywords ('{candidate.primary_keyword}')",
                    )
                    inventory.existing_article_titles.append((candidate.blog_title, "planned"))

        max_calls = min(
            max(needed * 3, len(categories) * MAX_ATTEMPTS_PER_CATEGORY),
            MAX_RESEARCH_CALLS_PER_WEEK,
        )
        calls_made = 0
        max_iterations = max_calls + len(categories) * 4 + needed * 2
        iterations = 0

        while len(accepted) < needed and iterations < max_iterations:
            iterations += 1
            category = select_balanced_random_category(
                categories,
                usage_counts=usage_counts,
                exhausted_ids=exhausted_ids,
            )
            if category is None:
                break

            picked: tuple[ResearchedBlogCandidate, LocalAiKeywordCandidate] | None = None

            # 1. Try cached uninspected candidates for this category first
            pool = cached_pool.get(category.id, [])
            while pool and picked is None:
                raw = pool.pop(0)
                candidate = self._evaluate_and_accept_candidate(
                    raw=raw,
                    category=category,
                    site=site,
                    inventory=inventory,
                    banned=banned,
                    language=language,
                    rejected_records=rejected_records,
                    rejected_keywords=rejected_keywords,
                )
                if candidate is not None:
                    picked = (candidate, raw)

            # 2. If no cached match, invoke LocalAI within bounded attempts
            if picked is None:
                cat_attempts = attempts_per_category.get(category.id, 0)
                if cat_attempts >= MAX_ATTEMPTS_PER_CATEGORY or calls_made >= max_calls:
                    exhausted_ids.add(category.id)
                    continue
                attempts_per_category[category.id] = cat_attempts + 1
                calls_made += 1
                request_count = max(4, min(8, (needed - len(accepted)) * 2 + 2))
                raw_list, research_error = self._research_category_candidates(
                    site=site,
                    category=category,
                    inventory=inventory,
                    banned=banned,
                    language=language,
                    count=request_count,
                    already_rejected_keywords=rejected_keywords,
                )
                if research_error:
                    if research_error not in shortage_reasons:
                        shortage_reasons.append(research_error)
                    if "LocalAI is not configured" in research_error:
                        break
                    if attempts_per_category[category.id] >= MAX_ATTEMPTS_PER_CATEGORY:
                        exhausted_ids.add(category.id)
                    continue

                remaining: list[LocalAiKeywordCandidate] = []
                for idx, raw in enumerate(raw_list):
                    candidate = self._evaluate_and_accept_candidate(
                        raw=raw,
                        category=category,
                        site=site,
                        inventory=inventory,
                        banned=banned,
                        language=language,
                        rejected_records=rejected_records,
                        rejected_keywords=rejected_keywords,
                    )
                    if candidate is not None:
                        picked = (candidate, raw)
                        remaining = raw_list[idx + 1:]
                        break
                if remaining:
                    cached_pool[category.id] = remaining
                elif (
                    picked is None
                    and attempts_per_category[category.id] >= MAX_ATTEMPTS_PER_CATEGORY
                ):
                    exhausted_ids.add(category.id)
                    msg = (
                        f"Category '{category.name}' had no remaining unused keywords "
                        f"after {attempts_per_category[category.id]} research attempt(s)."
                    )
                    if msg not in shortage_reasons:
                        shortage_reasons.append(msg)

            if picked is not None:
                candidate, _raw = picked
                accepted.append(picked)
                usage_counts[category.id] = usage_counts.get(category.id, 0) + 1
                inventory.register_blocked(
                    candidate.primary_keyword,
                    f"Selected earlier in this weekly plan ('{candidate.primary_keyword}')",
                )
                inventory.existing_article_titles.append((candidate.blog_title, "planned"))

        return accepted, rejected_records, shortage_reasons

    def generate_week(
        self, website_id: int, monday: date, *, user_id: int | None = None,
        automation_run_id: int | None = None,
    ) -> BlogGenerationWeekResponse:
        self.validate_week(monday)
        self._next_retry_at = None
        site = self.website(website_id)
        if site.status != "active":
            raise ConflictError("Activate the website before generating blogs.")
        config = self.settings(website_id)
        language = config.article_language
        active = self.repository.active_slots(website_id)
        topics = self.repository.existing_topics(website_id)
        existing_week = self.repository.week(website_id, monday)
        existing_week_slots = (
            self.repository.slots(existing_week.id) if existing_week is not None else []
        )
        needed = len(self._available_times(
            website_id, monday, config, active, topics, utc_now_naive(),
        ))
        categories = self._active_categories(website_id)
        inventory = self._build_inventory(site, active)
        banned = banned_words_for_repository(self.editorial.editorial_repo)

        accepted, rejected_records, shortage_reasons = self._plan_category_candidates(
            site=site,
            categories=categories,
            existing_week_slots=existing_week_slots,
            inventory=inventory,
            banned=banned,
            language=language,
            needed=needed,
        )

        # Release read transaction before taking row-level lock for reservation
        self.repository.db.commit()

        # Transactional reservation under SELECT ... FOR UPDATE website lock
        site = self.website(website_id, lock=True)
        if site.status != "active":
            raise ConflictError("The website is no longer active.")
        config = self.settings(website_id)
        if config.article_language != language:
            raise ConflictError("Article language changed while the week was being prepared.")

        active = self.repository.active_slots(website_id)
        topics = self.repository.existing_topics(website_id)
        stamps = self._available_times(
            website_id, monday, config, active, topics, utc_now_naive(),
        )
        locked_categories = {cat.id: cat for cat in self._active_categories(website_id)}
        locked_inventory = self._build_inventory(site, active)
        banned = banned_words_for_repository(self.editorial.editorial_repo)
        week = self.repository.week(website_id, monday)

        for candidate, raw in accepted:
            if not stamps:
                break
            if candidate.category_id not in locked_categories:
                rejected_records.append(
                    {
                        "category_id": candidate.category_id,
                        "category_name": candidate.category_name,
                        "primary_keyword": candidate.primary_keyword,
                        "topic": candidate.topic,
                        "reason": "Selected category is no longer active for this website.",
                        "matched_source": None,
                        "similarity_score": None,
                    }
                )
                continue
            recheck = evaluate_candidate_deterministic(
                raw,
                category_name=candidate.category_name,
                inventory=locked_inventory,
                banned=banned,
                restricted_keywords=list(site.restricted_keywords or []),
            )
            if not recheck.accepted:
                rejected_records.append(
                    {
                        "category_id": candidate.category_id,
                        "category_name": candidate.category_name,
                        "primary_keyword": candidate.primary_keyword,
                        "topic": candidate.topic,
                        "reason": f"Concurrent reservation re-check rejected: {recheck.reason}",
                        "matched_source": recheck.matched_source,
                        "similarity_score": recheck.similarity_score,
                    }
                )
                continue
            if week is None:
                week = self.repository.create_week(
                    website_id, monday, local_utc(monday),
                    local_utc(monday + timedelta(days=7)), user_id,
                )
            stamp = stamps.pop(0)
            self._reserve(
                site,
                week.id,
                week.editorial_plan_id,
                stamp,
                config,
                candidate,
                user_id,
                rejected_sample=rejected_records[-5:],
            )
            locked_inventory.register_blocked(
                candidate.primary_keyword,
                f"Reserved in current weekly plan ('{candidate.primary_keyword}')",
            )
            locked_inventory.existing_article_titles.append((candidate.blog_title, "planned"))

        remaining_shortage = len(stamps)
        if remaining_shortage > 0 and not shortage_reasons:
            shortage_reasons.append(
                f"Insufficient unused keywords available across active categories "
                f"({remaining_shortage} slot(s) could not be filled without reusing existing "
                f"website keywords)."
            )

        sources = {item.research_provider for item, _ in accepted if item.research_provider}
        planning_summary: dict[str, Any] = {
            "research_provider": ", ".join(sorted(sources)) or None,
            "planned_at": utc_now_naive().isoformat(),
            "active_category_count": len(locked_categories),
            "inventory_warning": locked_inventory.inventory_warning,
            "shortage_count": remaining_shortage,
            "shortage_reasons": list(dict.fromkeys(shortage_reasons))[:10],
            "rejected_candidates": rejected_records[:30],
        }
        if week is not None:
            week.planning_summary_json = planning_summary

        week_id = week.id if week else None
        self.repository.db.commit()
        if week_id is not None and self.ai:
            for slot in self.repository.slots(week_id):
                self._generate_slot(slot, user_id=user_id, automation_run_id=automation_run_id)
        return self.get_week(
            website_id,
            monday,
            shortage_count=remaining_shortage,
            planning_summary=planning_summary,
        )

    def _reserve(
        self,
        site: Website,
        week_id: int,
        plan_id: int,
        stamp: datetime,
        config: BlogGenerationSettings,
        candidate: ResearchedBlogCandidate,
        user_id: int | None,
        *,
        rejected_sample: list[dict[str, Any]] | None = None,
    ) -> None:
        keyword = candidate.primary_keyword
        title = candidate.blog_title
        seo = candidate.seo_title
        # The reservation owns uniqueness; a released slot retains its original topic.
        topic_hash = hashlib.sha256(
            f"website-blog:{keyword_identity(keyword)}:{uuid4().hex}".encode()
        ).hexdigest()
        topic = EditorialTopic(
            website_id=site.id,
            plan_id=plan_id,
            title=title,
            topic_hash=topic_hash,
            focus_keyphrase=keyword,
            secondary_keywords_json=list(candidate.supporting_keywords),
            search_intent=candidate.search_intent or "informational",
            article_type="article",
            content_category=candidate.category_name[:120],
            status="approved",
            target_publish_at=stamp,
            target_platform="manual",
            created_by=user_id,
            brief_json={
                "website_blog": True,
                "article_language": config.article_language,
                "writing_instructions": config.writing_instructions,
                "from_planned_keyword_bank": candidate.from_planned,
                "category_id": candidate.category_id,
                "category_name": candidate.category_name,
                "topic": candidate.topic,
                "relevance_reason": candidate.relevance_reason,
                "research_required": candidate.research_required,
                "reference_urls": list(candidate.reference_urls),
                "research_provider": candidate.research_provider,
            },
        )
        self.repository.db.add(topic)
        self.repository.db.flush()
        article = self.editorial.editorial_repo.save_article(
            None,
            {
                "website_id": site.id,
                "topic_id": topic.id,
                "title": title,
                "slug": self.editorial._slug(title),
                "focus_keyphrase": keyword,
                "secondary_keywords_json": list(candidate.supporting_keywords),
                "seo_title": seo,
                "meta_description": "",
                "body_html": "",
                "body_markdown": "",
                "status": "draft",
            },
            user_id=user_id,
            commit=False,
            change_note="Website blog planned",
        )
        audit_payload = {
            "research_provider": candidate.research_provider,
            "category_id": candidate.category_id,
            "category_name": candidate.category_name,
            "topic": candidate.topic,
            "search_intent": candidate.search_intent,
            "relevance_reason": candidate.relevance_reason,
            "supporting_keywords": list(candidate.supporting_keywords),
            "research_required": candidate.research_required,
            "reference_urls": list(candidate.reference_urls),
            "selection_reason": candidate.selection_reason,
            "rejected_candidates": list(rejected_sample or []),
        }
        self.repository.db.add(WebsiteBlogSlot(
            website_id=site.id,
            week_id=week_id,
            topic_id=topic.id,
            article_id=article.id,
            category_id=candidate.category_id,
            category_name=candidate.category_name[:150],
            selection_reason=candidate.selection_reason[:500],
            research_audit_json=audit_payload,
            planned_at=stamp,
            keyword=keyword,
            intent=(candidate.search_intent or "informational")[:32],
            active_keyword_hash=hashlib.sha256(keyword_identity(keyword).encode()).hexdigest(),
            active_slot_key=stamp.isoformat(),
            reservation_status="reserved",
        ))
        planned_bank = list(getattr(site, "planned_keyword_bank", None) or [])
        if planned_bank:
            reserved_id = keyword_identity(keyword)
            remaining_planned = [
                item for item in planned_bank if keyword_identity(item) != reserved_id
            ]
            if len(remaining_planned) != len(planned_bank):
                site.planned_keyword_bank = remaining_planned

    def _generate_slot(
        self, slot: WebsiteBlogSlot, *, user_id: int | None, automation_run_id: int | None,
    ) -> None:
        article = self.repository.article(slot.article_id)
        if (
            not article or not self.ai or slot.active_keyword_hash is None
            or article.status not in {"draft", "needs_review"} or self.ai._article_has_body(article)
        ):
            return
        job = self.repository.ai_job(slot.website_id, article.id)
        if job is not None:
            if job.status not in _ACTIVE_GENERATION:
                return
            previous_run = (job.job_payload_json or {}).get("automation_run_id")
            if previous_run != automation_run_id:
                if automation_run_id is None or not self.repository.generation_owner_is_finished(
                    slot.website_id, previous_run,
                ):
                    return
                if job.status == "processing":
                    timeout = self.editorial.settings.ai_job_stale_timeout_minutes
                    checkpoint = job.heartbeat_at or job.started_at
                    if checkpoint:
                        retry_at = checkpoint + timedelta(minutes=timeout, seconds=1)
                        if retry_at > utc_now_naive():
                            self._wait_for_generation(retry_at)
                            return
                    self.ai.ai_repo.recover_stale_jobs(
                        stale_minutes=timeout,
                    )
                job = self.repository.inherit_pending_generation(
                    job.id, slot.website_id, automation_run_id,
                )
                self.repository.db.commit()
                if job is None:
                    return
            if job.next_retry_at and job.next_retry_at > utc_now_naive():
                self._wait_for_generation(job.next_retry_at)
                return
        try:
            if job is None:
                queued = self.ai.enqueue_article_generation(
                    slot.website_id, article.id, user_id=user_id, provider_id=None,
                    ip_address=None, dispatch=False, trigger_type="automation",
                    automation_run_id=automation_run_id,
                )
                job_id = queued.id
            else:
                job_id = job.id
            result = self.ai.execute_job(
                job_id, worker_id=f"website-blog:{automation_run_id}",
                automation_run_id=automation_run_id,
            )
        except AiError as exc:
            result = None
            generation_error = redact_text(str(exc))[:500]
        except ConflictError:
            self.repository.db.rollback()
            self._wait_for_generation()
            return
        else:
            generation_error = result.error_message
        current = self.repository.slot(slot.id, lock=True)
        if current is None or current.active_keyword_hash is None:
            self.repository.db.rollback()
            return
        current.reservation_status = (
            "needs_review" if result is None or result.status == "failed" else "in_progress"
        )
        current.error_message = generation_error
        if result and result.status in _ACTIVE_GENERATION:
            self._wait_for_generation(result.next_retry_at)
        self.repository.db.commit()

    def get_week(
        self,
        website_id: int,
        monday: date,
        *,
        shortage_count: int | None = None,
        planning_summary: dict[str, Any] | None = None,
        category_id: int | None = None,
    ) -> BlogGenerationWeekResponse:
        self.validate_week(monday)
        site = self.website(website_id)
        config = self.settings(website_id)
        active = self.repository.active_slots(website_id)
        topics = self.repository.existing_topics(website_id)
        all_categories = self._all_categories(website_id)
        active_categories = [
            c for c in all_categories if c.approval_status == "approved" and c.is_enabled
        ]
        inventory = self._build_inventory(site, active)
        week = self.repository.week(website_id, monday)
        all_rows = [
            self.describe_slot(slot) for slot in self.repository.slots(week.id)
        ] if week else []
        rows = (
            [row for row in all_rows if row.category_id == category_id]
            if category_id is not None
            else all_rows
        )
        missing = self._available_times(
            website_id, monday, config, active, topics, utc_now_naive(),
        )
        summary: dict[str, Any] = dict(
            planning_summary
            or (week.planning_summary_json if week and week.planning_summary_json else None)
            or self.repository.latest_preparation_summary(website_id, monday)
            or {}
        )
        if shortage_count is None:
            previous = summary.get("shortage_count")
            if previous is None:
                previous = self.repository.latest_preparation_shortage(website_id, monday) or 0
            shortage_count = max(0, min(int(previous), len(missing)))
            if not active_categories and len(missing) > 0:
                shortage_count = max(shortage_count, len(missing))

        shortage_reasons = [str(item) for item in (summary.get("shortage_reasons") or []) if item]
        # A week can retain a planning summary created while no categories were
        # active.  Do not surface that historical configuration warning after
        # categories have since been approved and enabled.
        if active_categories:
            shortage_reasons = [
                reason for reason in shortage_reasons
                if not reason.startswith("No active approved Blog Categories configured")
            ]
        if not active_categories and len(missing) > 0 and not shortage_reasons:
            shortage_reasons.append(
                "No active approved Blog Categories configured for this website. "
                "Add or approve categories under Websites > Settings & Brand Profile > "
                "Blog Generation."
            )

        rejected_candidates = [
            item for item in (summary.get("rejected_candidates") or []) if isinstance(item, dict)
        ]
        inventory_warning = inventory.inventory_warning or summary.get("inventory_warning")

        available_categories_map: dict[int, dict[str, Any]] = {}
        for cat in all_categories:
            if cat.approval_status == "approved":
                available_categories_map[cat.id] = {
                    "id": cat.id,
                    "name": cat.name,
                    "is_enabled": cat.is_enabled,
                    "approval_status": cat.approval_status,
                }
        for row in all_rows:
            if row.category_id and row.category_id not in available_categories_map:
                available_categories_map[row.category_id] = {
                    "id": row.category_id,
                    "name": row.category_name or f"Category #{row.category_id}",
                    "is_enabled": False,
                    "approval_status": "approved",
                }
        available_categories = sorted(
            available_categories_map.values(), key=lambda c: str(c["name"]).casefold(),
        )

        planned_bank_count = len(getattr(site, "planned_keyword_bank", None) or [])

        return BlogGenerationWeekResponse(
            week_start=monday,
            week_end=monday + timedelta(days=6),
            unused_keyword_count=planned_bank_count,
            planned_article_count=sum(row.status != "cancelled" for row in all_rows),
            pending_approval_count=sum(row.status == "pending_approval" for row in all_rows),
            scheduled_article_count=sum(
                row.status in {"scheduled", "publishing", "deferred"}
                for row in all_rows if row.scheduled_at
            ),
            published_article_count=sum(row.status == "published" for row in all_rows),
            shortage_count=shortage_count,
            active_category_count=len(active_categories),
            inventory_warning=inventory_warning,
            shortage_reasons=shortage_reasons,
            rejected_candidates=rejected_candidates,
            available_categories=available_categories,
            articles=rows,
        )

    def describe_slot(self, slot: WebsiteBlogSlot) -> BlogGenerationArticleResponse:
        article = self.repository.article(slot.article_id)
        ai_job = self.repository.ai_job(slot.website_id, article.id) if article else None
        publication = self.repository.publication(article.id) if article else None
        publish_job = self.repository.publication_job(slot.publication_job_id)
        publish_state = publish_job.status if publish_job else ""
        ai_state = ai_job.status if ai_job else "planned"
        body = bool(article and article.body_markdown.strip())
        issues = bool(article and (article.generation_issues or article.banned_word_violations))
        error = slot.error_message or (publish_job.error_message if publish_job else None)
        publish_url = publication.published_url if publication else None
        content = self.repository.content(
            slot.website_id, hash_url(normalize_url(publish_url)),
        ) if publish_url else None
        if slot.active_keyword_hash is None:
            state = "cancelled"
        elif slot.actual_published_at or publish_url:
            state = "published"
        elif publish_state == "processing":
            state = "publishing"
        elif publish_state in {"failed", "verification_required"}:
            state = "failed"
        elif publish_state == "queued":
            state = "deferred" if publish_job.error_message else "scheduled"
        elif slot.approved_revision_id:
            state = "ready_for_manual_posting"
        elif ai_state in _ACTIVE_GENERATION:
            state = "deferred" if ai_state == "deferred" else "generating"
        elif article and article.status == "approved":
            state = "approved"
        elif article and article.status == "awaiting_source_update":
            state = "awaiting_source_update"
        elif issues or (article and article.status == "needs_review") or (
            not body and ai_state == "failed"
        ):
            state = "needs_review"
        elif body:
            state = "pending_approval"
        elif error:
            state = "needs_review"
        else:
            state = "planned"
        if state == "cancelled":
            topic = self.repository.topic(slot.topic_id)
            approval_state = "rejected" if topic and topic.status == "rejected" else "cancelled"
        elif slot.approved_revision_id:
            approval_state = "approved"
        elif state in {"needs_review", "pending_approval"}:
            approval_state = state
        else:
            approval_state = "pending"
        publishing_state = publish_state or "pending"
        if state in {
            "cancelled", "scheduled", "publishing", "published", "ready_for_manual_posting",
            "failed",
        } or (state == "deferred" and publish_job is not None):
            publishing_state = state
        return BlogGenerationArticleResponse(
            id=slot.id,
            article_id=slot.article_id,
            topic_id=slot.topic_id,
            planned_at=ensure_utc(slot.planned_at),
            scheduled_at=ensure_utc(slot.scheduled_at),
            actual_published_at=ensure_utc(slot.actual_published_at),
            primary_keyword=slot.keyword,
            seo_title=article.seo_title if article else "",
            blog_title=article.title if article else slot.keyword,
            status=state,
            generation_status=ai_state,
            validation_status="needs_review" if issues or state == "needs_review" else (
                "valid" if body else "pending"
            ),
            approval_status=approval_state,
            publishing_status=publishing_state,
            keyword_status="unused" if state == "cancelled" else (
                "used" if state == "published" else "needs_review" if state == "needs_review"
                else "in_progress" if body or ai_state in _ACTIVE_GENERATION else "reserved"
            ),
            published_url=publish_url,
            google_index_status=content.google_index_status if content else None,
            error_message=error or (ai_job.error_message if ai_job else None),
            eligible_for_approval=state == "pending_approval" and not issues and (
                (slot.scheduled_at or slot.planned_at) > utc_now_naive()
            ),
            category_id=slot.category_id,
            category_name=slot.category_name,
            selection_reason=slot.selection_reason,
            research_audit=slot.research_audit_json,
        )
