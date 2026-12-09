from __future__ import annotations

from collections import Counter
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.config import Settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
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
from app.services.content_source_extract import (
    MANILA,
    ExtractedItem,
    ExtractedMatch,
    digest,
    extract_feed,
    extract_sports,
    extract_website,
)
from app.services.monitoring.health_service import HealthService
from app.services.scanner.exceptions import (
    ResponseTooLargeError,
    RobotsDisallowedError,
    ScannerError,
    SSRFBlockedError,
)
from app.services.scanner.robots import RobotsPolicyChecker, RobotsRateLimitedError
from app.services.scanner.security import FetchedResponse, SafeHttpFetcher

SUPPORTED_TYPES = {"rss_feed", "news_feed", "website_page", "sports_schedule", "custom"}
MANUAL_FALLBACK = "Add a verified public link and reference using the manual form."
NO_ADAPTER = f"No authorized automatic adapter is configured. {MANUAL_FALLBACK}"
REDIRECT_CODES = {301, 302, 303, 307, 308}
MAX_SOURCES_PER_RUN = 10
FETCH_LEASE = timedelta(minutes=10)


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
        if not self.repo.medium_ids_exist(data.medium_ids):
            raise ValidationAppError("Select existing medium accounts.")
        for key, value in data.model_dump(exclude={"website_ids", "medium_ids"}).items():
            setattr(source, key, value)
        if (data.source_type not in SUPPORTED_TYPES or not data.source_url) and (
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
        changes.pop("website_ids", None)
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

    def resolve_refresh_website(self, website_id: int | None) -> int:
        if website_id is not None:
            return website_id
        active = self.repo.active_website_ids()
        if not active:
            raise ValidationAppError("Activate a website before refreshing content sources.")
        return active[0]

    def require_assignment(self, source_id: int, website_id: int) -> None:
        source = self._source(source_id)
        if source.archived_at or not source.is_active:
            raise ConflictError("Activate the source before refreshing it.")
        if not self.repo.assigned(source_id, website_id):
            raise ValidationAppError("Activate the selected website before refreshing sources.")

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
    def _sports_response(row: SportsScheduleItem) -> SportsItemResponse:
        starts = ensure_utc(row.starts_at)
        return SportsItemResponse.model_validate(row).model_copy(
            update={
                "starts_at": starts,
                "starts_at_manila": starts.astimezone(MANILA) if starts else None,
                "updated_at": ensure_utc(row.updated_at),
            }
        )

    def list_sports(self, source_id: int, limit: int = 100) -> list[SportsItemResponse]:
        self._source(source_id)
        return [self._sports_response(row) for row in self.repo.list_matches(source_id, limit)]

    def _upsert_item(
        self, source_id: int, item: ExtractedItem, *, now: datetime
    ) -> tuple[ContentSourceItem, bool]:
        identity = digest(item.original_id or item.source_url)
        values = asdict(item)
        values["published_at"] = _naive_utc(item.published_at)
        content_hash = digest(values)
        row = self.repo.item(source_id, identity)
        if row and row.content_hash == content_hash:
            return row, False
        if row is None:
            row = ContentSourceItem(source_id=source_id, identity_hash=identity)
            self.repo.add_item(row)
        for field, value in values.items():
            setattr(row, field, value)
        row.content_hash = content_hash
        row.retrieved_at = now
        return row, True

    def _upsert_match(
        self, source_id: int, match: ExtractedMatch, *, method: str, now: datetime
    ) -> tuple[SportsScheduleItem, bool]:
        identity = digest(match.original_id)
        row = self.repo.match(source_id, identity)
        if row and method != "manual":
            reference = self.repo.item(source_id, identity)
            if reference and reference.retrieval_method == "manual":
                return row, False
        values = asdict(match)
        values["starts_at"] = _naive_utc(match.starts_at)
        if row is None:
            row = SportsScheduleItem(source_id=source_id, identity_hash=identity)
            self.repo.add_item(row)
        for field, value in values.items():
            setattr(row, field, value)
        item, changed = self._upsert_item(source_id, match.as_source_item(method), now=now)
        if not changed and method != "manual":
            item.retrieved_at = now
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

    def refresh_plan(self, website_id: int, source_type: str | None = None) -> dict[str, int]:
        now = utc_now_naive()
        sources = self.repo.list_sources(website_id, source_type=source_type, active_only=True)
        supported = [
            source
            for source in sources
            if source.source_url and source.source_type in SUPPORTED_TYPES
        ]
        return {
            "assigned_sources": len(sources),
            "supported_sources": len(supported),
            "due_sources": sum(self._due(source, now) for source in supported),
            "manual_sources": len(sources) - len(supported),
        }

    @staticmethod
    def _due(source: ContentSource, now: datetime) -> bool:
        if source.last_checked_at is None:
            return True
        if source.retrieval_status == "checking":
            return source.last_checked_at + FETCH_LEASE <= now
        if source.retry_after_at is not None:
            return source.retry_after_at <= now
        if source.retrieval_status == "transient_error":
            return source.last_checked_at + timedelta(minutes=1) <= now
        return source.last_checked_at + timedelta(minutes=source.refresh_interval_minutes) <= now

    @staticmethod
    def _clear_claim(source: ContentSource) -> None:
        source.last_checked_at = None
        source.retrieval_status = "not_checked"
        source.retrieval_message = None

    def _claim(self, source_id: int, website_id: int) -> tuple | None:
        source = self._source(source_id, lock=True)
        now = utc_now_naive().replace(microsecond=0)
        if (
            not self._due(source, now)
            or not source.is_active
            or source.archived_at
            or not self.repo.assigned(source_id, website_id, lock=True)
        ):
            self.db.rollback()
            return None
        claim = (now, source.source_type, source.source_url, source.etag, source.last_modified)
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
    ) -> dict[str, Any]:
        now = utc_now_naive()
        sources = self.repo.list_sources(website_id, source_type=source_type, active_only=True)
        if source_ids is not None:
            sources = [source for source in sources if source.id in source_ids]
        due_ids = [source.id for source in sources if self._due(source, now)]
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
                if (claim := self._claim(source_id, website_id)) is None:
                    counts["skipped"] += 1
                    continue
                outcome = self._retrieve(source_id, website_id, claim, fetcher, robots)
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
    ) -> FetchedResponse:
        target = url
        for hop in range(self.settings.scanner_max_redirects + 1):
            if not robots.is_allowed(target):
                raise RobotsDisallowedError("Retrieval prohibited by the source's robots policy.")
            requests["content"] += 1
            response = fetcher.fetch(
                target,
                etag=etag if hop == 0 else None,
                last_modified=last_modified if hop == 0 else None,
                max_bytes=2_000_000,
                timeout_seconds=min(15, self.settings.scanner_request_timeout_seconds),
                max_retries=0,
                stop_on_redirect=True,
            )
            if response.status_code not in REDIRECT_CODES:
                return response
            target = response.final_url
        raise ScannerError("The public source exceeded the redirect limit.")

    def _retrieve(
        self,
        source_id: int,
        website_id: int,
        claim: tuple,
        fetcher: SafeHttpFetcher,
        robots: RobotsPolicyChecker,
    ) -> dict[str, Any]:
        checked_at, source_type, url, etag, last_modified = claim
        status = "manual_required"
        message = NO_ADAPTER
        entries: list[ExtractedItem] = []
        matches: list[ExtractedMatch] = []
        requests: Counter[str] = Counter()
        response = None
        delay = None
        if url and source_type in SUPPORTED_TYPES:
            try:
                response = self._fetch_source(url, etag, last_modified, fetcher, robots, requests)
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
                elif source_type == "sports_schedule":
                    matches = extract_sports(response)
                    if matches:
                        partial = any(
                            match.starts_at is None or match.status == "unknown"
                            for match in matches
                        )
                        status = "partial" if partial else "ok"
                        message = (
                            "Saved public match facts. Verify incomplete dates or statuses "
                            "before planning posts."
                            if partial
                            else "Refreshed verified public schedule records."
                        )
                else:
                    if source_type in {"rss_feed", "news_feed"}:
                        entries = extract_feed(response)
                    if source_type in {"website_page", "custom"} or (
                        source_type == "news_feed"
                        and not entries
                        and "html" in response.headers.get("content-type", "")
                    ):
                        entries = extract_website(response)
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
            except ScannerError:
                status, message, delay = "transient_error", "The source could not be reached.", 60
        source = self._source(source_id, lock=True)
        if (
            source.last_checked_at != checked_at
            or source.retrieval_status != "checking"
            or source.source_url != url
            or source.source_type != source_type
            or not source.is_active
            or source.archived_at
            or not self.repo.assigned(source_id, website_id, lock=True)
        ):
            self.db.rollback()
            return {"source_id": source_id, "status": "discarded", "requests": requests["content"]}
        source.retrieval_status, source.retrieval_message = status, message
        source.retry_after_at = utc_now_naive() + timedelta(seconds=delay) if delay else None
        if status in {"ok", "partial", "not_modified"} and response:
            source.last_success_at = utc_now_naive()
            if response.etag or status != "not_modified":
                source.etag = response.etag[:400] if response.etag else None
            if response.last_modified or status != "not_modified":
                source.last_modified = (
                    response.last_modified[:120] if response.last_modified else None
                )
        entries_by_id = {entry.original_id or entry.source_url: entry for entry in entries}
        matches_by_id = {match.original_id: match for match in matches}
        updated_items = sum(
            self._upsert_item(source_id, entry, now=checked_at)[1]
            for entry in entries_by_id.values()
        )
        updated_sports = sum(
            self._upsert_match(source_id, match, method="http_schedule", now=checked_at)[1]
            for match in matches_by_id.values()
        )
        self.db.commit()
        return {
            "source_id": source_id,
            "status": status,
            "message": message,
            "requests": requests["content"],
            "updated_items": updated_items + updated_sports,
            "updated_sports": updated_sports,
            "retry_after_seconds": delay,
        }
