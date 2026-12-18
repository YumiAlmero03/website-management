from __future__ import annotations

import re
from collections import Counter
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import Settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.core.logging import redact_text
from app.models.base import ensure_utc, utc_now_naive
from app.models.content_source import (
    ContentSource,
    ContentSourceItem,
    SportsScheduleItem,
)
from app.repositories.content_source_repo import SQLAlchemyContentSourceRepository
from app.repositories.settings_repo import SQLAlchemySettingsRepository
from app.schemas.content_source import (
    ManualSourceItem,
    ManualSportsItem,
    SourceItemResponse,
    SourceResponse,
    SourceUpdate,
    SourceValues,
    SportsItemResponse,
)
from app.services.content_source_ai import extract_with_localai
from app.services.content_source_extract import (
    MANILA,
    ExtractedItem,
    ExtractedMatch,
    digest,
    extract_feed,
    extract_sports,
    extract_website,
    listing_pagination_urls,
)
from app.services.monitoring.health_service import HealthService
from app.services.scanner.browser import PlaywrightFallbackAdapter
from app.services.scanner.exceptions import (
    BrowserUnavailableError,
    ResponseTooLargeError,
    RobotsDisallowedError,
    ScannerError,
    SSRFBlockedError,
)
from app.services.scanner.html import is_javascript_shell
from app.services.scanner.robots import RobotsPolicyChecker, RobotsRateLimitedError
from app.services.scanner.security import FetchedResponse, SafeHttpFetcher
from app.services.web_fetch_service import (
    WebFetchError,
    _classify_browser_error,
    _is_antibot_challenge,
    get_effective_web_fetch_config,
)

SUPPORTED_TYPES = {"rss_feed", "news_feed", "website_page", "sports_schedule", "custom"}
MANUAL_FALLBACK = "Add a verified public link and reference using the manual form."
NO_ADAPTER = f"No authorized automatic adapter is configured. {MANUAL_FALLBACK}"
REDIRECT_CODES = {301, 302, 303, 307, 308}
MAX_SOURCES_PER_RUN = 10
FETCH_LEASE = timedelta(minutes=10)
NBA_EASTERN = ZoneInfo("America/New_York")


def _is_nba_schedule_url(url: str) -> bool:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    path = parsed.path.rstrip("/").lower()
    return host in {"nba.com", "www.nba.com"} and path in {"/schedule", "/games"}


def _supported(source: ContentSource) -> bool:
    return bool(
        source.source_url
        and source.source_type != "manual_reference"
        and (source.source_type in SUPPORTED_TYPES or source.record_fetch_instructions)
    )


def _generated_id(value: str) -> bool:
    return value.startswith(("event:", "pba:"))


def _schedule_needs_render(html: str) -> bool:
    if "<script" not in html.casefold():
        return False
    if re.search(r'SportsEvent|"(?:startDate|gameDateTimeUTC|match_datetime_utc)"', html, re.I):
        return False
    page = BeautifulSoup(html, "html.parser")
    if page.select_one("time[datetime]"):
        return False
    for node in page.select("nav, footer, header, aside, script, style"):
        node.decompose()
    return not re.search(
        r"\b(?:[0-2]?\d:[0-5]\d|20\d\d[-/]\d{1,2}[-/]\d{1,2})\b",
        page.get_text(" ", strip=True),
    )


def _pair(match: ExtractedMatch | SportsScheduleItem) -> tuple[str, tuple[str, ...]]:
    names = (" ".join(name.casefold().split()) for name in (match.team_a, match.team_b))
    return match.league.casefold().strip(), tuple(sorted(names))


def _reported_day(row: ExtractedMatch | SportsScheduleItem) -> str:
    # Compare partial labels without ever inferring a year, timezone or kickoff.
    label = " ".join((row.reported_date or "").casefold().split())
    return re.sub(r"^(?:mon|tue|wed|thu|fri|sat|sun)\w*,?\s+", "", label)


def _match_record(
    match: SportsScheduleItem | ExtractedMatch, retrieved_at: datetime
) -> dict[str, Any]:
    start = ensure_utc(match.starts_at)
    local = start.astimezone(MANILA) if start else None
    return {
        "external_match_id": None if _generated_id(match.original_id) else match.original_id,
        "record_type": "sports_schedule",
        "sport": match.sport,
        "league": match.league,
        "team_a": match.team_a,
        "team_b": match.team_b,
        "match_date": local.date().isoformat() if local else None,
        "match_time": local.time().isoformat() if local else None,
        "source_timezone": match.source_timezone,
        "match_datetime_utc": start.isoformat() if start else None,
        "match_datetime_manila": local.isoformat() if local else None,
        "venue": match.venue,
        "match_status": match.status,
        "source_url": match.source_url,
        "retrieved_at": ensure_utc(retrieved_at).isoformat(),
    }


def _naive_utc(value: datetime | None) -> datetime | None:
    return value.astimezone(UTC).replace(tzinfo=None) if value else None


def _retry_seconds(raw: str | None) -> int:
    if raw:
        try:
            return min(315_576_000, max(60, int(raw)))
        except ValueError:
            try:
                time = parsedate_to_datetime(raw)
                return min(315_576_000, max(60, int((time - datetime.now(UTC)).total_seconds())))
            except (TypeError, ValueError, OverflowError):
                pass
    return 900


class ContentSourceService:
    def __init__(self, db: Session, settings: Settings) -> None:
        self.db = db
        self.repo = SQLAlchemyContentSourceRepository(db)
        self.settings = settings

    def _source(self, source_id: int, *, lock: bool = False) -> ContentSource:
        source = self.repo.get(source_id, lock=lock)
        if source is None:
            raise NotFoundError("Content source not found.")
        return source

    @staticmethod
    def _values(
        source: ContentSource, website_ids: list[int], medium_ids: list[int]
    ) -> dict[str, Any]:
        return {
            "name": source.name,
            "source_type": source.source_type,
            "source_url": source.source_url,
            "usage_modes": source.usage_modes,
            "instructions": source.instructions,
            "record_fetch_instructions": source.record_fetch_instructions,
            "platform_instructions": source.platform_instructions,
            "refresh_interval_minutes": source.refresh_interval_minutes,
            "is_active": source.is_active,
            "website_ids": website_ids,
            "medium_ids": medium_ids,
        }

    def _response(
        self, source: ContentSource, website_ids: list[int], medium_ids: list[int]
    ) -> SourceResponse:
        return SourceResponse(
            **self._values(source, website_ids, medium_ids),
            id=source.id,
            archived_at=ensure_utc(source.archived_at),
            last_checked_at=ensure_utc(source.last_checked_at),
            last_success_at=ensure_utc(source.last_success_at),
            retry_after_at=ensure_utc(source.retry_after_at),
            retrieval_status=source.retrieval_status,
            retrieval_message=source.retrieval_message,
            last_refresh_counts=source.last_refresh_counts,
            created_at=ensure_utc(source.created_at),
            updated_at=ensure_utc(source.updated_at),
        )

    def list_sources(self, website_id: int | None = None) -> list[SourceResponse]:
        rows = self.repo.list_sources(website_id)
        websites, mediums = self.repo.assignments([source.id for source in rows])
        return [self._response(source, websites[source.id], mediums[source.id]) for source in rows]

    def get_source(self, source_id: int) -> SourceResponse:
        source = self._source(source_id)
        websites, mediums = self.repo.assignments([source_id])
        return self._response(source, websites[source_id], mediums[source_id])

    def _save(self, source: ContentSource, data: SourceValues) -> SourceResponse:
        if not self.repo.website_ids_exist(data.website_ids):
            raise ValidationAppError("Select existing websites.")
        if not self.repo.medium_ids_exist(data.medium_ids):
            raise ValidationAppError("Select existing medium accounts.")
        for key, value in data.model_dump(exclude={"website_ids", "medium_ids"}).items():
            setattr(source, key, value)
        if not _supported(source) and (
            source.retrieval_status is None or source.retrieval_status == "not_checked"
        ):
            source.retrieval_status, source.retrieval_message = "manual_required", NO_ADAPTER
        self.repo.save_assignments(source, data.website_ids, data.medium_ids)
        self.db.commit()
        return self.get_source(source.id)

    def create_source(self, data: SourceValues) -> SourceResponse:
        return self._save(ContentSource(), data)

    def update_source(self, source_id: int, update: SourceUpdate) -> SourceResponse:
        source = self._source(source_id, lock=True)
        if source.archived_at is not None:
            raise ConflictError("Restore the source before editing it.")
        websites, mediums = self.repo.assignments([source_id])
        data = self._values(source, websites[source_id], mediums[source_id])
        changes = update.model_dump(exclude_unset=True)
        data.update(changes)
        try:
            checked = SourceValues.model_validate(data)
        except ValidationError as exc:
            raise ValidationAppError(
                " ".join(error["msg"] for error in exc.errors(include_url=False))
            ) from exc
        if source.source_type != checked.source_type or source.source_url != checked.source_url:
            if self.repo.list_items(source_id, 1):
                raise ConflictError(
                    "Create a new source to change the URL or type after saving reference items."
                )
            source.etag = source.last_modified = source.last_checked_at = source.last_success_at = (
                None
            )
            source.retry_after_at = None
            self._clear_claim(source)
        elif source.record_fetch_instructions != checked.record_fetch_instructions:
            source.etag = source.last_modified = None
            self._clear_claim(source)
        elif not checked.is_active:
            if source.retrieval_status == "checking":
                self._clear_claim(source)
        return self._save(source, checked)

    def archive(self, source_id: int, *, archived: bool) -> SourceResponse:
        source = self._source(source_id, lock=True)
        if archived and source.archived_at is None:
            source.archived_at = utc_now_naive()
            if source.retrieval_status == "checking":
                self._clear_claim(source)
        elif not archived and source.archived_at is not None:
            source.archived_at = None
        self.db.commit()
        return self.get_source(source_id)

    def resolve_refresh_website(self, website_id: int | None, source_id: int | None = None) -> int:
        if website_id is not None:
            return website_id
        active = self.repo.active_website_ids()
        if source_id is not None:
            assigned, _ = self.repo.assignments([source_id])
            if assigned[source_id]:
                active = [sid for sid in active if sid in assigned[source_id]]
        if not active:
            raise ValidationAppError("Activate a website before refreshing content sources.")
        return active[0]

    def require_assignment(self, source_id: int, website_id: int) -> None:
        source = self._source(source_id)
        if source.archived_at or not source.is_active:
            raise ConflictError("Activate the source before refreshing it.")
        if not _supported(source):
            raise ValidationAppError(
                "Add a public source URL and record fetching instructions or use manual entry."
            )
        if not self.repo.assigned(source_id, website_id):
            raise ValidationAppError("Choose an active website assigned to this source.")
        if source.retry_after_at and source.retry_after_at > utc_now_naive():
            raise ConflictError(source.retrieval_message or "Wait for the provider cooldown.")

    def list_items(self, source_id: int, limit: int = 100) -> list[SourceItemResponse]:
        self._source(source_id)
        return [self._item_response(row) for row in self.repo.list_items(source_id, limit)]

    @staticmethod
    def _item_response(row: ContentSourceItem) -> SourceItemResponse:
        return SourceItemResponse.model_validate(row).model_copy(
            update={
                "published_at": ensure_utc(row.published_at),
                "retrieved_at": ensure_utc(row.retrieved_at),
            }
        )

    @staticmethod
    def _sports_response(
        row: SportsScheduleItem, item: ContentSourceItem | None = None
    ) -> SportsItemResponse:
        starts = ensure_utc(row.starts_at)
        return SportsItemResponse.model_validate(row).model_copy(
            update={
                "starts_at": starts,
                "starts_at_manila": starts.astimezone(MANILA) if starts else None,
                "updated_at": ensure_utc(row.updated_at),
                "structured_data": _match_record(
                    row, item.retrieved_at if item else row.updated_at
                ),
            }
        )

    def list_sports(self, source_id: int, limit: int = 100) -> list[SportsItemResponse]:
        self._source(source_id)
        rows = self.repo.list_matches(source_id, limit)
        items = self.repo.match_projections(source_id, [row.identity_hash for row in rows])
        return [self._sports_response(row, items.get(row.identity_hash)) for row in rows]

    def _upsert_item(
        self, source_id: int, item: ExtractedItem, *, now: datetime,
        counts: Counter[str] | None = None,
    ) -> tuple[ContentSourceItem, bool]:
        identity = digest(item.original_id or item.source_url)
        values = asdict(item)
        values["published_at"] = _naive_utc(item.published_at)
        if item.structured_data is not None:
            values["structured_data"] = {
                **item.structured_data, "source_url": item.source_url,
                "retrieved_at": ensure_utc(now).isoformat(),
            }
        stable = dict(values)
        structured = stable.pop("structured_data", None)
        if structured:
            stable["structured_data"] = {
                key: value for key, value in sorted(structured.items()) if key != "retrieved_at"
            }
        content_hash = digest(stable)
        row = self.repo.item(source_id, identity)
        if counts is not None and row and row.retrieval_method == "manual":
            counts["skipped"] += 1
            return row, False
        if row and row.content_hash == content_hash:
            row.retrieved_at = now
            row.structured_data = values["structured_data"]
            if counts is not None:
                counts["skipped"] += 1
            return row, False
        if counts is not None:
            counts["added" if row is None else "updated"] += 1
        if row is None:
            row = ContentSourceItem(source_id=source_id, identity_hash=identity)
            self.repo.add_item(row)
        for field, value in values.items():
            setattr(row, field, value)
        row.content_hash = content_hash
        row.retrieved_at = now
        return row, True

    def _upsert_match(
        self, source_id: int, match: ExtractedMatch, *, method: str, now: datetime,
        counts: Counter[str] | None = None,
    ) -> tuple[SportsScheduleItem, bool]:
        identity = digest(match.original_id)
        row = self.repo.match(source_id, identity)
        if row and method != "manual":
            reference = self.repo.item(source_id, identity)
            if reference and reference.retrieval_method == "manual":
                if counts is not None:
                    counts["skipped"] += 1
                return row, False
        values = asdict(match)
        values["starts_at"] = _naive_utc(match.starts_at)
        if row is None:
            row = SportsScheduleItem(source_id=source_id, identity_hash=identity)
            self.repo.add_item(row)
        for field, value in values.items():
            setattr(row, field, value)
        projection = replace(
            match.as_source_item(method), structured_data=_match_record(match, now)
        )
        _, changed = self._upsert_item(source_id, projection, now=now, counts=counts)
        return row, changed

    def add_manual_item(self, source_id: int, manual: ManualSourceItem) -> SourceItemResponse:
        source = self._source(source_id, lock=True)
        if source.archived_at:
            raise ConflictError("Restore the source before adding reference items.")
        original_id = manual.original_id
        if source.source_type == "sports_schedule":
            # An unstructured reference cannot replace the normalized facts for a match.
            original_id = f"reference:{digest(original_id or manual.source_url)}"
        item = ExtractedItem(
            manual.source_url,
            original_id,
            manual.title,
            manual.extracted_text,
            manual.published_at,
            "manual",
        )
        row, _ = self._upsert_item(source_id, item, now=utc_now_naive())
        self.db.commit()
        return self._item_response(row)

    def add_manual_match(self, source_id: int, manual: ManualSportsItem) -> SportsItemResponse:
        source = self._source(source_id, lock=True)
        if source.archived_at or source.source_type != "sports_schedule":
            raise ConflictError(
                "Add verified matches only to an unarchived sports schedule source."
            )
        match = ExtractedMatch(**manual.model_dump())
        row, _ = self._upsert_match(source_id, match, method="manual", now=utc_now_naive())
        self.db.commit()
        return self._sports_response(row)

    def automation_sources(
        self, sites: list[int], kind: str, now: datetime,
    ) -> list[tuple[int, int]]:
        """Pick a single eligible assignment per due resource, including unrestricted sources."""
        source_type = "sports_schedule" if kind == "sports_schedule_sync" else None
        sources = self.repo.list_sources(source_type=source_type, active_only=True)
        assignments, _ = self.repo.assignments([row.id for row in sources])
        targets = []
        for source in sources:
            if not _supported(source) or not self._due(source, now):
                continue
            assigned = assignments[source.id]
            owner = next((site for site in sites if not assigned or site in assigned), None)
            if owner is not None:
                targets.append((source.id, owner))
        return targets

    def refresh_plan(self, website_id: int, source_type: str | None = None) -> dict[str, int]:
        now = utc_now_naive()
        sources = self.repo.list_sources(website_id, source_type=source_type, active_only=True)
        supported = [
            source
            for source in sources
            if _supported(source)
        ]
        return {
            "assigned_sources": len(sources),
            "supported_sources": len(supported),
            "due_sources": sum(self._due(source, now) for source in supported),
            "manual_sources": len(sources) - len(supported),
        }

    @staticmethod
    def _due(source: ContentSource, now: datetime, *, force: bool = False) -> bool:
        if source.retrieval_status == "checking" and source.last_checked_at:
            return source.last_checked_at + FETCH_LEASE <= now
        if source.retry_after_at is not None:
            return source.retry_after_at <= now
        if force or source.last_checked_at is None:
            return True
        if source.retrieval_status == "transient_error":
            return source.last_checked_at + timedelta(minutes=1) <= now
        return source.last_checked_at + timedelta(minutes=source.refresh_interval_minutes) <= now

    @staticmethod
    def _clear_claim(source: ContentSource) -> None:
        source.last_checked_at = None
        source.retrieval_status = "not_checked"
        source.retrieval_message = None

    def _claim(self, source_id: int, website_id: int, *, force: bool) -> tuple | None:
        source = self._source(source_id, lock=True)
        now = utc_now_naive().replace(microsecond=0)
        if (
            not self._due(source, now, force=force)
            or not source.is_active
            or source.archived_at
            or not self.repo.assigned(source_id, website_id, lock=True)
        ):
            self.db.rollback()
            return None
        claim = (
            now, source.source_type, source.source_url, source.etag, source.last_modified,
            source.record_fetch_instructions,
        )
        source.last_checked_at = now
        source.retrieval_status = "checking"
        source.retrieval_message = None
        self.db.commit()
        return claim

    def _resources_ready(self) -> bool:
        overrides = SQLAlchemySettingsRepository(self.db).list_all()
        effective = {
            row.setting_key: row.value_json
            for row in overrides
            if row.setting_key.startswith("resources.") and row.value_json is not None
        }
        health = HealthService(settings=self.settings).get_system_resources(
            effective_settings=effective
        )
        return health.guardian_status != "critical"

    def refresh_for_website(
        self,
        website_id: int,
        source_type: str | None = None,
        *,
        source_ids: set[int] | None = None,
        force: bool = False,
        use_localai: bool = False,
    ) -> dict[str, Any]:
        now = utc_now_naive()
        sources = self.repo.list_sources(website_id, source_type=source_type, active_only=True)
        if source_ids is not None:
            sources = [source for source in sources if source.id in source_ids]
        due_ids = [source.id for source in sources if self._due(source, now, force=force)]
        counts: Counter[str] = Counter()
        for key in (
            "processed",
            "succeeded",
            "skipped",
            "failed",
            "api_calls",
            "updated_items",
            "updated_sports",
        ):
            counts[key] = 0
        counts["skipped"] = len(sources) - len(due_ids)
        details: list[dict[str, Any]] = []
        retry_after = None
        public_settings = self.settings.model_copy(update={"scanner_trusted_internal_hosts": ""})
        fetcher = SafeHttpFetcher(settings=public_settings)
        robots = RobotsPolicyChecker(
            fetcher=fetcher, user_agent=self.settings.scanner_user_agent, strict_errors=True
        )
        try:
            for source_id in due_ids[:MAX_SOURCES_PER_RUN]:
                if not self._resources_ready():
                    retry_after = max(retry_after or 0, 60)
                    details.append(
                        {"status": "deferred", "message": "Resource Guardian detected pressure."}
                    )
                    break
                if (claim := self._claim(source_id, website_id, force=force)) is None:
                    counts["skipped"] += 1
                    continue
                outcome = self._retrieve(
                    source_id, website_id, claim, fetcher, robots, use_localai=use_localai
                )
                details.append(outcome)
                counts["processed"] += 1
                counts["api_calls"] += outcome.pop("requests", 0)
                counts["updated_items"] += outcome.pop("updated_items", 0)
                counts["updated_sports"] += outcome.pop("updated_sports", 0)
                if outcome["status"] in {"ok", "partial", "not_modified"}:
                    counts["succeeded"] += 1
                elif outcome["status"] in {"manual_required", "discarded"}:
                    counts["skipped"] += 1
                else:
                    counts["failed"] += 1
                if delay := outcome.pop("retry_after_seconds", None):
                    retry_after = max(retry_after or 0, delay)
                    # Preserve provider backoff for any other source sharing its origin.
                    break
        finally:
            fetcher.close()
        if len(due_ids) > MAX_SOURCES_PER_RUN:
            details.append(
                {
                    "status": "batch_limit",
                    "message": f"{len(due_ids) - MAX_SOURCES_PER_RUN} sources remain due.",
                }
            )
        return {
            **counts,
            "summary": f"Checked {counts['processed']} of {len(sources)} assigned sources.",
            "sources": details,
            "retry_after_seconds": retry_after,
        }

    def _fetch_source(
        self,
        url: str,
        etag: str | None,
        last_modified: str | None,
        fetcher: SafeHttpFetcher,
        robots: RobotsPolicyChecker,
        requests: Counter[str],
        *,
        schedule: bool = False,
    ) -> FetchedResponse:
        wf_config = get_effective_web_fetch_config(self.db, self.settings)
        if not wf_config.enabled:
            raise WebFetchError(
                "Web Fetch is disabled. Enable Web Fetch in AI Management settings "
                "or set WEB_FETCH_ENABLED=true.",
                code="WEB_FETCH_DISABLED",
                status_code=503,
            )
        target = url
        for hop in range(self.settings.scanner_max_redirects + 1):
            if not robots.is_allowed(target):
                raise RobotsDisallowedError("Retrieval prohibited by the source's robots policy.")
            requests["content"] += 1
            response = fetcher.fetch(
                target,
                etag=etag if hop == 0 else None,
                last_modified=last_modified if hop == 0 else None,
                max_bytes=wf_config.max_content_size,
                timeout_seconds=min(
                    wf_config.timeout_seconds, self.settings.scanner_request_timeout_seconds
                ),
                max_retries=0,
                stop_on_redirect=True,
            )
            if _is_antibot_challenge(response):
                return response
            if response.status_code == 200 and (
                "html" in response.headers.get("content-type", "").lower()
                or b"<html" in response.content[:1000].lower()
            ) and not (schedule and _is_nba_schedule_url(response.final_url)) and (
                is_javascript_shell(response.text)
                or (schedule and _schedule_needs_render(response.text))
            ):
                if not wf_config.playwright_fallback:
                    raise BrowserUnavailableError(
                        "JavaScript rendering is required for this page, "
                        "but Playwright fallback is disabled."
                    )
                browser = PlaywrightFallbackAdapter(
                    settings=self.settings.model_copy(
                        update={
                            "scanner_trusted_internal_hosts": "",
                            "scanner_enable_playwright": wf_config.playwright_fallback,
                            "scanner_request_timeout_seconds": wf_config.timeout_seconds,
                            "scanner_max_response_bytes": wf_config.max_content_size,
                        }
                    ),
                    fetcher=fetcher,
                )
                try:
                    html = browser.render_html(
                        response.final_url, initial_response=response, robots=robots
                    )
                except BrowserUnavailableError as exc:
                    classified = _classify_browser_error(exc)
                    raise BrowserUnavailableError(classified.detail) from exc
                # Shell validators cannot confirm the data loaded by the browser.
                return replace(
                    response, content=html.encode(), etag=None, last_modified=None,
                    headers={**response.headers, "content-type": "text/html; charset=utf-8"},
                )
            if response.status_code not in REDIRECT_CODES:
                return response
            target = response.final_url
        raise ScannerError("The public source exceeded the redirect limit.")

    def _fetch_nba_ssr_matches(
        self,
        fetcher: SafeHttpFetcher,
        robots: RobotsPolicyChecker,
        requests: Counter[str],
    ) -> list[ExtractedMatch]:
        """Fetch official server-rendered NBA game cards across today and upcoming days."""
        today_et = datetime.now(NBA_EASTERN).date()
        # Cover a week planned on Monday through the following Monday's games.
        urls = [
            f"https://www.nba.com/games?date={(today_et + timedelta(days=offset)).isoformat()}"
            for offset in range(8)
        ]
        by_id: dict[str, ExtractedMatch] = {}
        for target_url in urls:
            resp = self._fetch_source(
                target_url, None, None, fetcher, robots, requests, schedule=True
            )
            if resp.status_code == 429:
                raise RobotsRateLimitedError(resp.headers.get("retry-after"))
            if resp.status_code != 200:
                raise ScannerError(f"NBA game data returned HTTP {resp.status_code}.")
            for match in extract_sports(resp):
                by_id[match.original_id] = match
        return sorted(by_id.values(), key=lambda row: (
            row.status not in {"scheduled", "rescheduled"},
            _naive_utc(row.starts_at) or datetime.max,
        ))

    def _collect_website_listing_items(
        self,
        response: FetchedResponse,
        fetcher: SafeHttpFetcher,
        robots: RobotsPolicyChecker,
        requests: Counter[str],
        *,
        target_min: int = 12,
    ) -> list[ExtractedItem]:
        items = extract_website(response)
        if not (2 <= len(items) < target_min):
            return items
        soup = BeautifulSoup(response.text, "html.parser")
        next_urls = listing_pagination_urls(soup, response.final_url, max_pages=2)
        if not next_urls:
            return items
        seen_urls = {item.source_url for item in items}
        combined = list(items)
        for next_url in next_urls:
            if len(combined) >= target_min:
                break
            page_resp = self._fetch_source(next_url, None, None, fetcher, robots, requests)
            if page_resp.status_code == 429:
                raise RobotsRateLimitedError(page_resp.headers.get("retry-after"))
            if page_resp.status_code != 200:
                continue
            page_items = extract_website(page_resp)
            added_here = 0
            for entry in page_items:
                if entry.source_url not in seen_urls:
                    seen_urls.add(entry.source_url)
                    combined.append(entry)
                    added_here += 1
            if added_here == 0:
                break
        return combined

    def _reconcile(
        self, source_id: int, matches: list[ExtractedMatch]
    ) -> list[ExtractedMatch]:
        """Keep the item ID through corrections while preserving separate future meetings."""
        existing: dict[tuple, list[SportsScheduleItem]] = {}
        for league in {match.league for match in matches}:
            for row in self.repo.matching_teams(source_id, league):
                existing.setdefault(_pair(row), []).append(row)
        incoming = {match.original_id for match in matches}
        known = {row.original_id for rows in existing.values() for row in rows}
        counts = Counter(_pair(match) for match in matches)
        result = []
        for match in matches:
            if match.original_id in known:
                result.append(match)
                continue
            pair = _pair(match)
            candidates = [
                row for row in existing.get(pair, [])
                if row.original_id not in incoming
                and (_generated_id(row.original_id) or _generated_id(match.original_id))
            ]
            exact = [
                r for r in candidates if (
                    match.starts_at and r.starts_at == _naive_utc(match.starts_at)
                ) or (
                    (not match.starts_at or not r.starts_at)
                    and _reported_day(match) and _reported_day(match) == _reported_day(r)
                )
            ]
            if len(exact) > 1 and match.reported_time:
                exact = [r for r in exact if r.reported_time == match.reported_time]
            if exact:
                candidates = exact
            elif counts[pair] == 1:
                candidates = [
                    row for row in candidates
                    if row.status not in {"completed", "cancelled"}
                    and (
                        match.status in {"cancelled", "postponed", "rescheduled"}
                        or row.status == "postponed"
                        or (row.starts_at and match.starts_at and abs(
                            row.starts_at - _naive_utc(match.starts_at)
                        ) <= timedelta(days=3))
                    )
                ]
            else:
                candidates = []
            if len(candidates) == 1:
                prior = candidates[0]
                incoming.add(prior.original_id)
                item = self.repo.item(source_id, prior.identity_hash)
                if _generated_id(match.original_id) or (item and item.retrieval_method == "manual"):
                    match = replace(match, original_id=prior.original_id)
                else:
                    prior.original_id = match.original_id
                    prior.identity_hash = digest(match.original_id)
                    if item:
                        item.original_id = prior.original_id
                        item.identity_hash = prior.identity_hash
                    self.db.flush()
                incoming.add(match.original_id)
            result.append(match)
        return result

    def _save_records(
        self, source: ContentSource, checked_at: datetime, entries: list[ExtractedItem],
        matches: list[ExtractedMatch], counts: Counter[str], method: str,
    ) -> None:
        by_id = {entry.original_id or entry.source_url: entry for entry in entries}
        fixtures = {match.original_id: match for match in matches}
        official = {
            (_pair(row), row.starts_at) for row in fixtures.values()
            if row.starts_at and not _generated_id(row.original_id)
        }
        fixtures = {
            key: row for key, row in fixtures.items()
            if not _generated_id(key) or (_pair(row), row.starts_at) not in official
        }
        counts["retrieved"] = len(entries) + len(matches) + counts["invalid"]
        counts["skipped"] = len(entries) + len(matches) - len(by_id) - len(fixtures)
        for entry in by_id.values():
            self._upsert_item(source.id, entry, now=checked_at, counts=counts)
        if fixtures:
            for match in self._reconcile(source.id, list(fixtures.values())):
                self._upsert_match(
                    source.id, match, method=method, now=checked_at, counts=counts
                )

    def _retrieve(
        self,
        source_id: int,
        website_id: int,
        claim: tuple,
        fetcher: SafeHttpFetcher,
        robots: RobotsPolicyChecker,
        *,
        use_localai: bool = False,
    ) -> dict[str, Any]:
        checked_at, source_type, url, etag, last_modified, *extra = claim
        instructions = extra[0] if extra else None
        ai_requested = bool(instructions or use_localai or source_type == "sports_schedule")
        counts = Counter(dict.fromkeys(("retrieved", "added", "updated", "skipped", "invalid"), 0))
        status = "manual_required"
        message = NO_ADAPTER
        entries: list[ExtractedItem] = []
        matches: list[ExtractedMatch] = []
        requests: Counter[str] = Counter()
        response = None
        delay = None
        if url and source_type != "manual_reference" and (
            source_type in SUPPORTED_TYPES or instructions
        ):
            try:
                response = self._fetch_source(
                    url, etag, last_modified, fetcher, robots, requests,
                    schedule=source_type == "sports_schedule",
                )
                status, message = (
                    "manual_required",
                    f"No supported public content was found. {MANUAL_FALLBACK}",
                )
                if response.not_modified:
                    status, message = (
                        "not_modified",
                        "The provider reports that cached content is current.",
                    )
                elif response.status_code in {401, 403}:
                    message = (
                        f"The provider restricted access (HTTP {response.status_code}). "
                        f"{MANUAL_FALLBACK}"
                    )
                elif response.status_code == 429:
                    delay = _retry_seconds(response.headers.get("retry-after"))
                    status, message = (
                        "rate_limited",
                        "HTTP 429 received. Refresh is paused for the provider cooldown.",
                    )
                elif response.status_code >= 500:
                    status, message = (
                        "transient_error",
                        f"The source returned HTTP {response.status_code}.",
                    )
                    delay = 60
                elif not 200 <= response.status_code < 300:
                    status, message = (
                        "http_error",
                        f"The source returned HTTP {response.status_code}.",
                    )
                elif ai_requested:
                    pre_matches: list[ExtractedMatch] = []
                    pre_items: list[ExtractedItem] = []
                    if source_type == "sports_schedule":
                        pre_matches = extract_sports(response)
                        if not pre_matches and _is_nba_schedule_url(response.final_url):
                            pre_matches = self._fetch_nba_ssr_matches(fetcher, robots, requests)
                            # The schedule shell's validators don't cover the dated pages.
                            response = replace(response, etag=None, last_modified=None)
                    elif source_type in {"website_page", "custom"} and not (
                        response.text.lstrip().startswith(("[", "{"))
                    ):
                        collected = self._collect_website_listing_items(
                            response, fetcher, robots, requests
                        )
                        if len(collected) >= 2:
                            pre_items = collected
                            if requests["content"] > 1:
                                response = replace(response, etag=None, last_modified=None)

                    default = (
                        "Extract confirmed fixtures and any changes to existing match schedules."
                        if source_type == "sports_schedule" else
                        "Extract distinct records with their titles, links and readable content."
                    )
                    request = instructions or default
                    if source_type == "sports_schedule":
                        # Supply the public league identity separately from the page. Neither
                        # a season, a kickoff timezone nor the match status follows from this.
                        league = {
                            "nba.com": "NBA", "pba.ph": "PBA",
                        }.get((urlsplit(response.final_url).hostname or "").removeprefix("www."))
                        if league:
                            request += f"\nSource league: {league}. Sport: Basketball."
                    extracted = extract_with_localai(
                        response,
                        source_type=source_type,
                        instructions=request,
                        db=self.db,
                        settings=self.settings,
                        pre_extracted_items=pre_items or None,
                        pre_extracted_matches=pre_matches or None,
                    )
                    counts["invalid"] = extracted.invalid
                    # The candidates aren't approved records until LocalAI applies the
                    # administrator's selection. Keep the existing cache on failure.
                    if extracted.error or not (extracted.items or extracted.matches):
                        status = "extraction_error"
                        message = extracted.error or "No valid records found in the supplied data."
                        delay = extracted.retry_after_seconds
                    else:
                        entries, matches = extracted.items, extracted.matches
                        incomplete = any(
                            row.starts_at is None or row.status == "unknown" for row in matches
                        )
                        status = "partial" if extracted.invalid or incomplete else "ok"
                        message = "Saved validated LocalAI records."
                        if incomplete:
                            message += " Verify incomplete dates or statuses before planning."
                        if extracted.invalid:
                            message += f" Rejected {extracted.invalid} invalid records."
                else:
                    if source_type in {"rss_feed", "news_feed"}:
                        entries = extract_feed(response)
                    if source_type in {"website_page", "custom"} or (
                        source_type == "news_feed"
                        and not entries
                        and "html" in response.headers.get("content-type", "")
                    ):
                        entries = self._collect_website_listing_items(
                            response, fetcher, robots, requests
                        )
                    if entries:
                        status, message = "ok", "Refreshed cached source references."
            except RobotsRateLimitedError as exc:
                status, message, delay = (
                    "rate_limited",
                    "The source returned HTTP 429 while checking its robots policy.",
                    _retry_seconds(exc.retry_after),
                )
            except (SSRFBlockedError, RobotsDisallowedError):
                status, message = (
                    "blocked",
                    "The outbound URL or its robots policy prevented retrieval.",
                )
            except ResponseTooLargeError:
                status, message = (
                    "manual_required",
                    f"The public response exceeded the retrieval limit. {MANUAL_FALLBACK}",
                )
            except WebFetchError as exc:
                if exc.code == "WEB_FETCH_RATE_LIMITED":
                    status, message, delay = (
                        "rate_limited",
                        exc.detail,
                        exc.retry_after_seconds or 900,
                    )
                elif exc.code in {"WEB_FETCH_SSRF_BLOCKED", "WEB_FETCH_ROBOTS_BLOCKED"}:
                    status, message = "blocked", exc.detail
                elif exc.code in {
                    "WEB_FETCH_CHROMIUM_MISSING",
                    "WEB_FETCH_PLAYWRIGHT_ERROR",
                    "WEB_FETCH_JS_REQUIRED",
                }:
                    status, message = "render_error", exc.detail
                elif exc.code == "WEB_FETCH_DISABLED":
                    status, message = "manual_required", exc.detail
                else:
                    status, message, delay = "transient_error", exc.detail, 60
            except BrowserUnavailableError as exc:
                status, message = "render_error", str(exc)
            except ScannerError as exc:
                status, message, delay = "transient_error", str(exc), 60
            except (ValueError, TypeError, OverflowError, RecursionError) as exc:
                status, message = "extraction_error", f"Invalid source data: {exc}"
                counts["invalid"] += 1
        message = redact_text(message)[:600]
        source = self._source(source_id, lock=True)
        if (
            source.last_checked_at != checked_at
            or source.retrieval_status != "checking"
            or source.source_url != url
            or source.source_type != source_type
            or source.record_fetch_instructions != instructions
            or not source.is_active
            or source.archived_at
            or not self.repo.assigned(source_id, website_id, lock=True)
        ):
            self.db.rollback()
            return {"source_id": source_id, "status": "discarded", "requests": requests["content"]}
        source.retrieval_status, source.retrieval_message = status, message
        source.retry_after_at = utc_now_naive() + timedelta(seconds=delay) if delay else None
        if status == "not_modified" and source_type == "sports_schedule" and source.last_success_at:
            for item in self.repo.current_sports_items(source_id, source.last_success_at):
                item.retrieved_at = checked_at
                if item.structured_data:
                    item.structured_data = {
                        **item.structured_data, "retrieved_at": ensure_utc(checked_at).isoformat()
                    }
                counts["skipped"] += 1
        if status in {"ok", "partial", "not_modified"} and response:
            source.last_success_at = checked_at
            if response.etag or status != "not_modified":
                source.etag = response.etag[:400] if response.etag else None
            if response.last_modified or status != "not_modified":
                source.last_modified = (
                    response.last_modified[:120] if response.last_modified else None
                )
        try:
            if status != "not_modified":
                self._save_records(
                    source, checked_at, entries, matches, counts,
                    "localai_schedule",
                )
            source.last_refresh_counts = dict(counts)
            self.db.commit()
        except SQLAlchemyError as exc:
            self.db.rollback()
            source = self._source(source_id, lock=True)
            if source.last_checked_at != checked_at or source.retrieval_status != "checking":
                self.db.rollback()
                raise
            status = "storage_error"
            message = f"Could not save the refresh ({type(exc).__name__}). Prior records kept."
            counts["added"] = counts["updated"] = 0
            source.last_refresh_counts = dict(counts)
            source.retrieval_status, source.retrieval_message = status, message
            self.db.commit()
        updated = counts["added"] + counts["updated"]
        return {
            "source_id": source_id,
            "status": status,
            "message": message,
            "requests": requests["content"],
            "counts": dict(counts),
            "updated_items": updated,
            "updated_sports": updated if matches else 0,
            "retry_after_seconds": delay,
        }
