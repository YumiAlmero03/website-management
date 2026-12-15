from __future__ import annotations

import contextlib
import json
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from math import ceil
from typing import Any
from urllib.parse import quote, urlparse, urlunparse
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from sqlalchemy import LargeBinary, and_, cast, func, literal, or_, select
from sqlalchemy.orm import Session

from app.config import BACKEND_ROOT, Settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.core.logging import get_logger
from app.core.security import decrypt_secret
from app.models.activity_log import ActivityLog
from app.models.base import utc_now_naive
from app.models.indexing import IndexingHistory, IndexingJob
from app.models.platform import Platform
from app.models.social_post import SocialPost
from app.models.social_profile import SocialProfile
from app.models.website import Website
from app.models.website_content import WebsiteContent
from app.models.website_discovery_source import WebsiteDiscoverySource
from app.models.website_scan_log import WebsiteScanLog
from app.repositories.indexing_repo import (
    MANAGED_RECHECK_PREFIX,
    abandon_orphaned_recheck,
    reset_mismatched_inspections,
)
from app.services.monitoring.health_service import HealthService
from app.services.publishers.backlinks import (
    backlink_exists,
    property_authorizes_url,
    publication_permalink,
)
from app.services.scanner.exceptions import ScannerError, SSRFBlockedError
from app.services.scanner.security import SafeHttpFetcher

logger = get_logger("indexing")

_GOOGLE_UNINDEXED_COVERAGE = {
    "crawled - currently not indexed",
    "discovered - currently not indexed",
    "url is unknown to google",
}
_GOOGLE_INELIGIBLE_COVERAGE_MARKERS = (
    "blocked",
    "canonical",
    "duplicate",
    "noindex",
    "not found",
    "redirect",
    "server error",
    "soft 404",
)


def google_index_classification(
    index_result: dict[str, Any], *, inspection_url: str | None = None,
) -> str:
    verdict = str(index_result.get("verdict") or "").strip().upper()
    coverage = str(index_result.get("coverageState") or "").casefold()
    coverage = " ".join(coverage.replace("–", "-").replace("—", "-").split())
    indexed = verdict == "PASS" and "not indexed" not in coverage and (
        coverage == "submitted and indexed" or coverage.startswith(("indexed", "url is on google"))
    )
    if inspection_url:
        canonical_fields = ("googleCanonical",) if indexed else ("googleCanonical", "userCanonical")
        try:
            target = IndexingService._normalized_url(inspection_url)
            for field in canonical_fields:
                canonical = index_result.get(field)
                if (
                    isinstance(canonical, str)
                    and canonical.strip()
                    and IndexingService._normalized_url(canonical) != target
                ):
                    return "ineligible"
        except ValueError:
            return "ineligible"

    if indexed:
        return "indexed"
    if verdict not in {"NEUTRAL", "FAIL"} or not coverage:
        return "unknown"

    indexing_state = index_result.get("indexingState")
    robots_state = index_result.get("robotsTxtState")
    fetch_state = index_result.get("pageFetchState")
    if (
        any(marker in coverage for marker in _GOOGLE_INELIGIBLE_COVERAGE_MARKERS)
        or str(indexing_state or "").startswith("BLOCKED_")
        or robots_state == "DISALLOWED"
        or (fetch_state and fetch_state not in ("SUCCESSFUL", "PAGE_FETCH_STATE_UNSPECIFIED"))
    ):
        return "ineligible"
    return "not_indexed" if coverage in _GOOGLE_UNINDEXED_COVERAGE else "unknown"


class IndexingQuotaExceeded(RuntimeError):
    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("Google Search Console URL Inspection quota is temporarily exhausted.")
        self.retry_after_seconds = retry_after_seconds


class IndexingPermissionDenied(RuntimeError):
    """Raised when Google rejects Indexing/Search Console submission due to permissions."""


class IndexingService:
    MAX_URLS = 10
    DAILY_INSPECTION_LIMIT = 200
    STALE_TIMEOUT_MINUTES = 30
    SEARCH_CONSOLE_SITES_URL = "https://www.googleapis.com/webmasters/v3/sites"
    INDEXING_PUBLISH_URL = "https://indexing.googleapis.com/v3/urlNotifications:publish"
    GSC_READONLY_SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
    GSC_WEBMASTERS_SCOPE = "https://www.googleapis.com/auth/webmasters"
    INDEXING_API_SCOPE = "https://www.googleapis.com/auth/indexing"

    def __init__(
        self,
        *,
        db: Session,
        settings: Settings,
        health_service: HealthService,
        dispatcher: Any = None,
        fetcher: SafeHttpFetcher | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.health_service = health_service
        self.dispatcher = dispatcher
        self.fetcher = fetcher or SafeHttpFetcher(settings=settings)

    def get_status(self, website_id: int) -> dict[str, Any]:
        job = self.db.execute(
            select(IndexingJob)
            .where(IndexingJob.website_id == website_id)
            .where(IndexingJob.status.in_(("queued", "processing", "deferred")))
            .order_by(IndexingJob.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        if job is not None:
            return {
                "state": job.status,
                "progress": job.progress_count,
                "total": job.requested_count,
                "processed": job.processed_count,
                "indexed": job.indexed_count,
                "skipped": job.skipped_count,
                "ready": job.ready_count,
                "failed": job.failed_count,
            }
        latest = self.db.execute(
            select(IndexingJob)
            .where(IndexingJob.website_id == website_id)
            .order_by(IndexingJob.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        if latest is not None:
            return {
                "state": latest.status,
                "progress": latest.progress_count,
                "total": latest.requested_count,
                "processed": latest.processed_count,
                "indexed": latest.indexed_count,
                "skipped": latest.skipped_count,
                "ready": latest.ready_count,
                "failed": latest.failed_count,
            }
        return {
            "state": "idle",
            "progress": 0,
            "total": 0,
            "processed": 0,
            "indexed": 0,
            "skipped": 0,
            "ready": 0,
            "failed": 0,
        }

    def _dispatch_job(self, job_id: int) -> None:
        if self.dispatcher is not None:
            self.dispatcher(job_id)
            return

        log_file = None
        with contextlib.suppress(OSError):
            log_dir = self.settings.resolved_storage_root / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            log_file = (log_dir / "indexing-worker.log").open("ab")

        try:
            subprocess.Popen(
                [sys.executable, "-m", "app.cli", "run-indexing-job", "--job-id", str(job_id)],
                cwd=str(BACKEND_ROOT),
                stdout=log_file if log_file is not None else subprocess.DEVNULL,
                stderr=log_file if log_file is not None else subprocess.DEVNULL,
                start_new_session=True,
            )
        finally:
            if log_file is not None:
                with contextlib.suppress(OSError):
                    log_file.close()

    def _website_service_account_json(self, website: Website) -> str | None:
        encrypted = getattr(website, "encrypted_gsc_service_account_json", None)
        if encrypted:
            return decrypt_secret(encrypted, self.settings.app_encryption_key)
        return self.settings.google_service_account_json.strip() or None

    def test_google_account(self, website_id: int) -> dict[str, Any]:
        website = self.db.get(Website, website_id)
        if website is None:
            raise NotFoundError(f"Website #{website_id} not found.")
        property_url = (website.gsc_property_url or "").strip()
        if not property_url:
            raise ValidationAppError(
                "Configure and save the authorized Search Console property before testing."
            )
        service_account_json = self._website_service_account_json(website)
        if not service_account_json:
            raise ValidationAppError(
                "Upload a Google service-account JSON file in Website Settings before testing."
            )

        try:
            account = json.loads(service_account_json)
            if not isinstance(account, dict):
                raise ValueError("Service-account JSON must be an object.")
            account_email = str(account.get("client_email") or "").strip()
            if not account_email:
                raise ValueError("Service-account email is missing.")
            token = self._get_access_token(service_account_json)
            response = httpx.get(
                self.SEARCH_CONSOLE_SITES_URL,
                headers={"Authorization": f"Bearer {token}"},
                timeout=20,
            )
            response.raise_for_status()
            payload = response.json()
        except httpx.HTTPStatusError as exc:
            raise ValidationAppError(
                f"Google rejected the account test (HTTP {exc.response.status_code})."
            ) from exc
        except (httpx.RequestError, RuntimeError, TypeError, ValueError) as exc:
            raise ValidationAppError(
                "Could not verify the Google service account. "
                "Check the key and network, then retry."
            ) from exc

        entries = payload.get("siteEntry", []) if isinstance(payload, dict) else []
        if not isinstance(entries, list) or not any(
            isinstance(entry, dict) and entry.get("siteUrl") == property_url
            for entry in entries
        ):
            raise ValidationAppError(
                "Google authentication succeeded, but this account cannot access the configured "
                "Search Console property. Add the service-account email as a property user."
            )

        verified_at = utc_now_naive()
        website.gsc_property_verified_at = verified_at
        self.db.commit()
        logger.info(
            "Google account verified for website #%s (%s)",
            website.id,
            property_url,
            extra={
                "structured_extra": {
                    "website_id": website.id,
                    "property_url": property_url,
                    "account_email": account_email,
                }
            },
        )
        return {
            "connected": True,
            "account_email": account_email,
            "property_url": property_url,
            "verified_at": verified_at,
        }

    def _has_verified_credentials(self, website: Website | None) -> bool:
        if website is None:
            return False
        if not (website.gsc_property_url or "").strip():
            return False
        if not (
            getattr(website, "encrypted_gsc_service_account_json", None)
            or self.settings.google_service_account_json.strip()
        ):
            return False
        return bool(website.gsc_property_verified_at)

    def _require_verified_website(self, website: Website | None, website_id: int) -> Website:
        if website is None:
            raise NotFoundError(f"Website #{website_id} not found.")
        if not (website.gsc_property_url or "").strip():
            raise ValidationAppError(
                "Configure an authorized Google Search Console property before indexing."
            )
        if not (
            getattr(website, "encrypted_gsc_service_account_json", None)
            or self.settings.google_service_account_json.strip()
        ):
            raise ValidationAppError(
                "Upload a Google service-account JSON file in Website Settings before indexing."
            )
        if not website.gsc_property_verified_at:
            raise ValidationAppError(
                "Test the Google service account against this Search Console property "
                "before indexing."
            )
        return website

    def start(
        self, website_id: int, *, limit: int = MAX_URLS, attempted_since: datetime | None = None
    ) -> dict[str, Any]:
        self._require_verified_website(
            self.db.get(Website, website_id, with_for_update=True),
            website_id,
        )
        if self.recover_stale_jobs(website_id=website_id):
            self.db.get(Website, website_id, with_for_update=True, populate_existing=True)
        active = self._active_indexing_job(website_id, manual=True)
        if active is not None:
            if getattr(active, "job_uuid", "").startswith(MANAGED_RECHECK_PREFIX):
                raise ConflictError("An active Automation run owns this indexing job.")
            if active.status == "deferred":
                if active.available_at > utc_now_naive():
                    return self.get_status(website_id)
                active.status = "queued"
                active.deferred_reason = None
                self.db.commit()
                self._dispatch_job(active.id)
                return self.get_status(website_id)
            raise ConflictError("An indexing job is already active for this website.")

        candidates = (
            select(WebsiteContent)
            .where(WebsiteContent.website_id == website_id)
            .where(WebsiteContent.is_excluded.is_(False))
            .where(WebsiteContent.extraction_status != "failed")
            .where(WebsiteContent.google_index_status != "indexed")
            .where(WebsiteContent.google_index_status.not_in(("queued", "pending")))
            .order_by(
                (WebsiteContent.google_index_status == "uninspected").desc(),
                WebsiteContent.google_index_last_attempt_at.asc(),
                WebsiteContent.first_discovered_at.asc(),
                WebsiteContent.id.asc(),
            )
        )
        if attempted_since is not None:
            candidates = candidates.where(
                or_(
                    WebsiteContent.google_index_last_attempt_at.is_(None),
                    WebsiteContent.google_index_last_attempt_at < attempted_since,
                )
            )
        rows = self.db.execute(candidates).scalars()

        selected: list[WebsiteContent] = []
        seen: set[str] = set()
        for row in rows:
            url = row.url.strip()
            parsed = urlparse(url)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                continue
            normalized_url = urlunparse(
                (
                    parsed.scheme.lower(),
                    parsed.netloc.lower(),
                    parsed.path or "/",
                    parsed.params,
                    parsed.query,
                    "",
                )
            )
            if normalized_url in seen:
                continue
            seen.add(normalized_url)
            selected.append(row)
            if len(selected) == limit:
                break

        if not selected:
            raise ValidationAppError("No eligible URLs are available for indexing.")

        prior_statuses = {row.id: row.google_index_status for row in selected}
        job = self._create_indexing_job(website_id, selected, job_uuid=str(uuid.uuid4()))
        try:
            self._dispatch_job(job.id)
        except OSError as exc:
            job.status = "failed"
            job.error_message = f"Worker launch failed: {exc}"[:500]
            for row in selected:
                row.google_index_status = prior_statuses[row.id]
            self.db.commit()
            raise ValidationAppError(
                "The indexing worker could not be launched; the queued URLs were restored."
            ) from exc
        return self.get_status(website_id)

    def _active_indexing_job(
        self, website_id: int, *, manual: bool = False,
    ) -> IndexingJob | None:
        stmt = (
            select(IndexingJob)
            .where(
                IndexingJob.website_id == website_id,
                IndexingJob.status.in_(("queued", "processing", "deferred")),
            )
            .limit(1)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        active = self.db.execute(stmt).scalar_one_or_none()
        if (
            active is not None
            and getattr(active, "job_uuid", "").startswith(MANAGED_RECHECK_PREFIX)
            and abandon_orphaned_recheck(
                self.db, active, now=utc_now_naive(), allow_paused_release=manual,
                managed_schedules=self.settings.automation_managed_schedules,
            )
        ):
            self.db.commit()
            self.db.get(Website, website_id, with_for_update=True, populate_existing=True)
            return self.db.execute(stmt).scalar_one_or_none()
        return active

    def _create_indexing_job(
        self, website_id: int, selected: list[WebsiteContent], *, job_uuid: str,
        mark_queued: bool = True,
    ) -> IndexingJob:
        now = utc_now_naive()
        job = IndexingJob(
            job_uuid=job_uuid,
            website_id=website_id,
            status="queued",
            requested_count=len(selected),
            progress_count=0,
            processed_count=0,
            indexed_count=0,
            skipped_count=0,
            ready_count=0,
            failed_count=0,
            content_ids_json=[row.id for row in selected],
            available_at=now,
        )
        self.db.add(job)
        self.db.flush()
        if mark_queued:
            for row in selected:
                row.google_index_status = "queued"
        self.db.commit()
        self.db.refresh(job)
        return job

    def record_indexing_request(
        self, website_id: int, content_id: int, *, requested_at: datetime | None,
    ) -> dict[str, Any]:
        """Record the administrator's prior Search Console request for later observation."""
        now = utc_now_naive()
        when = (requested_at or now)
        if when.tzinfo is not None:
            when = when.astimezone(UTC).replace(tzinfo=None)
        if when > now:
            raise ValidationAppError("The indexing request date must be in the past.")
        website = self.db.get(Website, website_id, with_for_update=True)
        content = self.db.get(WebsiteContent, content_id, with_for_update=True)
        if website is None or content is None or content.website_id != website_id:
            raise NotFoundError("The content URL does not belong to this website.")
        url = content.url.strip()
        if content.is_excluded or not (
            website.gsc_property_verified_at and self._property_authorizes(website, url)
        ):
            raise ValidationAppError(
                "Record requests only for eligible URLs on a verified property."
            )
        existing = self.db.scalar(
            select(IndexingHistory).where(
                IndexingHistory.website_content_id == content_id,
                cast(IndexingHistory.url, LargeBinary) == cast(literal(url), LargeBinary),
                IndexingHistory.outcome == "request_recorded",
                IndexingHistory.created_at >= now - timedelta(minutes=5),
            ).order_by(IndexingHistory.id.desc()).limit(1)
        )
        if existing is not None:
            return {
                "content_id": content_id, "url": url,
                "requested_at": existing.details_json["requested_at"],
            }
        requested_iso = when.replace(tzinfo=UTC).isoformat(timespec="seconds")
        self.db.add(IndexingHistory(
            website_id=website_id,
            website_content_id=content_id,
            url=url,
            outcome="request_recorded",
            details_json={
                "request_confirmed": True,
                "source": "administrator_reported",
                "requested_at": requested_iso,
            },
        ))
        self.db.commit()
        return {"content_id": content_id, "url": url, "requested_at": requested_iso}

    def run_confirmed_rechecks(self, website_id: int, *, automation_run_id: int) -> dict[str, Any]:
        """Process only explicitly recorded requests. Never dispatch an ordinary indexing batch."""
        self.recover_stale_jobs(website_id=website_id)
        site = self.db.get(Website, website_id, with_for_update=True)
        if site is None or not site.gsc_property_verified_at:
            raise ValidationAppError("A verified Search Console property is required.")
        property_url = (site.gsc_property_url or "").strip()
        now = utc_now_naive()
        child_key = f"{MANAGED_RECHECK_PREFIX}{automation_run_id}"
        child = self.db.scalar(
            select(IndexingJob).where(
                IndexingJob.website_id == website_id, IndexingJob.job_uuid == child_key,
            )
        )
        if child is None or child.status == "cancelled":
            active = self._active_indexing_job(website_id)
            if active is not None:
                raise ConflictError("Another indexing job already owns this website.")
        if child is None:
            evidence = self._recorded_request_query(
                website_id, WebsiteContent.id, func.trim(WebsiteContent.url), now,
            ).exists()
            candidates = list(self.db.scalars(
                select(WebsiteContent)
                .where(
                    WebsiteContent.website_id == website_id,
                    WebsiteContent.is_excluded.is_(False),
                    WebsiteContent.google_index_status.not_in(("indexed", "queued", "pending")),
                    or_(
                        WebsiteContent.google_index_last_attempt_at.is_(None),
                        WebsiteContent.google_index_last_attempt_at <= now - timedelta(days=1),
                    ),
                    evidence,
                )
                .order_by(
                    WebsiteContent.google_index_last_attempt_at.asc(), WebsiteContent.id.asc(),
                )
                .limit(self.MAX_URLS * 4)
            ))
            candidates = [item for item in candidates if self._property_authorizes(site, item.url)]
            if not candidates:
                return self._recheck_summary("No recorded indexing requests are due for a recheck.")
            available = self._inspection_budget(property_url, now)
            if available <= 0:
                return {
                    **self._recheck_summary("The Search Console inspection budget is used."),
                    "worker_status": "deferred",
                    "retry_after_seconds": 3600,
                }
            child = self._create_indexing_job(
                website_id, candidates[: self.MAX_URLS], job_uuid=child_key, mark_queued=False,
            )
        elif child.status == "cancelled":
            # Automation can retry a failed owner after orphan cleanup released its capacity.
            child.status = "deferred" if child.available_at > now else "queued"
            child.completed_at = None
            self.db.commit()
        if child.status in {"queued", "deferred"}:
            child = self.execute_job(
                child.id, verify_backlinks=False, automation_run_id=automation_run_id,
            )
        retry = (
            ceil((child.available_at - utc_now_naive()).total_seconds())
            if child.available_at else 0
        )
        if child.status == "cancelled":
            # A paused owner's idle child can be released while a worker is preparing to resume it.
            return {
                **self._recheck_summary("Idle indexing capacity was released for manual work."),
                "worker_status": "deferred",
                "retry_after_seconds": 60,
            }
        return {
            **self._recheck_summary(f"URL inspection job #{child.id} is {child.status}."),
            "processed": child.processed_count,
            "succeeded": child.indexed_count + child.ready_count,
            "skipped": child.skipped_count,
            "failed": child.failed_count,
            "newly_indexed": child.indexed_count,
            "api_calls": None,
            "child_ids": [child.id],
            "worker_status": child.status,
            "retry_after_seconds": max(60, retry),
        }

    def _recorded_request_query(
        self, website_id: int, content_id: Any, url: Any, now: datetime,
    ) -> Any:
        exact_url = literal(url) if isinstance(url, str) else url
        cutoff = (now - timedelta(days=self.settings.automation_index_monitoring_days)).replace(
            tzinfo=UTC,
        ).isoformat(timespec="seconds")
        return select(IndexingHistory.id).where(
            IndexingHistory.website_id == website_id,
            IndexingHistory.website_content_id == content_id,
            cast(IndexingHistory.url, LargeBinary) == cast(exact_url, LargeBinary),
            IndexingHistory.details_json["request_confirmed"].as_boolean().is_(True),
            IndexingHistory.details_json["requested_at"].as_string() >= cutoff,
        )

    def _inspection_budget(self, property_url: str, now: datetime) -> int:
        used = self.db.scalar(
            select(func.count()).select_from(IndexingHistory)
            .join(Website, Website.id == IndexingHistory.website_id)
            .where(
                Website.gsc_property_url == property_url,
                IndexingHistory.created_at >= now - timedelta(days=1),
                IndexingHistory.outcome != "request_recorded",
                IndexingHistory.inspection_status != "unsupported_property",
            )
        )
        return max(0, self.settings.automation_index_daily_limit - int(used or 0))

    @staticmethod
    def _recheck_summary(message: str) -> dict[str, Any]:
        return {
            "summary": message, "processed": 0, "succeeded": 0,
            "skipped": 0, "failed": 0, "api_calls": 0,
        }

    def run_daily_indexing(self, *, execute_inline: bool = False) -> dict[str, Any]:
        if execute_inline:
            reset_mismatched_inspections(self.db)
        websites = list(
            self.db.execute(
                select(Website).where(Website.status == "active").order_by(Website.id.asc())
            ).scalars()
        )
        if not websites:
            raise ValidationAppError("No active websites are configured for indexing.")

        summary = {
            "state": "idle",
            "progress": 0,
            "total": 0,
            "processed": 0,
            "indexed": 0,
            "skipped": 0,
            "ready": 0,
            "failed": 0,
        }
        started_any = False
        last_error: ValidationAppError | ConflictError | None = None

        remaining = self.DAILY_INSPECTION_LIMIT
        day_start = None
        if execute_inline:
            day_start = datetime.now(ZoneInfo(self.settings.app_timezone)).replace(
                hour=0, minute=0, second=0, microsecond=0
            ).astimezone(UTC).replace(tzinfo=None)
            attempted = self.db.scalar(
                select(func.count()).select_from(IndexingHistory)
                .where(IndexingHistory.created_at >= day_start)
                .where(IndexingHistory.inspection_status != "unsupported_property")
            ) or 0
            remaining = max(0, remaining - attempted)

        for index, site in enumerate(websites):
            if execute_inline:
                if remaining <= 0:
                    break
                limit = max(1, remaining // (len(websites) - index))
                pending_job = self.db.execute(
                    select(IndexingJob)
                    .where(IndexingJob.website_id == site.id)
                    .where(IndexingJob.status.in_(("queued", "deferred")))
                    .where(IndexingJob.job_uuid.not_like(f"{MANAGED_RECHECK_PREFIX}%"))
                    .order_by(IndexingJob.id.desc())
                    .limit(1)
                ).scalar_one_or_none()
                if pending_job is not None:
                    before = pending_job.progress_count
                    done = self.execute_job(pending_job.id, limit=limit)
                    remaining -= done.progress_count - before + int(
                        done.status == "deferred" and done.progress_count - before < limit
                    )
                    st = self.get_status(site.id)
                    started_any = True
                    summary["state"] = done.status
                else:
                    orig_dispatcher = self.dispatcher
                    dispatched_ids: list[int] = []
                    self.dispatcher = lambda jid, _ids=dispatched_ids: _ids.append(jid)
                    try:
                        self.start(site.id, limit=limit, attempted_since=day_start)
                    except (ValidationAppError, ConflictError) as exc:
                        last_error = exc
                        continue
                    finally:
                        self.dispatcher = orig_dispatcher
                    for jid in dispatched_ids:
                        done = self.execute_job(jid)
                        remaining -= done.progress_count + int(
                            done.status == "deferred" and done.progress_count < limit
                        )
                    st = self.get_status(site.id)
                    started_any = True
            else:
                try:
                    st = self.start(site.id)
                    started_any = True
                except (ValidationAppError, ConflictError) as exc:
                    last_error = exc
                    st = self.get_status(site.id)

            if st["state"] in {"queued", "processing"} or (
                summary["state"] == "idle" and st["state"] != "idle"
            ):
                summary["state"] = st["state"]
            for key in ("progress", "total", "processed", "indexed", "skipped", "ready", "failed"):
                summary[key] += int(st.get(key, 0))

        if execute_inline and not self.settings.automation_managed_schedules:
            for site in websites:
                self._verify_published_backlinks(site.id)
        if not started_any and last_error is not None and not execute_inline:
            raise last_error
        return summary

    def _property_authorizes(self, website: Website, url: str) -> bool:
        return property_authorizes_url((website.gsc_property_url or "").strip(), url)

    def _get_access_token(
        self,
        service_account_json: str | None = None,
        *,
        scope: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> str:
        raw = (
            (service_account_json or "").strip()
            or self.settings.google_service_account_json.strip()
        )
        if not raw:
            raise RuntimeError("Google service-account credentials are not configured.")
        try:
            account = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise RuntimeError("Google service-account JSON is invalid.") from exc
        if not isinstance(account, dict):
            raise RuntimeError("Google service-account JSON must be an object.")
        key_data = account.get("private_key")
        client_email = account.get("client_email")
        token_uri = account.get("token_uri") or "https://oauth2.googleapis.com/token"
        if not key_data or not client_email:
            raise RuntimeError("Google service-account JSON is incomplete.")
        if token_uri != "https://oauth2.googleapis.com/token":
            raise RuntimeError("Google service-account token_uri is not supported.")

        now = int(time.time())
        header = {"alg": "RS256", "typ": "JWT"}
        payload = {
            "iss": client_email,
            "scope": scope or self.GSC_READONLY_SCOPE,
            "aud": token_uri,
            "iat": now,
            "exp": now + 3600,
        }
        import base64

        def enc(value: dict[str, Any]) -> str:
            body = json.dumps(value, separators=(",", ":"), sort_keys=True).encode()
            return base64.urlsafe_b64encode(body).rstrip(b"=").decode()

        signing_input = f"{enc(header)}.{enc(payload)}"
        key = serialization.load_pem_private_key(key_data.encode(), password=None)
        signature = key.sign(signing_input.encode(), padding.PKCS1v15(), hashes.SHA256())
        jwt = f"{signing_input}.{base64.urlsafe_b64encode(signature).rstrip(b'=').decode()}"
        if transport is not None:
            with httpx.Client(transport=transport, timeout=30.0) as client:
                response = client.post(
                    token_uri,
                    data={
                        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                        "assertion": jwt,
                    },
                )
        else:
            response = httpx.post(
                token_uri,
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                    "assertion": jwt,
                },
                timeout=30,
            )
        response.raise_for_status()
        token = str(response.json().get("access_token") or "").strip()
        if not token:
            raise RuntimeError("Google OAuth token response did not include access_token.")
        return token

    def get_access_token(
        self,
        service_account_json: str,
        *,
        scope: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> str:
        """Return an OAuth access token for a verified service account and scope."""
        return self._get_access_token(service_account_json, scope=scope, transport=transport)

    @staticmethod
    def _parse_google_error_details(response: httpx.Response) -> tuple[str, list[str]]:
        try:
            body = response.json()
        except ValueError:
            return "", []
        error = body.get("error") if isinstance(body, dict) else None
        if not isinstance(error, dict):
            return "", []
        reasons = [
            str(item.get("reason") or "")
            for item in error.get("errors", [])
            if isinstance(item, dict)
        ]
        message = str(error.get("message") or "").strip()
        status_text = str(error.get("status") or "").strip()
        reasons.extend([message, status_text])
        return message or status_text, reasons

    def _raise_for_google_status(
        self,
        response: httpx.Response,
        *,
        treat_403_as_permission: bool = False,
    ) -> None:
        if response.status_code in {403, 429}:
            detail, reasons = self._parse_google_error_details(response)
            combined = " ".join(reasons).lower()
            if response.status_code == 429 or any(
                marker in combined for marker in ("quota", "ratelimit", "rate limit")
            ):
                retry_after = response.headers.get("retry-after", "")
                try:
                    retry_seconds = max(60, min(86400, int(retry_after)))
                except ValueError:
                    retry_seconds = 900
                raise IndexingQuotaExceeded(retry_seconds)
            if response.status_code == 403 and treat_403_as_permission:
                raise IndexingPermissionDenied(
                    detail or "Google rejected the submission with HTTP 403 Permission Denied."
                )
        response.raise_for_status()

    def _inspect_url(
        self,
        site_url: str,
        inspection_url: str,
        service_account_json: str | None = None,
        *,
        access_token: str | None = None,
    ) -> dict[str, Any]:
        token = access_token or self._get_access_token(service_account_json)
        response = httpx.post(
            "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"inspectionUrl": inspection_url, "siteUrl": site_url},
            timeout=45,
        )
        self._raise_for_google_status(response)
        return response.json()

    def _publish_url_notification(
        self,
        url: str,
        service_account_json: str | None = None,
        *,
        access_token: str | None = None,
    ) -> dict[str, Any]:
        """Submit a URL_UPDATED notification via the Google Indexing API."""
        token = access_token or self._get_access_token(
            service_account_json, scope=self.INDEXING_API_SCOPE
        )
        response = httpx.post(
            self.INDEXING_PUBLISH_URL,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"url": url, "type": "URL_UPDATED"},
            timeout=45,
        )
        self._raise_for_google_status(response, treat_403_as_permission=True)
        try:
            data = response.json()
            return data if isinstance(data, dict) else {}
        except ValueError:
            return {}

    def _submit_sitemap(
        self,
        property_url: str,
        sitemap_url: str,
        service_account_json: str | None = None,
        *,
        access_token: str | None = None,
    ) -> int:
        """Submit a sitemap URL via the Google Search Console Sitemaps API."""
        token = access_token or self._get_access_token(
            service_account_json, scope=self.GSC_WEBMASTERS_SCOPE
        )
        encoded_site = quote(property_url, safe="")
        encoded_feed = quote(sitemap_url, safe="")
        response = httpx.put(
            f"{self.SEARCH_CONSOLE_SITES_URL}/{encoded_site}/sitemaps/{encoded_feed}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=30,
        )
        self._raise_for_google_status(response, treat_403_as_permission=True)
        return response.status_code

    def _technical_check(self, url: str) -> dict[str, Any]:
        try:
            response = self.fetcher.fetch(
                url,
                accept="text/html",
                max_bytes=min(self.settings.scanner_max_response_bytes, 1_048_576),
                timeout_seconds=20,
                max_retries=0,
                stop_on_redirect=False,
            )
        except (ScannerError, SSRFBlockedError, httpx.HTTPError) as exc:
            return {"status": "failed", "http_status": None, "error": str(exc)[:500]}
        soup = BeautifulSoup(response.text, "html.parser")
        robots = soup.find("meta", attrs={"name": "robots"})
        robots_content = str(robots.get("content") or "").lower() if robots else ""
        canonical = soup.find("link", attrs={"rel": "canonical"})
        canonical_url = str(canonical.get("href") or "").strip() if canonical else ""
        blocked = "noindex" in robots_content
        return {
            "status": "ready" if response.status_code == 200 and not blocked else "blocked",
            "http_status": response.status_code,
            "robots": robots_content or None,
            "canonical_url": canonical_url or None,
            "noindex": blocked,
        }

    def execute_job(
        self, job_id: int, *, limit: int | None = None, verify_backlinks: bool = True,
        automation_run_id: int | None = None,
    ) -> IndexingJob:
        self.recover_stale_jobs()
        job = self.db.get(IndexingJob, job_id, with_for_update=True, populate_existing=True)
        if job is None:
            raise NotFoundError(f"Indexing job #{job_id} not found.")
        managed = job.job_uuid.startswith(MANAGED_RECHECK_PREFIX)
        full_scan = job.job_uuid.startswith("fullscan-")
        if managed and job.job_uuid != f"{MANAGED_RECHECK_PREFIX}{automation_run_id}":
            raise ConflictError("Run this managed indexing job through its Automation owner.")
        if job.status not in {"queued", "deferred"}:
            return job
        if job.status == "deferred" and job.available_at > utc_now_naive():
            return job
        guardian = self.health_service.get_system_resources()
        if guardian.guardian_status == "critical":
            job.status = "deferred"
            job.deferred_reason = "Resource Guardian critical pressure."
            job.available_at = utc_now_naive() + timedelta(minutes=2)
            self.db.commit()
            return job

        job.status = "processing"
        job.started_at = utc_now_naive()
        job.heartbeat_at = utc_now_naive()
        self.db.commit()
        logger.info(
            "Executing indexing job #%s for website #%s (total_urls=%s, resumed_at=%s)",
            job.id,
            job.website_id,
            len(job.content_ids_json),
            job.progress_count,
            extra={
                "structured_extra": {
                    "job_id": job.id,
                    "website_id": job.website_id,
                    "total_urls": len(job.content_ids_json),
                    "progress_count": job.progress_count,
                }
            },
        )
        website = self.db.get(Website, job.website_id)
        if website is None:
            job.status = "failed"
            job.error_message = "Website no longer exists."
            self.db.commit()
            return job

        authorized_property = (website.gsc_property_url or "").strip() if managed else ""
        service_account_json = self._website_service_account_json(website)
        access_token: str | None = None
        pending_ids = job.content_ids_json[job.progress_count:]
        for content_id in pending_ids[:limit]:
            job.heartbeat_at = utc_now_naive()
            content = self.db.get(WebsiteContent, content_id)
            if content is None:
                job.failed_count += 1
                job.progress_count += 1
                self.db.commit()
                continue
            url = content.url.strip()
            if (
                (not full_scan and content.google_index_status == "indexed")
                or (
                    full_scan
                    and (
                        content.website_id != job.website_id
                        or content.is_excluded
                        or content.extraction_status != "extracted"
                    )
                )
            ):
                job.skipped_count += 1
                job.progress_count += 1
                job.processed_count += 1
                self.db.commit()
                continue
            now = utc_now_naive()
            if managed:
                # Recheck authorization and the recorded request even when resuming a native job.
                self.db.refresh(website)
                self.db.refresh(content)
                url = content.url.strip()
                request = self._recorded_request_query(job.website_id, content.id, url, now)
                if (
                    content.website_id != job.website_id or content.is_excluded
                    or content.google_index_status == "indexed"
                    or not website.gsc_property_verified_at
                    or (website.gsc_property_url or "").strip() != authorized_property
                    or not self._property_authorizes(website, url)
                    or self.db.scalar(request.limit(1)) is None
                ):
                    if content.google_index_status == "queued":
                        content.google_index_status = (
                            "not_indexed" if content.google_index_verdict in {"NEUTRAL", "FAIL"}
                            else "uninspected"
                        )
                    job.skipped_count += 1
                    job.progress_count += 1
                    job.processed_count += 1
                    self.db.commit()
                    continue
                if not self._inspection_budget(authorized_property, now):
                    job.status = "deferred"
                    job.deferred_reason = "The Search Console inspection budget is used."
                    job.available_at = now + timedelta(hours=1)
                    self.db.commit()
                    return job
            content.google_index_last_attempt_at = now

            if not self._property_authorizes(website, url):
                content.google_index_status = "unsupported_property"
                job.skipped_count += 1
                job.progress_count += 1
                job.processed_count += 1
                self.db.add(
                    IndexingHistory(
                        job_id=job.id,
                        website_id=job.website_id,
                        website_content_id=content.id,
                        url=url,
                        outcome="skipped",
                        inspection_status="unsupported_property",
                        technical_status="not_checked",
                        details_json={
                            "reason": ("URL is outside the configured authorized GSC property.")
                        },
                    )
                )
                self.db.commit()
                continue

            technical = self._technical_check(url)
            inspection: dict[str, Any] | None = None
            try:
                if access_token is None:
                    access_token = self._get_access_token(service_account_json)
                inspection = self._inspect_url(
                    website.gsc_property_url or "",
                    url,
                    service_account_json,
                    access_token=access_token,
                )
            except IndexingQuotaExceeded as exc:
                return self._defer_inspection(
                    job, content, url=url, technical_status=technical["status"],
                    retry_after_seconds=exc.retry_after_seconds,
                    reason=str(exc), inspection_status="quota_exceeded",
                )
            except (httpx.HTTPError, RuntimeError, TypeError, ValueError) as exc:
                if managed and self._transient_inspection_error(exc):
                    delay = self._transient_inspection_delay(job.id, content.id, exc)
                    return self._defer_inspection(
                        job, content, url=url, technical_status=technical["status"],
                        retry_after_seconds=delay,
                        reason="Search Console temporarily unavailable during URL inspection.",
                        inspection_status="transient_inspection_error",
                    )
                content.google_index_status = "failed"
                job.failed_count += 1
                job.progress_count += 1
                job.processed_count += 1
                self.db.add(
                    IndexingHistory(
                        job_id=job.id,
                        website_id=job.website_id,
                        website_content_id=content.id,
                        url=url,
                        outcome="failed",
                        inspection_status="inspection_error",
                        technical_status=technical["status"],
                        details_json=technical,
                        error_message=str(exc)[:500],
                    )
                )
                self.db.commit()
                continue

            result = inspection.get("inspectionResult") if isinstance(inspection, dict) else None
            raw_index_result = result.get("indexStatusResult") if isinstance(result, dict) else None
            index_result = raw_index_result if isinstance(raw_index_result, dict) else {}
            verdict = str(index_result.get("verdict") or "").strip()
            coverage = str(index_result.get("coverageState") or "").strip()
            content.google_index_verdict = verdict
            content.google_index_coverage_state = coverage
            content.google_index_inspection_json = inspection

            classification = google_index_classification(index_result, inspection_url=url)
            if classification == "indexed":
                content.google_index_status = "indexed"
                content.google_index_verified_at = now
                job.indexed_count += 1
                outcome = "indexed"
            elif classification == "not_indexed" and technical["status"] == "ready":
                content.google_index_status = "ready_to_request"
                job.ready_count += 1
                outcome = "ready"
            else:
                content.google_index_status = (
                    "failed" if classification == "unknown" else "technical_issue"
                )
                job.failed_count += 1
                outcome = "failed"

            job.progress_count += 1
            job.processed_count += 1
            self.db.add(
                IndexingHistory(
                    job_id=job.id,
                    website_id=job.website_id,
                    website_content_id=content.id,
                    url=url,
                    outcome=outcome,
                    inspection_status=coverage or verdict or "unknown",
                    technical_status=technical["status"],
                    details_json={
                        "technical": technical,
                        "inspection": {
                            "verdict": verdict,
                            "coverageState": coverage,
                        },
                        "request_confirmed": False,
                    },
                )
            )
            job.heartbeat_at = utc_now_naive()
            self.db.commit()

        if job.progress_count < len(job.content_ids_json):
            job.status = "queued"
            self.db.commit()
            return job

        if verify_backlinks and not full_scan and not self.settings.automation_managed_schedules:
            self._verify_published_backlinks(job.website_id)
        job.status = "completed"
        job.completed_at = utc_now_naive()
        self.db.commit()
        self.db.refresh(job)
        logger.info(
            "Completed indexing job #%s for website #%s: "
            "processed=%s indexed=%s ready=%s failed=%s skipped=%s",
            job.id,
            job.website_id,
            job.processed_count,
            job.indexed_count,
            job.ready_count,
            job.failed_count,
            job.skipped_count,
            extra={
                "structured_extra": {
                    "job_id": job.id,
                    "website_id": job.website_id,
                    "processed": job.processed_count,
                    "indexed": job.indexed_count,
                    "ready": job.ready_count,
                    "failed": job.failed_count,
                    "skipped": job.skipped_count,
                }
            },
        )
        return job

    @staticmethod
    def _transient_inspection_error(exc: Exception) -> bool:
        if isinstance(exc, httpx.HTTPStatusError):
            status = exc.response.status_code
            return status == 408 or 500 <= status < 600
        return isinstance(exc, httpx.TransportError)

    def _transient_inspection_delay(
        self, job_id: int, content_id: int, exc: Exception,
    ) -> int:
        attempts = self.db.scalar(
            select(func.count()).select_from(IndexingHistory).where(
                IndexingHistory.job_id == job_id,
                IndexingHistory.website_content_id == content_id,
                IndexingHistory.inspection_status == "transient_inspection_error",
            )
        )
        delay = min(3600, 60 * 2 ** min(int(attempts or 0), 6))
        if not isinstance(exc, httpx.HTTPStatusError):
            return delay
        retry_after = exc.response.headers.get("Retry-After", "").strip()
        if retry_after.isascii() and retry_after.isdigit() and len(retry_after) <= 8:
            return max(delay, min(86400, int(retry_after)))
        try:
            retry_at = parsedate_to_datetime(retry_after)
            if retry_at.tzinfo is not None:
                return max(delay, min(86400, ceil((retry_at - datetime.now(UTC)).total_seconds())))
        except (TypeError, ValueError, OverflowError):
            pass
        return delay

    def _defer_inspection(
        self, job: IndexingJob, content: WebsiteContent, *, url: str, technical_status: str,
        retry_after_seconds: int, reason: str, inspection_status: str,
    ) -> IndexingJob:
        now = utc_now_naive()
        job.status = "deferred"
        job.deferred_reason = reason
        job.available_at = now + timedelta(seconds=retry_after_seconds)
        self.db.add(IndexingHistory(
            job_id=job.id,
            website_id=job.website_id,
            website_content_id=content.id,
            url=url,
            outcome="deferred",
            inspection_status=inspection_status,
            technical_status=technical_status,
            details_json={"retry_after_seconds": retry_after_seconds},
            error_message=reason,
        ))
        job.heartbeat_at = now
        self.db.commit()
        self.db.refresh(job)
        return job

    def recover_stale_jobs(self, *, website_id: int | None = None) -> list[IndexingJob]:
        now = utc_now_naive()
        cutoff = now - timedelta(minutes=self.STALE_TIMEOUT_MINUTES)
        statement = select(IndexingJob).where(
            IndexingJob.status == "processing",
            or_(
                IndexingJob.heartbeat_at < cutoff,
                (
                    IndexingJob.heartbeat_at.is_(None)
                    & (IndexingJob.started_at < cutoff)
                ),
            ),
        )
        if website_id is not None:
            statement = statement.where(IndexingJob.website_id == website_id)
        stale_jobs = list(self.db.execute(statement.with_for_update()).scalars())
        for job in stale_jobs:
            job.status = "deferred"
            job.deferred_reason = (
                f"Recovered stale worker after {self.STALE_TIMEOUT_MINUTES} minutes."
            )
            job.available_at = now
            job.heartbeat_at = now
        if stale_jobs:
            self.db.commit()
        return stale_jobs

    def _verify_published_backlinks(self, website_id: int) -> None:
        retry_cutoff = utc_now_naive() - timedelta(hours=20)
        posts = self.db.execute(
            select(SocialPost, SocialProfile, Platform.platform_key, WebsiteContent.url)
            .join(SocialProfile, SocialProfile.id == SocialPost.social_profile_id)
            .join(Platform, Platform.id == SocialPost.platform_id)
            .outerjoin(WebsiteContent, WebsiteContent.id == SocialPost.website_content_id)
            .where(SocialPost.website_id == website_id)
            .where(SocialPost.publishing_status.in_(("published", "manually_published")))
            .where(SocialPost.published_url.is_not(None))
            .where(SocialPost.backlink_status != "found")
            .where(or_(
                SocialPost.backlink_checked_at.is_(None),
                SocialPost.backlink_checked_at < retry_cutoff,
            ))
            .order_by(SocialPost.backlink_checked_at.asc(), SocialPost.id.asc())
            .limit(10)
        ).all()
        for post, profile, platform, content_url in posts:
            target = (post.target_url_with_utm or post.source_url or content_url or "").strip()
            permalink = publication_permalink(post.published_url, profile, platform)
            if not target or not permalink:
                post.backlink_status = "not_checked"
            else:
                try:
                    fetched = self.fetcher.fetch(
                        permalink,
                        accept="text/html",
                        max_bytes=min(self.settings.scanner_max_response_bytes, 1_048_576),
                        timeout_seconds=8,
                        max_retries=0,
                    )
                    found = None
                    if fetched.status_code == 200:
                        found = backlink_exists(
                            fetched.text,
                            permalink=permalink,
                            final_url=fetched.final_url,
                            target=target,
                        )
                    post.backlink_status = (
                        "check_failed" if found is None else ("found" if found else "missing")
                    )
                except (ScannerError, SSRFBlockedError, httpx.HTTPError):
                    post.backlink_status = "check_failed"
            post.backlink_checked_at = utc_now_naive()
        if posts:
            self.db.commit()

    def _local_day_window_utc(
        self, now_utc: datetime | None = None
    ) -> tuple[datetime, datetime, datetime]:
        tz = ZoneInfo(self.settings.app_timezone)
        current = now_utc or datetime.now(UTC)
        now_local = current.astimezone(tz)
        day_start_naive = (
            now_local.replace(hour=0, minute=0, second=0, microsecond=0)
            .astimezone(UTC)
            .replace(tzinfo=None)
        )
        return day_start_naive, current.astimezone(UTC).replace(tzinfo=None), now_local

    def _remaining_daily_inspection_budget(self) -> int:
        day_start, _, _ = self._local_day_window_utc()
        attempted = (
            self.db.scalar(
                select(func.count())
                .select_from(IndexingHistory)
                .where(IndexingHistory.created_at >= day_start)
                .where(
                    IndexingHistory.outcome.in_(
                        ("indexed", "ready", "not_indexed", "failed", "deferred", "skipped")
                    )
                )
                .where(IndexingHistory.inspection_status != "unsupported_property")
            )
            or 0
        )
        return max(0, self.DAILY_INSPECTION_LIMIT - int(attempted))

    @staticmethod
    def _normalized_url(raw_url: str) -> str | None:
        parsed = urlparse(raw_url.strip())
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            return None
        return urlunparse(
            (
                parsed.scheme.lower(),
                parsed.netloc.lower(),
                parsed.path or "/",
                parsed.params,
                parsed.query,
                "",
            )
        )

    def _discover_website_sitemaps(self, website: Website) -> list[str]:
        candidates: list[str] = []
        if website.sitemap_url:
            candidates.append(website.sitemap_url)
        sources = list(
            self.db.scalars(
                select(WebsiteDiscoverySource.endpoint_url)
                .where(
                    WebsiteDiscoverySource.website_id == website.id,
                    WebsiteDiscoverySource.is_enabled.is_(True),
                    WebsiteDiscoverySource.source_type.in_(("sitemap", "sitemap_index")),
                )
                .order_by(WebsiteDiscoverySource.id.asc())
            )
        )
        candidates.extend(sources)
        if not candidates:
            latest_sitemaps = self.db.scalar(
                select(WebsiteScanLog.discovered_sitemaps_json)
                .where(
                    WebsiteScanLog.website_id == website.id,
                    WebsiteScanLog.discovered_sitemaps_json.is_not(None),
                )
                .order_by(WebsiteScanLog.id.desc())
                .limit(1)
            )
            if isinstance(latest_sitemaps, list):
                candidates.extend(str(item) for item in latest_sitemaps if item)
        unique: list[str] = []
        seen: set[str] = set()
        for raw in candidates:
            normalized = self._normalized_url(str(raw))
            if (
                normalized
                and normalized not in seen
                and self._property_authorizes(website, str(raw).strip())
            ):
                seen.add(normalized)
                unique.append(str(raw).strip())
        logger.info(
            "Discovered %s authorized sitemap(s) for website #%s (from %s candidate(s))",
            len(unique),
            website.id,
            len(candidates),
            extra={
                "structured_extra": {
                    "website_id": website.id,
                    "candidates": len(candidates),
                    "authorized_sitemaps": len(unique),
                }
            },
        )
        return unique

    def queue_published_blog_inspection(self, website_id: int, content_id: int) -> None:
        website = self.db.get(Website, website_id, with_for_update=True)
        content = self.db.get(WebsiteContent, content_id)
        if (
            not self._has_verified_credentials(website) or content is None
            or content.website_id != website_id or content.is_excluded
            or content.google_index_status in {"indexed", "queued", "pending"}
            or not self._property_authorizes(website, content.url)
            or self._active_indexing_job(website_id) is not None
            or self._remaining_daily_inspection_budget() <= 0
        ):
            self.db.rollback()
            return
        job = self._create_indexing_job(
            website_id, [content], job_uuid=f"fullscan-blog-{uuid.uuid4().hex[:16]}",
            mark_queued=False,
        )
        try:
            self._dispatch_job(job.id)
        except OSError:
            job.status = "failed"
            job.error_message = "The indexing inspection worker could not start."
            self.db.commit()
            raise

    def inspect_after_full_scan(
        self,
        website_id: int,
        *,
        scan_id: int | None = None,
        candidate_content_ids: list[int] | None = None,
        execute_inline: bool = False,
    ) -> dict[str, Any]:
        """Queue a Search Console check for extracted pages after a full scan."""
        website = self.db.get(Website, website_id, with_for_update=True)
        if not self._has_verified_credentials(website):
            return {
                "started": False,
                "queued_count": 0,
                "reason": "Google Search Console is not verified for this website.",
            }
        assert website is not None
        if self.recover_stale_jobs(website_id=website_id):
            self.db.get(Website, website_id, with_for_update=True, populate_existing=True)
        if self._active_indexing_job(website_id, manual=True) is not None:
            return {
                "started": False,
                "queued_count": 0,
                "reason": "An indexing check is already active.",
            }
        budget = self._remaining_daily_inspection_budget()
        if budget <= 0:
            return {
                "started": False,
                "queued_count": 0,
                "reason": "Daily Search Console inspection quota limit reached.",
            }

        day_start, _, _ = self._local_day_window_utc()
        rows = list(
            self.db.scalars(
                select(WebsiteContent)
                .where(
                    WebsiteContent.website_id == website_id,
                    WebsiteContent.is_excluded.is_(False),
                    WebsiteContent.extraction_status == "extracted",
                    WebsiteContent.google_index_status.not_in(("queued", "pending")),
                    or_(
                        WebsiteContent.google_index_last_attempt_at.is_(None),
                        WebsiteContent.google_index_last_attempt_at < day_start,
                    ),
                )
                .order_by(
                    WebsiteContent.google_index_last_attempt_at.asc(),
                    WebsiteContent.first_discovered_at.desc(),
                    WebsiteContent.id.asc(),
                )
            )
        )
        priority_ids = set(candidate_content_ids or [])
        if priority_ids:
            rows.sort(key=lambda row: row.id not in priority_ids)

        selected: list[WebsiteContent] = []
        seen_urls: set[str] = set()
        for row in rows:
            normalized = self._normalized_url(row.url)
            if not normalized or normalized in seen_urls:
                continue
            if not self._property_authorizes(website, row.url.strip()):
                continue
            seen_urls.add(normalized)
            selected.append(row)
            if len(selected) >= budget:
                break

        if not selected:
            return {
                "started": False,
                "queued_count": 0,
                "reason": "No extracted URLs are due for Google Search Console inspection today.",
            }

        job_prefix = f"fullscan-{scan_id}-" if scan_id is not None else "fullscan-"
        job = self._create_indexing_job(
            website_id,
            selected,
            job_uuid=f"{job_prefix}{uuid.uuid4().hex[:16]}",
            mark_queued=False,
        )
        if execute_inline:
            done = self.execute_job(job.id, verify_backlinks=False)
            return {
                "started": True,
                "job_id": done.id,
                "queued_count": len(selected),
                "status": done.status,
                "indexed_count": done.indexed_count,
                "ready_count": done.ready_count,
                "reason": None,
            }
        try:
            self._dispatch_job(job.id)
        except OSError as exc:
            job.status = "failed"
            job.error_message = f"Worker launch failed: {exc}"[:500]
            self.db.commit()
            return {
                "started": False,
                "queued_count": 0,
                "reason": f"Could not launch indexing worker: {exc}",
            }

        self.db.add(
            ActivityLog(
                user_id=None,
                actor_type="scheduler",
                category="indexing",
                action="scan.google_index_queued",
                level="info",
                message=(
                    f"Queued Google Index check for {len(selected)} extracted URL(s) "
                    f"from the scan of '{website.name}'."
                ),
                metadata_json={
                    "website_id": website_id,
                    "scan_id": scan_id,
                    "indexing_job_id": job.id,
                    "queued_count": len(selected),
                },
            )
        )
        self.db.commit()
        return {
            "started": True,
            "job_id": job.id,
            "queued_count": len(selected),
            "status": job.status,
            "reason": None,
        }

    def _select_submission_targets(
        self,
        website: Website,
        *,
        day_start: datetime,
        now: datetime,
        daily_limit: int,
    ) -> list[WebsiteContent]:
        submitted_today = (
            self.db.scalar(
                select(func.count())
                .select_from(IndexingHistory)
                .where(
                    IndexingHistory.website_id == website.id,
                    IndexingHistory.outcome == "submitted",
                    IndexingHistory.created_at >= day_start,
                )
            )
            or 0
        )
        remaining = max(0, daily_limit - int(submitted_today))
        if remaining <= 0:
            logger.info(
                "Website #%s reached daily Google submission limit (%s/%s)",
                website.id,
                submitted_today,
                daily_limit,
                extra={
                    "structured_extra": {
                        "website_id": website.id,
                        "submitted_today": int(submitted_today),
                        "daily_limit": daily_limit,
                    }
                },
            )
            return []

        retry_cutoff = now - timedelta(hours=20)
        # The last inspection outcome must still belong to the exact URL being sent.
        latest_inspection_id = (
            select(IndexingHistory.id)
            .where(
                IndexingHistory.website_content_id == WebsiteContent.id,
                IndexingHistory.outcome.not_in(("request_recorded", "submitted", "submit_failed")),
            )
            .order_by(IndexingHistory.id.desc())
            .limit(1)
            .correlate(WebsiteContent)
            .scalar_subquery()
        )
        rows = self.db.scalars(
            select(WebsiteContent)
            .join(IndexingHistory, IndexingHistory.id == latest_inspection_id)
            .where(
                WebsiteContent.website_id == website.id,
                WebsiteContent.is_excluded.is_(False),
                WebsiteContent.extraction_status == "extracted",
                WebsiteContent.google_index_status.in_(("ready_to_request", "not_indexed")),
                IndexingHistory.outcome == "ready",
                cast(IndexingHistory.url, LargeBinary)
                == cast(func.trim(WebsiteContent.url), LargeBinary),
                or_(
                    WebsiteContent.google_index_last_submitted_at.is_(None),
                    and_(
                        WebsiteContent.google_index_last_submitted_at < retry_cutoff,
                        IndexingHistory.created_at > WebsiteContent.google_index_last_submitted_at,
                    ),
                )
            )
            .order_by(
                (WebsiteContent.google_index_status == "ready_to_request").desc(),
                WebsiteContent.google_index_last_submitted_at.is_(None).desc(),
                WebsiteContent.google_index_last_submitted_at.asc(),
                WebsiteContent.first_discovered_at.desc(),
                WebsiteContent.id.asc(),
            )
        )
        selected: list[WebsiteContent] = []
        seen: set[str] = set()
        for row in rows:
            url = row.url.strip()
            normalized = self._normalized_url(url)
            if not normalized or normalized in seen:
                continue
            if not self._property_authorizes(website, url):
                continue
            if row.canonical_url and self._normalized_url(row.canonical_url) != normalized:
                continue
            inspection = row.google_index_inspection_json
            result = inspection.get("inspectionResult") if isinstance(inspection, dict) else None
            index_result = result.get("indexStatusResult") if isinstance(result, dict) else None
            if not isinstance(index_result, dict) or google_index_classification(
                index_result, inspection_url=url,
            ) != "not_indexed":
                continue
            seen.add(normalized)
            selected.append(row)
            if len(selected) >= remaining:
                break
        logger.info(
            "Selected %s URL(s) for Google submission on website #%s "
            "(submitted_today=%s, remaining=%s)",
            len(selected),
            website.id,
            int(submitted_today),
            remaining,
            extra={
                "structured_extra": {
                    "website_id": website.id,
                    "selected_count": len(selected),
                    "submitted_today": int(submitted_today),
                    "remaining_budget": remaining,
                }
            },
        )
        return selected

    def _submit_urls_batch(
        self,
        website: Website,
        selected: list[WebsiteContent],
        *,
        service_account_json: str | None,
        trigger: str,
        now: datetime,
    ) -> dict[str, Any]:
        counts = {"submitted": 0, "failed": 0, "permission_denied": False, "quota_exceeded": False}
        if not selected:
            return counts

        try:
            indexing_token = self._get_access_token(
                service_account_json, scope=self.INDEXING_API_SCOPE
            )
        except (httpx.HTTPError, RuntimeError, TypeError, ValueError) as exc:
            counts["failed"] = len(selected)
            counts["permission_denied"] = "scope" in str(exc).lower() or "403" in str(exc)
            logger.warning(
                "Google Indexing API token error on website #%s (%s): %s",
                website.id,
                type(exc).__name__,
                exc,
                extra={
                    "structured_extra": {
                        "website_id": website.id,
                        "trigger": trigger,
                        "targeted": len(selected),
                        "permission_denied": counts["permission_denied"],
                    }
                },
            )
            first = selected[0]
            self.db.add(
                IndexingHistory(
                    website_id=website.id,
                    website_content_id=first.id,
                    url=first.url.strip(),
                    outcome="submit_failed",
                    inspection_status=(
                        "permission_denied" if counts["permission_denied"] else "submit_error"
                    ),
                    technical_status="not_checked",
                    details_json={"trigger": trigger, "type": "URL_UPDATED"},
                    error_message=str(exc)[:500],
                )
            )
            return counts

        for row in selected:
            url = row.url.strip()
            try:
                resp = self._publish_url_notification(
                    url, service_account_json, access_token=indexing_token
                )
                row.google_index_last_submitted_at = now
                counts["submitted"] += 1
                self.db.add(
                    IndexingHistory(
                        website_id=website.id,
                        website_content_id=row.id,
                        url=url,
                        outcome="submitted",
                        inspection_status="url_notifications_publish",
                        technical_status="not_checked",
                        details_json={"trigger": trigger, "type": "URL_UPDATED", "response": resp},
                    )
                )
            except IndexingQuotaExceeded as exc:
                counts["quota_exceeded"] = True
                logger.warning(
                    "Google Indexing API quota exceeded on website #%s at URL %s",
                    website.id,
                    url,
                    extra={"structured_extra": {"website_id": website.id, "url": url}},
                )
                self.db.add(
                    IndexingHistory(
                        website_id=website.id,
                        website_content_id=row.id,
                        url=url,
                        outcome="submit_failed",
                        inspection_status="quota_exceeded",
                        technical_status="not_checked",
                        details_json={"trigger": trigger, "type": "URL_UPDATED"},
                        error_message=str(exc)[:500],
                    )
                )
                break
            except IndexingPermissionDenied as exc:
                counts["permission_denied"] = True
                counts["failed"] += 1
                logger.warning(
                    "Google Indexing API permission denied on website #%s at URL %s: %s",
                    website.id,
                    url,
                    exc,
                    extra={"structured_extra": {"website_id": website.id, "url": url}},
                )
                self.db.add(
                    IndexingHistory(
                        website_id=website.id,
                        website_content_id=row.id,
                        url=url,
                        outcome="submit_failed",
                        inspection_status="permission_denied",
                        technical_status="not_checked",
                        details_json={"trigger": trigger, "type": "URL_UPDATED"},
                        error_message=str(exc)[:500],
                    )
                )
                break
            except (httpx.HTTPError, RuntimeError, TypeError, ValueError) as exc:
                counts["failed"] += 1
                logger.warning(
                    "Google Indexing API submission error on website #%s at URL %s (%s): %s",
                    website.id,
                    url,
                    type(exc).__name__,
                    exc,
                    extra={"structured_extra": {"website_id": website.id, "url": url}},
                )
                self.db.add(
                    IndexingHistory(
                        website_id=website.id,
                        website_content_id=row.id,
                        url=url,
                        outcome="submit_failed",
                        inspection_status="submit_error",
                        technical_status="not_checked",
                        details_json={"trigger": trigger, "type": "URL_UPDATED"},
                        error_message=str(exc)[:500],
                    )
                )
        logger.info(
            "Google URL submission batch finished for website #%s: "
            "submitted=%s failed=%s quota_exceeded=%s permission_denied=%s",
            website.id,
            counts["submitted"],
            counts["failed"],
            counts["quota_exceeded"],
            counts["permission_denied"],
            extra={
                "structured_extra": {
                    "website_id": website.id,
                    "trigger": trigger,
                    "targeted": len(selected),
                    **counts,
                }
            },
        )
        return counts

    def _submit_sitemaps_batch(
        self,
        website: Website,
        sitemap_urls: list[str],
        *,
        service_account_json: str | None,
    ) -> tuple[int, int, str | None]:
        if not sitemap_urls:
            return 0, 0, None
        try:
            webmasters_token = self._get_access_token(
                service_account_json, scope=self.GSC_WEBMASTERS_SCOPE
            )
        except (httpx.HTTPError, RuntimeError, TypeError, ValueError) as exc:
            return 0, len(sitemap_urls), str(exc)[:300]

        property_url = (website.gsc_property_url or "").strip()
        submitted = 0
        failed = 0
        last_error: str | None = None
        for sm_url in sitemap_urls:
            try:
                self._submit_sitemap(
                    property_url,
                    sm_url,
                    service_account_json,
                    access_token=webmasters_token,
                )
                submitted += 1
            except (IndexingQuotaExceeded, IndexingPermissionDenied, httpx.HTTPError, RuntimeError) as exc:  # noqa: E501
                failed += 1
                last_error = str(exc)[:300]
                logger.warning(
                    "GSC sitemap submission failed for website #%s (%s): %s",
                    website.id,
                    sm_url,
                    last_error,
                    extra={"structured_extra": {"website_id": website.id, "sitemap_url": sm_url}},
                )
        logger.info(
            "GSC sitemap batch finished for website #%s: submitted=%s failed=%s",
            website.id,
            submitted,
            failed,
            extra={
                "structured_extra": {
                    "website_id": website.id,
                    "submitted": submitted,
                    "failed": failed,
                }
            },
        )
        return submitted, failed, last_error

    def submit_website_to_google(
        self,
        website_id: int,
        *,
        trigger: str = "manual",
        limit_override: int | None = None,
        mark_scheduled_run: bool = False,
    ) -> dict[str, Any]:
        """Submit non-indexed URLs (Indexing API) and website sitemaps (GSC API) to Google."""
        website = self._require_verified_website(
            self.db.get(Website, website_id, with_for_update=True),
            website_id,
        )
        guardian = self.health_service.get_system_resources()
        if guardian.guardian_status == "critical":
            logger.warning(
                "Deferred Google submission for website #%s (%s): Resource Guardian critical",
                website.id,
                website.name,
                extra={"structured_extra": {"website_id": website.id, "trigger": trigger}},
            )
            if trigger == "manual":
                raise ConflictError(
                    "Resource Guardian is under critical pressure; retry Google submission shortly."
                )
            self.db.add(
                ActivityLog(
                    user_id=None,
                    actor_type="scheduler",
                    category="indexing",
                    action="indexing.google_submission_deferred",
                    level="warning",
                    message=(
                        f"[{website.name}] Deferred scheduled Google submission due to "
                        "Resource Guardian critical load."
                    ),
                    metadata_json={"website_id": website.id, "trigger": trigger},
                )
            )
            self.db.commit()
            return {
                "website_id": website_id,
                "status": "deferred",
                "urls_targeted": 0,
                "urls_submitted": 0,
                "urls_failed": 0,
                "urls_skipped": 0,
                "sitemaps_submitted": 0,
                "sitemaps_failed": 0,
                "sitemap_urls": [],
                "permission_denied": False,
                "quota_exceeded": False,
                "message": "Skipped due to Resource Guardian critical load.",
                "ran_at": datetime.now(UTC),
            }

        day_start, now_naive, _ = self._local_day_window_utc()
        site_limit = max(
            1,
            min(2000, int(limit_override or getattr(website, "google_index_daily_limit", 200) or 200)),  # noqa: E501
        )
        selected = self._select_submission_targets(
            website, day_start=day_start, now=now_naive, daily_limit=site_limit
        )
        service_account_json = self._website_service_account_json(website)
        url_counts = self._submit_urls_batch(
            website,
            selected,
            service_account_json=service_account_json,
            trigger=trigger,
            now=now_naive,
        )

        sitemaps_submitted = 0
        sitemaps_failed = 0
        sitemap_error: str | None = None
        sitemap_urls: list[str] = []
        if bool(getattr(website, "google_index_submit_sitemap", True)):
            sitemap_urls = self._discover_website_sitemaps(website)
            sitemaps_submitted, sitemaps_failed, sitemap_error = self._submit_sitemaps_batch(
                website, sitemap_urls, service_account_json=service_account_json
            )

        urls_targeted = len(selected)
        urls_submitted = url_counts["submitted"]
        urls_failed = url_counts["failed"]
        urls_skipped = max(0, urls_targeted - urls_submitted - urls_failed)
        permission_denied = bool(url_counts["permission_denied"])
        quota_exceeded = bool(url_counts["quota_exceeded"])

        if quota_exceeded and urls_submitted == 0 and sitemaps_submitted == 0:
            status = "quota_exceeded"
        elif (urls_submitted > 0 or sitemaps_submitted > 0) and (
            urls_failed > 0 or sitemaps_failed > 0 or permission_denied or quota_exceeded
        ):
            status = "partial"
        elif urls_failed > 0 or sitemaps_failed > 0 or permission_denied:
            status = "failed"
        elif urls_targeted == 0 and not sitemap_urls:
            status = "idle"
        else:
            status = "completed"

        parts = [f"Submitted {urls_submitted}/{urls_targeted} URL(s) via Google Indexing API"]
        if sitemap_urls:
            parts.append(f"submitted {sitemaps_submitted}/{len(sitemap_urls)} sitemap(s) to GSC")
        if permission_denied:
            parts.append("Indexing API returned permission denied (check API access/ownership)")
        if quota_exceeded:
            parts.append("daily quota limit reached")
        if sitemap_error:
            parts.append(f"sitemap error: {sitemap_error}")
        message = "; ".join(parts) + "."

        ran_at = datetime.now(UTC)
        summary_data = {
            "status": status,
            "trigger": trigger,
            "urls_targeted": urls_targeted,
            "urls_submitted": urls_submitted,
            "urls_failed": urls_failed,
            "urls_skipped": urls_skipped,
            "sitemaps_submitted": sitemaps_submitted,
            "sitemaps_failed": sitemaps_failed,
            "sitemap_urls": sitemap_urls,
            "permission_denied": permission_denied,
            "quota_exceeded": quota_exceeded,
            "message": message,
            "ran_at": ran_at.isoformat(),
        }
        if mark_scheduled_run or urls_submitted > 0 or sitemaps_submitted > 0 or urls_targeted > 0:
            website.google_index_last_submitted_at = now_naive
            website.google_index_last_submit_summary_json = summary_data
        self.db.add(
            ActivityLog(
                user_id=None,
                actor_type="admin" if trigger == "manual" else "scheduler",
                category="indexing",
                action="indexing.google_submitted",
                level="warning" if status in {"failed", "partial", "quota_exceeded"} else "info",
                message=f"[{website.name}] {message}",
                metadata_json={"website_id": website.id, **summary_data},
            )
        )
        self.db.commit()
        logger.info(
            "Google submission finished for website #%s (%s): status=%s urls=%s/%s sitemaps=%s/%s",
            website.id,
            website.name,
            status,
            urls_submitted,
            urls_targeted,
            sitemaps_submitted,
            len(sitemap_urls),
            extra={"structured_extra": {"website_id": website.id, **summary_data}},
        )
        return {"website_id": website_id, **summary_data, "ran_at": ran_at}

    def run_scheduled_google_submissions(
        self,
        *,
        now_utc: datetime | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """Run per-website daily Google URL + sitemap submission schedules."""
        tz = ZoneInfo(self.settings.app_timezone)
        current_utc = now_utc or datetime.now(UTC)
        now_local = current_utc.astimezone(tz)
        today_local = now_local.date()

        websites = list(
            self.db.scalars(
                select(Website)
                .where(
                    Website.status == "active",
                    Website.google_index_auto_submit.is_(True),
                )
                .order_by(Website.id.asc())
            )
        )
        logger.debug(
            "Evaluating website Google submission schedules "
            "(local_time=%s, enabled_sites=%s, force=%s)",
            now_local.strftime("%Y-%m-%d %H:%M"),
            len(websites),
            force,
            extra={
                "structured_extra": {
                    "local_time": now_local.isoformat(),
                    "enabled_sites": len(websites),
                    "force": force,
                }
            },
        )
        results: list[dict[str, Any]] = []
        ran = 0
        skipped = 0
        failed = 0
        total_urls_submitted = 0
        total_sitemaps_submitted = 0

        for site in websites:
            sched_hour = (
                11
                if getattr(site, "google_index_submit_hour", None) is None
                else int(site.google_index_submit_hour)
            )
            sched_min = (
                0
                if getattr(site, "google_index_submit_minute", None) is None
                else int(site.google_index_submit_minute)
            )
            due_now = force or (now_local.hour, now_local.minute) >= (sched_hour, sched_min)
            last_sub = getattr(site, "google_index_last_submitted_at", None)
            ran_today = bool(
                last_sub is not None
                and last_sub.replace(tzinfo=UTC).astimezone(tz).date() == today_local
            )
            if not due_now or (ran_today and not force):
                skip_reason = "already_ran_today" if ran_today else "not_due_yet"
                logger.debug(
                    "Skipping scheduled Google submission for website #%s (%s): "
                    "%s (scheduled=%02d:%02d, now=%02d:%02d)",
                    site.id,
                    site.name,
                    skip_reason,
                    sched_hour,
                    sched_min,
                    now_local.hour,
                    now_local.minute,
                )
                skipped += 1
                continue
            if not self._has_verified_credentials(site):
                logger.warning(
                    "Skipping scheduled Google submission for website #%s (%s): "
                    "GSC credentials not verified",
                    site.id,
                    site.name,
                    extra={"structured_extra": {"website_id": site.id, "reason": "unverified"}},
                )
                skipped += 1
                results.append(
                    {
                        "website_id": site.id,
                        "status": "skipped",
                        "reason": "Google Search Console credentials are not verified.",
                    }
                )
                continue

            outcome = self.submit_website_to_google(
                site.id,
                trigger="scheduled",
                mark_scheduled_run=True,
            )
            results.append(outcome)
            if outcome["status"] == "deferred":
                skipped += 1
                continue
            ran += 1
            total_urls_submitted += int(outcome.get("urls_submitted") or 0)
            total_sitemaps_submitted += int(outcome.get("sitemaps_submitted") or 0)
            if outcome["status"] in {"failed", "quota_exceeded"}:
                failed += 1

        if ran > 0 or failed > 0 or force:
            logger.info(
                "Scheduled Google submission pass complete: "
                "evaluated=%s ran=%s skipped=%s failed=%s urls=%s sitemaps=%s",
                len(websites),
                ran,
                skipped,
                failed,
                total_urls_submitted,
                total_sitemaps_submitted,
                extra={
                    "structured_extra": {
                        "evaluated": len(websites),
                        "ran": ran,
                        "skipped": skipped,
                        "failed": failed,
                        "total_urls_submitted": total_urls_submitted,
                        "total_sitemaps_submitted": total_sitemaps_submitted,
                    }
                },
            )
        return {
            "evaluated": len(websites),
            "ran": ran,
            "skipped": skipped,
            "failed": failed,
            "total_urls_submitted": total_urls_submitted,
            "total_sitemaps_submitted": total_sitemaps_submitted,
            "websites": results,
        }
