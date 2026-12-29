from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import case, delete, exists, func, literal, or_, select, text, union_all, update
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.models.ai_generation_job import AiGenerationJob
from app.models.automation import AutomationControl, AutomationEvent, AutomationJob, AutomationRule
from app.models.editorial import (
    ArticlePublicationJob,
    ArticlePublishingProfile,
    EditorialArticle,
    EditorialPlan,
)
from app.models.medium import Medium, MediumPlatform, WebsiteMediumAssignment
from app.models.publishing import PublishingJob
from app.models.website import Website
from app.repositories.editorial_repo import website_publication_filter

CLAIMABLE = ("queued", "scheduled", "deferred")
RESOLVED = ("completed", "cancelled", "skipped")
OPEN = (*CLAIMABLE, "pending", "running")


class AutomationRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def control(self, *, lock: bool = False) -> AutomationControl:
        # The migration creates this row once. All queue state changes take this lock
        # before locking a job, so claims/events/pause share one transaction ordering.
        stmt = select(AutomationControl).where(AutomationControl.id == 1)
        return self.db.scalars(stmt.with_for_update() if lock else stmt).one()

    def website_exists(self, website_id: int) -> bool:
        return bool(self.db.scalar(select(exists().where(Website.id == website_id))))

    def active_sites(self) -> list[int]:
        return list(
            self.db.scalars(
                select(Website.id).where(Website.status == "active").order_by(Website.id)
            )
        )

    def medium_sites(self, category: str | None) -> list[tuple[int, int]]:
        # An account without explicit assignments is shared by all active sites.
        stmt = (
            select(Medium.id, Website.id)
            .select_from(Medium)
            .join(MediumPlatform, Medium.platform_id == MediumPlatform.id)
            .outerjoin(WebsiteMediumAssignment, WebsiteMediumAssignment.medium_id == Medium.id)
            .join(
                Website,
                or_(
                    WebsiteMediumAssignment.website_id == Website.id,
                    WebsiteMediumAssignment.website_id.is_(None),
                ),
            )
            .where(
                Website.status == "active",
                Medium.is_active,
                ~Medium.is_archived,
                MediumPlatform.is_active,
            )
            .order_by(Medium.id, Website.id)
        )
        if category:
            stmt = stmt.where(MediumPlatform.category == category)
        return list(self.db.execute(stmt).tuples())

    def has_plan(
        self,
        site_id: int,
        start: datetime,
        end: datetime,
        period: str,
        medium_id: int | None = None,
        post_type: str | None = None,
    ) -> bool:
        stmt = select(EditorialPlan.id).where(
            EditorialPlan.medium_id == medium_id,
            EditorialPlan.post_type == post_type,
            EditorialPlan.starts_at <= end,
            EditorialPlan.ends_at >= start,
            EditorialPlan.status.not_in(("cancelled", "archived")),
        )
        if medium_id is None:
            stmt = stmt.where(
                EditorialPlan.website_id == site_id,
                EditorialPlan.plan_type == period,
                ~EditorialPlan.title.startswith("Website blogs · "),
            )
        return self.db.scalar(stmt.limit(1)) is not None

    @staticmethod
    def _social_due(now: datetime) -> ColumnElement[bool]:
        return (
            PublishingJob.status.in_(("queued", "deferred"))
            & (PublishingJob.publishing_method == "api")
            & (func.coalesce(PublishingJob.next_retry_at, PublishingJob.available_at) <= now)
            & or_(PublishingJob.scheduled_at.is_(None), PublishingJob.scheduled_at <= now)
        )

    def social_due(self, website_id: int, now: datetime) -> list[int]:
        return list(
            self.db.scalars(
                select(PublishingJob.id)
                .where(PublishingJob.website_id == website_id, self._social_due(now))
                .order_by(PublishingJob.priority, PublishingJob.id)
                .limit(10)
            )
        )

    def due_publication_targets(
        self, now: datetime, *, stale_before: datetime
    ) -> list[tuple[str, int]]:
        """One poll for the three queues. The handlers still claim and recheck each job."""
        social = (
            select(literal("social_publish"), PublishingJob.website_id)
            .distinct()
            .join(Website, Website.id == PublishingJob.website_id)
            .where(Website.status == "active", self._social_due(now))
        )
        job = ArticlePublicationJob
        profile = ArticlePublishingProfile
        blog = website_publication_filter()
        due = (job.status == "queued") & (job.available_at <= now)
        stale = (job.status == "processing") & (job.started_at < stale_before)
        articles = (
            select(
                case((blog, "website_blog_publish"), else_="article_publish"),
                EditorialArticle.website_id,
            )
            .distinct()
            .select_from(job)
            .join(EditorialArticle, EditorialArticle.id == job.article_id)
            .join(profile, profile.id == job.profile_id)
            .join(Website, Website.id == EditorialArticle.website_id)
            .where(
                Website.status == "active",
                or_(
                    blog & (profile.website_id == Website.id) & (due | stale),
                    ~blog & due & profile.enabled.is_(True)
                    & (profile.connection_status == "connected")
                    & or_(profile.website_id == Website.id, profile.medium_id.is_not(None)),
                ),
            )
        )
        return list(self.db.execute(union_all(social, articles)).tuples())

    def recent_publish_failure(self, kind: str, website_id: int, since: datetime) -> bool:
        return bool(
            self.db.scalar(
                select(
                    exists().where(
                        AutomationJob.website_id == website_id,
                        AutomationJob.kind == kind,
                        AutomationJob.dry_run.is_(False),
                        AutomationJob.status.in_(("failed", "skipped", "blocked")),
                        AutomationJob.finished_at >= since,
                    )
                )
            )
        )

    def rules(self) -> list[AutomationRule]:
        # Only migrated global rows belong in the centralized schedule catalog.
        # Legacy website rows remain available for history and migration review.
        return list(
            self.db.scalars(
                select(AutomationRule).where(
                    AutomationRule.website_id.is_(None),
                    AutomationRule.global_kind.is_not(None),
                )
            )
        )

    def rule(self, kind: str) -> AutomationRule | None:
        return self.db.scalar(
            select(AutomationRule)
            .where(AutomationRule.global_kind == kind)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    def due_rules(self, now: datetime) -> list[AutomationRule]:
        return list(
            self.db.scalars(
                select(AutomationRule)
                .where(
                    AutomationRule.website_id.is_(None),
                    AutomationRule.enabled,
                    AutomationRule.review_reason.is_(None),
                    AutomationRule.next_run_at <= now,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )

    def outstanding(self, publishing: set[str], *, running_only: bool = False) -> bool:
        states = ("running",) if running_only else ("queued", "scheduled", "running")
        return bool(
            self.db.scalar(
                select(
                    exists().where(
                        AutomationJob.status.in_(states),
                        AutomationJob.kind.not_in(publishing),
                        AutomationJob.dry_run.is_(False),
                    )
                )
            )
        )

    def prerequisite_jobs(self, website_id: int, kinds: set[str]) -> list[AutomationJob]:
        ids = (
            select(func.max(AutomationJob.id))
            .join(AutomationRule, AutomationRule.id == AutomationJob.rule_id)
            .where(
                AutomationJob.website_id == website_id,
                AutomationJob.kind.in_(kinds),
                ~AutomationJob.dry_run,
                or_(
                    (AutomationRule.website_id.is_(None) & AutomationRule.enabled),
                    AutomationJob.status.in_(OPEN),
                ),
            )
            .group_by(AutomationJob.kind)
        )
        return list(self.db.scalars(select(AutomationJob).where(AutomationJob.id.in_(ids))))

    def dependencies(self, ids: list[int]) -> list[AutomationJob]:
        return list(self.db.scalars(select(AutomationJob).where(AutomationJob.id.in_(ids))))

    def add_rule(self, rule: AutomationRule) -> None:
        self.db.add(rule)
        self.db.flush()

    def add_job(self, job: AutomationJob) -> None:
        self.db.add(job)
        self.db.flush()

    def job(self, job_id: int, *, lock: bool = False) -> AutomationJob | None:
        stmt = select(AutomationJob).where(AutomationJob.id == job_id)
        return self.db.scalar(
            stmt.with_for_update().execution_options(populate_existing=True) if lock else stmt
        )

    def rule_by_id(self, rule_id: int) -> AutomationRule | None:
        return self.db.get(AutomationRule, rule_id)

    def latest_jobs(self) -> dict[str, AutomationJob]:
        ids = (
            select(func.max(AutomationJob.id))
            .where(~AutomationJob.dry_run)
            .group_by(AutomationJob.kind)
        )
        jobs = self.db.scalars(
            select(AutomationJob)
            .where(
                ~AutomationJob.dry_run,
                or_(AutomationJob.id.in_(ids), AutomationJob.status.in_(OPEN)),
            )
            .order_by(AutomationJob.id.desc())
        )
        result: dict[str, AutomationJob] = {}
        rank = {"running": 4, "queued": 3, "scheduled": 3, "deferred": 2, "pending": 1}
        for job in jobs:
            prev = result.get(job.kind)
            if prev is None or rank.get(job.status, 0) > rank.get(prev.status, 0):
                result[job.kind] = job
        return result

    def last_runs(self) -> dict[str, datetime]:
        return dict(
            self.db.execute(
                select(AutomationJob.kind, func.max(AutomationJob.started_at))
                .where(~AutomationJob.dry_run, AutomationJob.started_at.is_not(None))
                .group_by(AutomationJob.kind)
            )
            .tuples()
            .all()
        )

    def active_job(self, key: str) -> AutomationJob | None:
        return self.db.scalar(
            select(AutomationJob).where(AutomationJob.active_key == key).with_for_update()
        )

    def slot_exists(self, key: str) -> bool:
        return (
            self.db.scalar(
                select(AutomationJob.id)
                .where(AutomationJob.idempotency_key == key)
                .with_for_update()
            )
            is not None
        )

    def queued_jobs(
        self,
        now: datetime,
        *,
        dry_only: bool = False,
        limit: int = 25,
        publishing: set[str],
        publish_only: bool | None,
    ) -> list[AutomationJob]:
        stmt = select(AutomationJob).where(
            AutomationJob.status.in_(CLAIMABLE),
            AutomationJob.scheduled_at <= now,
        )
        if publish_only is not None:
            is_publish = AutomationJob.kind.in_(publishing)
            stmt = stmt.where(is_publish if publish_only else ~is_publish)
        if dry_only:
            stmt = stmt.where(AutomationJob.dry_run.is_(True))
        stmt = (
            stmt.order_by(
                AutomationJob.kind.in_(publishing).desc(),
                AutomationJob.id,
            )
            .limit(limit)
            .with_for_update()
        )
        return list(self.db.scalars(stmt))

    def expired(self, now: datetime, *, limit: int = 100) -> list[AutomationJob]:
        stmt = (
            select(AutomationJob)
            .where(AutomationJob.status == "running", AutomationJob.lease_expires_at <= now)
            .order_by(AutomationJob.lease_expires_at, AutomationJob.id)
            .limit(limit)
            .with_for_update()
        )
        return list(self.db.scalars(stmt))

    def heartbeat(
        self,
        job_id: int,
        token: str,
        now: datetime,
        lease_seconds: int,
    ) -> bool:
        stmt = (
            update(AutomationJob)
            .where(
                AutomationJob.id == job_id,
                AutomationJob.status == "running",
                AutomationJob.claim_token == token,
                AutomationJob.lease_expires_at > now,
            )
            .values(heartbeat_at=now, lease_expires_at=now + timedelta(seconds=lease_seconds))
        )
        return bool(self.db.execute(stmt).rowcount)

    def running_count(self, kinds: set[str]) -> int:
        return int(
            self.db.scalar(
                select(func.count())
                .select_from(AutomationJob)
                .where(
                    AutomationJob.status == "running",
                    AutomationJob.dry_run.is_(False),
                    AutomationJob.kind.in_(kinds),
                )
            )
            or 0
        )

    def native_ai_running(self, cutoff: datetime) -> int:
        return int(
            self.db.scalar(
                select(func.count())
                .select_from(AiGenerationJob)
                .where(
                    AiGenerationJob.status == "processing",
                    func.coalesce(AiGenerationJob.heartbeat_at, AiGenerationJob.started_at)
                    > cutoff,
                )
            )
            or 0
        )

    def event(
        self,
        job: AutomationJob | None,
        status: str,
        *,
        created_at: datetime,
        detail: str | None = None,
        error_code: str | None = None,
        actor: str | None = None,
    ) -> None:
        self.db.add(
            AutomationEvent(
                job_id=job.id if job else None,
                website_id=job.website_id if job else None,
                kind=job.kind if job else None,
                status=status,
                detail=detail,
                error_code=error_code,
                actor=actor,
                created_at=created_at,
            )
        )

    def list_jobs(
        self,
        *,
        website_id: int | None,
        kind: str | None,
        status: str | None,
        date_from: datetime | None,
        date_to: datetime | None,
        search: str | None,
        page: int,
        page_size: int,
        search_kinds: tuple[str, ...] = (),
        view: str = "all",
        publishing: set[str] | None = None,
    ) -> tuple[list[AutomationJob], int]:
        conditions = []
        if view == "queue":
            conditions.append(AutomationJob.status.in_(OPEN))
        elif view == "history":
            conditions.append(AutomationJob.status.not_in(OPEN))
        for column, value in (
            (AutomationJob.website_id, website_id),
            (AutomationJob.kind, kind),
            (AutomationJob.status, status),
        ):
            if value is not None:
                conditions.append(column == value)
        if date_from is not None:
            conditions.append(AutomationJob.created_at >= date_from)
        if date_to is not None:
            conditions.append(AutomationJob.created_at <= date_to)
        if search:
            job_number = search.removeprefix("#")
            conditions.append(
                or_(
                    AutomationJob.website_id.in_(
                        select(Website.id).where(Website.name.icontains(search, autoescape=True))
                    ),
                    AutomationJob.kind.icontains(search, autoescape=True),
                    AutomationJob.kind.in_(search_kinds) if search_kinds else False,
                    AutomationJob.error.icontains(search, autoescape=True),
                    AutomationJob.dependency_reason.icontains(search, autoescape=True),
                    AutomationJob.worker_id.icontains(search, autoescape=True),
                    (
                        AutomationJob.id == int(job_number)
                        if len(job_number) <= 18 and job_number.isascii() and job_number.isdecimal()
                        else False
                    ),
                )
            )
        count = self.db.scalar(select(func.count()).select_from(AutomationJob).where(*conditions))
        stmt = select(AutomationJob, Website.name).outerjoin(
            Website, Website.id == AutomationJob.website_id
        )
        if view == "queue":
            # Rank the entire queue before filtering or paging. Both claim lanes
            # use FIFO job IDs assigned in dependency order under the control lock.
            order = (
                case(
                    (AutomationJob.status == "running", 0),
                    (AutomationJob.status == "pending", 3),
                    (AutomationJob.scheduled_at > func.utc_timestamp(), 2),
                    else_=1,
                ),
                AutomationJob.kind.in_(publishing or set()).desc(),
                AutomationJob.id,
            )
            ranked = (
                select(AutomationJob.id, func.row_number().over(order_by=order).label("position"))
                .where(AutomationJob.status.in_(OPEN))
                .subquery()
            )
            stmt = (
                stmt.join(ranked, ranked.c.id == AutomationJob.id)
                .add_columns(ranked.c.position)
                .order_by(ranked.c.position)
            )
        else:
            stmt = stmt.order_by(AutomationJob.created_at.desc(), AutomationJob.id.desc())
        rows = self.db.execute(
            stmt.where(*conditions).offset((page - 1) * page_size).limit(page_size)
        )
        jobs = []
        for row in rows:
            job = row[0]
            job.website_name = row[1]
            job.position = row[2] if view == "queue" else None
            jobs.append(job)
        return jobs, int(count or 0)

    def prune(self, cutoff: datetime) -> int:
        event_ids = list(
            self.db.scalars(
                select(AutomationEvent.id)
                .where(
                    AutomationEvent.created_at < cutoff,
                )
                .order_by(AutomationEvent.id)
                .limit(1000)
            )
        )
        if event_ids:
            self.db.execute(delete(AutomationEvent).where(AutomationEvent.id.in_(event_ids)))
        keep_ids = list(
            self.db.scalars(
                select(func.max(AutomationJob.id))
                .where(
                    AutomationJob.dry_run.is_(False),
                )
                .group_by(AutomationJob.rule_id)
            )
        )
        for ids in self.db.scalars(
            select(AutomationJob.prerequisite_ids).where(
                AutomationJob.status.in_((*OPEN, "blocked", "failed"))
            )
        ):
            keep_ids.extend(ids or [])
        job_ids = list(
            self.db.scalars(
                select(AutomationJob.id)
                .where(
                    AutomationJob.status.in_(RESOLVED),
                    AutomationJob.finished_at < cutoff,
                    AutomationJob.id.not_in(keep_ids),
                )
                .order_by(AutomationJob.id)
                .limit(1000)
            )
        )
        if job_ids:
            self.db.execute(delete(AutomationJob).where(AutomationJob.id.in_(job_ids)))
        return len(event_ids) + len(job_ids)

    def prune_logs(self, cutoff: datetime) -> int:
        """Delete expired diagnostic and audit logs while keeping domain records."""
        log_tables = (
            ("activity_logs", "created_at"),
            ("ai_generation_logs", "created_at"),
            ("publishing_logs", "created_at"),
            ("website_scan_logs", "created_at"),
            ("indexing_history", "created_at"),
            ("indexing_submission_history", "created_at"),
            ("content_approval_history", "created_at"),
        )
        removed = 0
        for table, column in log_tables:
            result = self.db.execute(
                text(f"DELETE FROM `{table}` WHERE `{column}` < :cutoff"),
                {"cutoff": cutoff},
            )
            removed += result.rowcount or 0
        return removed
