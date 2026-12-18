from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError, ValidationAppError
from app.core.logging import redact_text
from app.models.admin_task import (
    ADMIN_TASK_CATEGORIES,
    ADMIN_TASK_PRIORITIES,
    ADMIN_TASK_SOURCES,
    ADMIN_TASK_STATUSES,
    AdminTask,
)
from app.models.automation import AutomationJob, AutomationRule
from app.models.backlink_indexing import BacklinkRecord
from app.models.base import ensure_utc, utc_now, utc_now_naive
from app.models.blog_generation import WebsiteBlogGenerationSettings, WebsiteBlogWeek
from app.models.editorial import (
    ArticlePublicationRecord,
    ArticlePublishingProfile,
    EditorialArticle,
    EditorialTopic,
)
from app.models.medium import MediumReservation
from app.models.platform import Platform
from app.models.publishing import PublishingJob, SocialProfileConnection
from app.models.social_post import SocialPost
from app.models.social_profile import SocialProfile
from app.models.website import Website
from app.models.website_scan_log import WebsiteScanLog
from app.repositories.admin_task_repo import (
    AdminTaskRepositoryProtocol,
    SQLAlchemyAdminTaskRepository,
)
from app.schemas.admin_task import (
    AdminTaskCountsResponse,
    AdminTaskCreateRequest,
    AdminTaskListResponse,
    AdminTaskResponse,
    AdminTaskStatsResponse,
    AdminTaskSyncResponse,
    AdminTaskUpdateRequest,
)

PRIORITY_ORDER: dict[str, int] = {"high": 0, "normal": 1, "low": 2}


@dataclass(frozen=True)
class SystemTaskSignal:
    dedupe_key: str
    title: str
    description: str
    priority: str
    category: str
    website_id: int | None = None
    action_url: str | None = None
    due_at: datetime | None = None
    metadata_json: dict[str, Any] | None = None


def _current_week_window(timezone_name: str) -> tuple[datetime, datetime, datetime, datetime]:
    """Return (week_start_local, week_end_local, week_start_utc_naive, week_end_utc_naive)."""
    try:
        tz = ZoneInfo(timezone_name)
    except Exception:
        tz = ZoneInfo("Asia/Manila")
    now_local = datetime.now(tz)
    monday_date = now_local.date() - timedelta(days=now_local.weekday())
    week_start_local = datetime.combine(monday_date, time.min, tzinfo=tz)
    week_end_local = week_start_local + timedelta(days=7)
    week_start_utc = week_start_local.astimezone(UTC).replace(tzinfo=None)
    week_end_utc = week_end_local.astimezone(UTC).replace(tzinfo=None)
    return week_start_local, week_end_local, week_start_utc, week_end_utc


def collect_database_system_signals(
    db: Session,
    *,
    timezone_name: str = "Asia/Manila",
) -> list[SystemTaskSignal]:
    """Inspect live ContentHub AI tables and return actionable pending system task signals."""
    signals: list[SystemTaskSignal] = []
    week_start_local, week_end_local, week_start_utc, week_end_utc = _current_week_window(
        timezone_name
    )
    week_start_date = week_start_local.date()
    week_end_display = (week_end_local - timedelta(days=1)).date()
    monday_evening_utc = (
        week_start_local.replace(hour=18, minute=0, second=0, microsecond=0)
        .astimezone(UTC)
        .replace(tzinfo=None)
    )

    active_websites = list(
        db.scalars(
            select(Website).where(Website.status == "active").order_by(Website.id.asc())
        ).all()
    )
    websites_by_id = {w.id: w for w in active_websites}

    # 1. Weekly Editorial Planner check per active website (Monday-Sunday Asia/Manila)
    for site in active_websites:
        has_medium_topic = (
            db.scalar(
                select(EditorialTopic.id)
                .where(
                    EditorialTopic.website_id == site.id,
                    EditorialTopic.medium_id.is_not(None),
                    EditorialTopic.status.not_in(("archived", "cancelled", "rejected")),
                    EditorialTopic.target_publish_at >= week_start_utc,
                    EditorialTopic.target_publish_at < week_end_utc,
                )
                .limit(1)
            )
            is not None
        )
        has_reservation = (
            db.scalar(
                select(MediumReservation.id)
                .where(
                    MediumReservation.website_id == site.id,
                    MediumReservation.status != "cancelled",
                    MediumReservation.scheduled_at >= week_start_utc,
                    MediumReservation.scheduled_at < week_end_utc,
                )
                .limit(1)
            )
            is not None
        )
        has_social = (
            db.scalar(
                select(SocialPost.id)
                .where(
                    SocialPost.website_id == site.id,
                    SocialPost.status.not_in(("rejected", "archived", "cancelled")),
                    SocialPost.scheduled_for >= week_start_utc,
                    SocialPost.scheduled_for < week_end_utc,
                )
                .limit(1)
            )
            is not None
        )

        if not (has_medium_topic or has_reservation or has_social):
            signals.append(
                SystemTaskSignal(
                    dedupe_key=f"editorial_planner_week:{site.id}:{week_start_date.isoformat()}",
                    title=(
                        f"Generate Editorial Planner for {site.name} "
                        f"(Week of {week_start_date.strftime('%b %d')})"
                    ),
                    description=(
                        f"No weekly editorial planner schedule exists yet for {site.name} "
                        f"covering {week_start_date.isoformat()} to {week_end_display.isoformat()} "
                        f"({timezone_name})."
                    ),
                    priority="high",
                    category="editorial",
                    website_id=site.id,
                    action_url="/editorial-planner",
                    due_at=monday_evening_utc,
                    metadata_json={
                        "check": "editorial_planner_week",
                        "week_start": week_start_date.isoformat(),
                    },
                )
            )

    # 2. Weekly Website Blog Generation check for configured active websites
    configured_blog_sites = set(
        db.scalars(select(WebsiteBlogGenerationSettings.website_id)).all()
    )
    for site_id in sorted(configured_blog_sites):
        site = websites_by_id.get(site_id)
        if site is None:
            continue
        has_blog_week = (
            db.scalar(
                select(WebsiteBlogWeek.id)
                .where(
                    WebsiteBlogWeek.website_id == site.id,
                    WebsiteBlogWeek.week_start == week_start_date,
                )
                .limit(1)
            )
            is not None
        )
        if not has_blog_week:
            signals.append(
                SystemTaskSignal(
                    dedupe_key=f"blog_generation_week:{site.id}:{week_start_date.isoformat()}",
                    title=(
                        f"Generate Website Blog slots for {site.name} "
                        f"(Week of {week_start_date.strftime('%b %d')})"
                    ),
                    description=(
                        f"Blog generation is configured for {site.name}, but no weekly blog "
                        f"slots have been created yet for week starting "
                        f"{week_start_date.isoformat()}."
                    ),
                    priority="normal",
                    category="editorial",
                    website_id=site.id,
                    action_url="/blog-generation",
                    due_at=monday_evening_utc,
                    metadata_json={
                        "check": "blog_generation_week",
                        "week_start": week_start_date.isoformat(),
                    },
                )
            )

    # 3. Latest Website Scan failure / partial extraction error per active website
    for site in active_websites:
        latest_scan = db.scalar(
            select(WebsiteScanLog)
            .where(WebsiteScanLog.website_id == site.id)
            .order_by(WebsiteScanLog.id.desc())
            .limit(1)
        )
        if latest_scan is None:
            continue
        if latest_scan.status == "failed" or (
            latest_scan.status == "partially_completed"
            and (latest_scan.failed_articles > 0 or bool(latest_scan.error_message))
        ):
            raw_err = latest_scan.error_message or (
                f"{latest_scan.failed_articles} URL(s) failed during the latest scan."
            )
            safe_err = redact_text(raw_err)[:400]
            is_failed = latest_scan.status == "failed"
            signals.append(
                SystemTaskSignal(
                    dedupe_key=f"scan_error:{site.id}:{latest_scan.id}",
                    title=(
                        f"Check failed website scan for {site.name}"
                        if is_failed
                        else f"Check partial scan errors for {site.name}"
                    ),
                    description=safe_err,
                    priority="high" if is_failed else "normal",
                    category="error",
                    website_id=site.id,
                    action_url=f"/websites/{site.id}",
                    metadata_json={
                        "check": "website_scan_error",
                        "scan_log_id": latest_scan.id,
                        "scan_status": latest_scan.status,
                    },
                )
            )

    # 4. Editorial / WordPress.com publishing profile connection errors
    broken_profiles = list(
        db.scalars(
            select(ArticlePublishingProfile)
            .where(ArticlePublishingProfile.connection_status == "error")
            .order_by(ArticlePublishingProfile.id.asc())
        ).all()
    )
    for profile in broken_profiles:
        is_medium_profile = profile.medium_id is not None
        signals.append(
            SystemTaskSignal(
                dedupe_key=f"editorial_profile_error:{profile.id}",
                title=f"Check publishing connection error: {profile.name}",
                description=(
                    f"Publishing profile '{profile.name}' ({profile.platform}) is in error state. "
                    + (
                        "Test or reconnect the credentials in Mediums."
                        if is_medium_profile
                        else "Test or update the CMS connection in Website Blogs."
                    )
                ),
                priority="high",
                category="error",
                website_id=profile.website_id,
                action_url="/mediums" if is_medium_profile else "/website-blogs",
                metadata_json={
                    "check": "editorial_profile_error",
                    "profile_id": profile.id,
                    "platform": profile.platform,
                    "scope": "medium" if is_medium_profile else "website",
                },
            )
        )

    # 5. Social profile connection errors
    broken_social_conns = db.execute(
        select(
            SocialProfileConnection.id,
            SocialProfileConnection.website_id,
            SocialProfileConnection.last_error_message,
            SocialProfile.profile_name,
            Platform.display_name,
        )
        .join(SocialProfile, SocialProfile.id == SocialProfileConnection.social_profile_id)
        .join(Platform, Platform.id == SocialProfileConnection.platform_id)
        .where(SocialProfileConnection.connection_status == "error")
        .order_by(SocialProfileConnection.id.asc())
    ).all()
    for conn_id, site_id, last_err, profile_name, platform_name in broken_social_conns:
        safe_err = redact_text(
            last_err or f"{platform_name} connection '{profile_name}' requires reconnection."
        )[:400]
        signals.append(
            SystemTaskSignal(
                dedupe_key=f"social_connection_error:{conn_id}",
                title=f"Check social connection error: {profile_name} ({platform_name})",
                description=safe_err,
                priority="high",
                category="error",
                website_id=site_id,
                action_url="/connected-accounts",
                metadata_json={
                    "check": "social_connection_error",
                    "connection_id": conn_id,
                },
            )
        )

    # 6. Failed or reconciliation-required article publications
    failed_article_pubs = db.execute(
        select(
            ArticlePublicationRecord.id,
            ArticlePublicationRecord.status,
            ArticlePublicationRecord.platform,
            ArticlePublicationRecord.error_message,
            ArticlePublicationRecord.medium_id,
            EditorialArticle.website_id,
            EditorialArticle.title,
            EditorialTopic.medium_id,
        )
        .join(EditorialArticle, EditorialArticle.id == ArticlePublicationRecord.article_id)
        .outerjoin(EditorialTopic, EditorialTopic.id == EditorialArticle.topic_id)
        .where(ArticlePublicationRecord.status.in_(("failed", "reconciliation_required")))
        .order_by(ArticlePublicationRecord.id.desc())
        .limit(20)
    ).all()
    for (
        rec_id,
        rec_status,
        platform,
        err_msg,
        record_medium_id,
        site_id,
        article_title,
        topic_medium_id,
    ) in failed_article_pubs:
        label = "reconciliation" if rec_status == "reconciliation_required" else "error"
        is_medium_article = record_medium_id is not None or topic_medium_id is not None
        safe_err = redact_text(
            err_msg or f"Article publication #{rec_id} on {platform} needs review ({rec_status})."
        )[:400]
        signals.append(
            SystemTaskSignal(
                dedupe_key=f"article_pub_error:{rec_id}",
                title=(
                    f"Check {'medium blog' if is_medium_article else 'website blog'} "
                    f"publication {label}: {article_title[:140]}"
                ),
                description=safe_err,
                priority="high",
                category="publishing",
                website_id=site_id,
                action_url="/medium-blogs" if is_medium_article else "/website-blogs",
                metadata_json={
                    "check": "article_publication_error",
                    "record_id": rec_id,
                    "status": rec_status,
                    "scope": "medium" if is_medium_article else "website",
                },
            )
        )

    # 7. Failed or verification-required social publishing jobs
    failed_social_jobs = list(
        db.scalars(
            select(PublishingJob)
            .where(PublishingJob.status.in_(("failed", "verification_required")))
            .order_by(PublishingJob.id.desc())
            .limit(20)
        ).all()
    )
    for job in failed_social_jobs:
        safe_err = redact_text(
            job.error_message
            or f"Social publishing job #{job.id} ({job.platform_key}) is {job.status}."
        )[:400]
        signals.append(
            SystemTaskSignal(
                dedupe_key=f"social_pub_job_error:{job.id}",
                title=f"Check social publishing error ({job.platform_key} job #{job.id})",
                description=safe_err,
                priority="high",
                category="publishing",
                website_id=job.website_id,
                action_url="/social-media",
                metadata_json={
                    "check": "social_publishing_error",
                    "job_id": job.id,
                    "status": job.status,
                },
            )
        )

    # 8. Enabled automation rules whose most recent job failed
    enabled_rules = list(
        db.scalars(
            select(AutomationRule)
            .where(AutomationRule.enabled.is_(True), AutomationRule.website_id.is_(None))
            .order_by(AutomationRule.id.asc())
        ).all()
    )
    for rule in enabled_rules:
        latest_job = db.scalar(
            select(AutomationJob)
            .where(AutomationJob.rule_id == rule.id)
            .order_by(AutomationJob.id.desc())
            .limit(1)
        )
        if latest_job is not None and latest_job.status == "failed":
            site_name = websites_by_id.get(latest_job.website_id)
            site_suffix = f" ({site_name.name})" if site_name else ""
            safe_err = redact_text(
                latest_job.error
                or f"Latest automation job #{latest_job.id} for {rule.kind} failed."
            )[:400]
            signals.append(
                SystemTaskSignal(
                    dedupe_key=f"automation_job_error:{rule.id}:{latest_job.id}",
                    title=f"Check failed automation: {rule.kind}{site_suffix}",
                    description=safe_err,
                    priority="high",
                    category="error",
                    website_id=latest_job.website_id,
                    action_url="/automation",
                    metadata_json={
                        "check": "automation_job_error",
                        "rule_id": rule.id,
                        "job_id": latest_job.id,
                    },
                )
            )

    # 9. Historical duplicate manual backlinks flagged for review
    dup_rows = db.execute(
        select(BacklinkRecord.root_website_id, func.count(BacklinkRecord.id))
        .where(BacklinkRecord.duplicate_review_required.is_(True))
        .group_by(BacklinkRecord.root_website_id)
    ).all()
    for site_id, dup_count in dup_rows:
        site = websites_by_id.get(int(site_id))
        site_label = site.name if site else f"Website #{site_id}"
        signals.append(
            SystemTaskSignal(
                dedupe_key=f"backlink_duplicate_review:{site_id}",
                title=f"Review {dup_count} duplicate manual backlink(s) on {site_label}",
                description=(
                    f"{dup_count} historical duplicate manual backlink record(s) are flagged "
                    f"for review in {site_label}'s Backlink Bank."
                ),
                priority="normal",
                category="backlinks",
                website_id=int(site_id),
                action_url=f"/websites/{site_id}",
                metadata_json={
                    "check": "backlink_duplicate_review",
                    "duplicate_count": int(dup_count),
                },
            )
        )

    return signals


def _normalize_action_url(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if not cleaned.startswith("/") or cleaned.startswith("//"):
        raise ValidationAppError(
            "Task link must be an internal application path starting with '/'."
        )
    if any(ch in cleaned for ch in ("\r", "\n", "\x00")):
        raise ValidationAppError("Task link contains invalid characters.")
    if len(cleaned) > 500:
        raise ValidationAppError("Task link must be at most 500 characters.")
    return cleaned


def _normalize_due_at(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(UTC).replace(tzinfo=None)
    return value


class AdminTaskService:
    def __init__(
        self,
        *,
        repo: AdminTaskRepositoryProtocol | None = None,
        db: Session | None = None,
        timezone_name: str = "Asia/Manila",
        signal_collector: Callable[[], list[SystemTaskSignal]] | None = None,
    ) -> None:
        if repo is None:
            if db is None:
                raise ValueError("Provide either repo or db to AdminTaskService.")
            repo = SQLAlchemyAdminTaskRepository(db)
        self.repo = repo
        self.db = db
        self.timezone_name = timezone_name
        self._signal_collector = signal_collector

    def _collect_signals(self) -> list[SystemTaskSignal]:
        if self._signal_collector is not None:
            return self._signal_collector()
        if self.db is None:
            return []
        return collect_database_system_signals(self.db, timezone_name=self.timezone_name)

    def _serialize(
        self, task: AdminTask, website_names: dict[int, str]
    ) -> AdminTaskResponse:
        return AdminTaskResponse(
            id=task.id,
            title=task.title,
            description=task.description,
            notes=task.notes,
            status=task.status,  # type: ignore[arg-type]
            priority=task.priority,  # type: ignore[arg-type]
            category=task.category,  # type: ignore[arg-type]
            source=task.source,  # type: ignore[arg-type]
            created_by_label=task.created_by_label,
            updated_by_label=task.updated_by_label,
            website_id=task.website_id,
            website_name=(
                website_names.get(task.website_id) if task.website_id is not None else None
            ),
            action_url=task.action_url,
            dedupe_key=task.dedupe_key,
            user_modified=bool(task.user_modified),
            due_at=ensure_utc(task.due_at),
            completed_at=ensure_utc(task.completed_at),
            metadata_json=task.metadata_json,
            created_at=ensure_utc(task.created_at) or utc_now(),
            updated_at=ensure_utc(task.updated_at) or utc_now(),
        )

    def sync_system_tasks(self) -> AdminTaskSyncResponse:
        signals = self._collect_signals()
        active_by_key = {signal.dedupe_key: signal for signal in signals}
        existing_system = self.repo.list_system_tasks()
        existing_by_key = {
            task.dedupe_key: task for task in existing_system if task.dedupe_key
        }

        created = 0
        updated = 0
        resolved = 0

        for key, signal in active_by_key.items():
            existing = existing_by_key.get(key)
            if existing is None:
                try:
                    self.repo.create(
                        {
                            "title": signal.title[:255],
                            "description": signal.description,
                            "notes": None,
                            "status": "pending",
                            "priority": signal.priority,
                            "category": signal.category,
                            "source": "system",
                            "created_by_label": "system",
                            "updated_by_label": "system",
                            "website_id": signal.website_id,
                            "action_url": signal.action_url,
                            "dedupe_key": key,
                            "user_modified": False,
                            "due_at": signal.due_at,
                            "completed_at": None,
                            "metadata_json": signal.metadata_json,
                        },
                        commit=False,
                    )
                    created += 1
                except IntegrityError:
                    self.repo.rollback()
                    continue
            elif existing.status == "done":
                # Respect manual completion — never re-open a task the admin marked done.
                continue
            elif not existing.user_modified:
                changed = (
                    existing.title != signal.title[:255]
                    or existing.description != signal.description
                    or existing.priority != signal.priority
                    or existing.category != signal.category
                    or existing.action_url != signal.action_url
                    or existing.website_id != signal.website_id
                    or existing.metadata_json != signal.metadata_json
                )
                if changed:
                    self.repo.update(
                        existing,
                        {
                            "title": signal.title[:255],
                            "description": signal.description,
                            "priority": signal.priority,
                            "category": signal.category,
                            "action_url": signal.action_url,
                            "website_id": signal.website_id,
                            "metadata_json": signal.metadata_json,
                            "updated_by_label": "system",
                        },
                        commit=False,
                    )
                    updated += 1

        now_naive = utc_now_naive()
        for existing in existing_system:
            if (
                existing.status == "pending"
                and existing.dedupe_key
                and existing.dedupe_key not in active_by_key
            ):
                self.repo.update(
                    existing,
                    {
                        "status": "done",
                        "completed_at": now_naive,
                        "updated_by_label": "system",
                    },
                    commit=False,
                )
                resolved += 1

        self.repo.commit()
        pending_count = sum(1 for row in self.repo.list_all() if row.status == "pending")
        return AdminTaskSyncResponse(
            created=created,
            updated=updated,
            resolved=resolved,
            pending_count=pending_count,
        )

    def list_tasks(
        self,
        *,
        sync: bool = True,
        website_id: int | None = None,
        source: str | None = None,
        category: str | None = None,
        priority: str | None = None,
        search: str | None = None,
    ) -> AdminTaskListResponse:
        synced_at: datetime | None = None
        if sync:
            self.sync_system_tasks()
            synced_at = utc_now()

        all_rows = self.repo.list_all()
        website_names = self.repo.website_names()

        counts = AdminTaskCountsResponse(
            pending=sum(1 for row in all_rows if row.status == "pending"),
            done=sum(1 for row in all_rows if row.status == "done"),
            high_priority=sum(
                1 for row in all_rows if row.status == "pending" and row.priority == "high"
            ),
            manual=sum(1 for row in all_rows if row.source == "manual"),
            system=sum(1 for row in all_rows if row.source == "system"),
            assistant=sum(1 for row in all_rows if row.source == "assistant"),
        )

        normalized_search = (search or "").strip().lower()
        filtered: list[AdminTask] = []
        for row in all_rows:
            if website_id is not None and row.website_id != website_id:
                continue
            if source and row.source != source:
                continue
            if category and row.category != category:
                continue
            if priority and row.priority != priority:
                continue
            if normalized_search:
                haystack = " ".join(
                    filter(
                        None,
                        [
                            row.title,
                            row.description,
                            row.notes,
                            row.category,
                            row.source,
                            row.created_by_label,
                            website_names.get(row.website_id or -1, ""),
                        ],
                    )
                ).lower()
                if normalized_search not in haystack:
                    continue
            filtered.append(row)

        def pending_sort_key(row: AdminTask) -> tuple[int, int, float, float, int]:
            prio = PRIORITY_ORDER.get(row.priority, 1)
            has_due = 0 if row.due_at is not None else 1
            due_ts = (
                ensure_utc(row.due_at).timestamp() if row.due_at is not None else float("inf")
            )
            updated_ts = (
                ensure_utc(row.updated_at).timestamp() if row.updated_at is not None else 0.0
            )
            return (prio, has_due, due_ts, -updated_ts, -row.id)

        def done_sort_key(row: AdminTask) -> tuple[float, float, int]:
            completed_ts = (
                ensure_utc(row.completed_at).timestamp()
                if row.completed_at is not None
                else 0.0
            )
            updated_ts = (
                ensure_utc(row.updated_at).timestamp() if row.updated_at is not None else 0.0
            )
            return (-completed_ts, -updated_ts, -row.id)

        pending_rows = sorted(
            (row for row in filtered if row.status == "pending"), key=pending_sort_key
        )
        done_rows = sorted(
            (row for row in filtered if row.status == "done"), key=done_sort_key
        )

        return AdminTaskListResponse(
            pending=[self._serialize(row, website_names) for row in pending_rows],
            done=[self._serialize(row, website_names) for row in done_rows],
            counts=counts,
            synced_at=synced_at,
        )

    def stats(self, *, sync: bool = False) -> AdminTaskStatsResponse:
        if sync:
            self.sync_system_tasks()
        rows = self.repo.list_all()
        return AdminTaskStatsResponse(
            pending_count=sum(1 for row in rows if row.status == "pending"),
            high_priority_count=sum(
                1 for row in rows if row.status == "pending" and row.priority == "high"
            ),
            done_count=sum(1 for row in rows if row.status == "done"),
        )

    def create_task(
        self,
        payload: AdminTaskCreateRequest,
        *,
        actor_label: str = "admin",
        dedupe_key: str | None = None,
    ) -> AdminTaskResponse:
        title = payload.title.strip()
        if not title:
            raise ValidationAppError("Task title is required.")
        if payload.priority not in ADMIN_TASK_PRIORITIES:
            raise ValidationAppError("Invalid task priority.")
        if payload.category not in ADMIN_TASK_CATEGORIES:
            raise ValidationAppError("Invalid task category.")
        if payload.source not in ADMIN_TASK_SOURCES:
            raise ValidationAppError("Invalid task source.")
        if payload.website_id is not None and not self.repo.website_exists(payload.website_id):
            raise NotFoundError(f"Website #{payload.website_id} not found.")

        action_url = _normalize_action_url(payload.action_url)
        created_by = (payload.created_by_label or actor_label or "admin").strip()[:64] or "admin"
        row = self.repo.create(
            {
                "title": title,
                "description": (payload.description or "").strip() or None,
                "notes": (payload.notes or "").strip() or None,
                "status": "pending",
                "priority": payload.priority,
                "category": payload.category,
                "source": payload.source,
                "created_by_label": created_by,
                "updated_by_label": created_by,
                "website_id": payload.website_id,
                "action_url": action_url,
                "dedupe_key": dedupe_key,
                "user_modified": False,
                "due_at": _normalize_due_at(payload.due_at),
                "completed_at": None,
                "metadata_json": None,
            }
        )
        return self._serialize(row, self.repo.website_names())

    def update_task(
        self,
        task_id: int,
        payload: AdminTaskUpdateRequest,
        *,
        actor_label: str = "admin",
    ) -> AdminTaskResponse:
        task = self.repo.get_by_id(task_id)
        if task is None:
            raise NotFoundError(f"Task #{task_id} not found.")

        fields = payload.model_fields_set
        updates: dict[str, Any] = {}
        content_edited = False

        if "title" in fields:
            cleaned_title = (payload.title or "").strip()
            if not cleaned_title:
                raise ValidationAppError("Task title cannot be empty.")
            updates["title"] = cleaned_title
            content_edited = True

        if "description" in fields:
            updates["description"] = (payload.description or "").strip() or None
            content_edited = True

        if "notes" in fields:
            updates["notes"] = (payload.notes or "").strip() or None
            content_edited = True

        if "priority" in fields and payload.priority is not None:
            if payload.priority not in ADMIN_TASK_PRIORITIES:
                raise ValidationAppError("Invalid task priority.")
            updates["priority"] = payload.priority
            content_edited = True

        if "category" in fields and payload.category is not None:
            if payload.category not in ADMIN_TASK_CATEGORIES:
                raise ValidationAppError("Invalid task category.")
            updates["category"] = payload.category
            content_edited = True

        if "website_id" in fields:
            if payload.website_id is not None and not self.repo.website_exists(
                payload.website_id
            ):
                raise NotFoundError(f"Website #{payload.website_id} not found.")
            updates["website_id"] = payload.website_id
            content_edited = True

        if "action_url" in fields:
            updates["action_url"] = _normalize_action_url(payload.action_url)
            content_edited = True

        if "due_at" in fields:
            updates["due_at"] = _normalize_due_at(payload.due_at)
            content_edited = True

        if "status" in fields and payload.status is not None:
            if payload.status not in ADMIN_TASK_STATUSES:
                raise ValidationAppError("Invalid task status.")
            updates["status"] = payload.status
            if payload.status == "done":
                updates["completed_at"] = task.completed_at or utc_now_naive()
            else:
                updates["completed_at"] = None

        if content_edited:
            updates["user_modified"] = True

        updated_by = (payload.updated_by_label or actor_label or "admin").strip()[:64] or "admin"
        updates["updated_by_label"] = updated_by
        updates["updated_at"] = utc_now_naive()

        saved = self.repo.update(task, updates)
        return self._serialize(saved, self.repo.website_names())

    def delete_task(self, task_id: int) -> None:
        task = self.repo.get_by_id(task_id)
        if task is None:
            raise NotFoundError(f"Task #{task_id} not found.")
        self.repo.delete(task)
