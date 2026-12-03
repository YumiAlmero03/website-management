from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import delete, exists, func, or_, select, update
from sqlalchemy.orm import Session

from app.models.ai_generation_job import AiGenerationJob
from app.models.automation import AutomationControl, AutomationEvent, AutomationJob, AutomationRule
from app.models.website import Website

CLAIMABLE = ("queued", "scheduled", "deferred")
RESOLVED = ("completed", "cancelled")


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

    def rules(self, website_id: int) -> list[AutomationRule]:
        stmt = select(AutomationRule).where(AutomationRule.website_id == website_id)
        return list(self.db.scalars(stmt))

    def rule(self, website_id: int, kind: str) -> AutomationRule | None:
        return self.db.scalar(
            select(AutomationRule).where(
                AutomationRule.website_id == website_id,
                AutomationRule.kind == kind,
            )
        )

    def due_rules(self, now: datetime, limit: int = 100) -> list[AutomationRule]:
        stmt = (
            select(AutomationRule)
            .where(AutomationRule.enabled.is_(True), AutomationRule.next_run_at <= now)
            .order_by(AutomationRule.next_run_at, AutomationRule.id)
            .limit(limit)
        )
        return list(self.db.scalars(stmt))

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

    def latest_jobs(self, website_id: int) -> dict[str, AutomationJob]:
        ids = (
            select(func.max(AutomationJob.id).label("job_id"))
            .where(AutomationJob.website_id == website_id, AutomationJob.dry_run.is_(False))
            .group_by(AutomationJob.kind)
        )
        stmt = select(AutomationJob).where(AutomationJob.id.in_(ids))
        return {job.kind: job for job in self.db.scalars(stmt)}

    def latest_executions(self, website_id: int) -> dict[str, AutomationJob]:
        ids = (
            select(func.max(AutomationJob.id).label("job_id"))
            .where(
                AutomationJob.website_id == website_id,
                AutomationJob.dry_run.is_(False),
                AutomationJob.started_at.is_not(None),
                AutomationJob.finished_at.is_not(None),
            )
            .group_by(AutomationJob.kind)
        )
        stmt = select(AutomationJob).where(AutomationJob.id.in_(ids))
        return {job.kind: job for job in self.db.scalars(stmt)}

    def active_job(self, key: str) -> AutomationJob | None:
        return self.db.scalar(select(AutomationJob).where(AutomationJob.active_key == key))

    def queued_jobs(
        self,
        now: datetime,
        *,
        dry_only: bool = False,
        limit: int = 25,
    ) -> list[AutomationJob]:
        stmt = select(AutomationJob).where(
            AutomationJob.status.in_(CLAIMABLE),
            AutomationJob.scheduled_at <= now,
        )
        if dry_only:
            stmt = stmt.where(AutomationJob.dry_run.is_(True))
        stmt = (
            stmt.order_by(
                AutomationJob.priority.desc(),
                AutomationJob.scheduled_at,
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
    ) -> tuple[list[AutomationJob], int]:
        conditions = []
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
        stmt = (
            select(AutomationJob)
            .where(*conditions)
            .order_by(
                AutomationJob.created_at.desc(),
                AutomationJob.id.desc(),
            )
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        return list(self.db.scalars(stmt)), int(count or 0)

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
