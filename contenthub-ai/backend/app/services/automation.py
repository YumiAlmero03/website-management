from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from threading import Event, Thread
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import text
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import Settings
from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.core.logging import get_logger, redact_text
from app.models.automation import AutomationControl, AutomationJob, AutomationRule
from app.models.base import ensure_utc, utc_now_naive
from app.repositories.automation_repo import CLAIMABLE, AutomationRepository
from app.repositories.editorial_repo import SQLAlchemyEditorialRepository
from app.repositories.settings_repo import SQLAlchemySettingsRepository
from app.schemas.automation import ControlResponse, Readiness, RuleResponse, RuleSettings
from app.schemas.blog_generation import BlogGenerationSettings
from app.services.automation_handlers import HANDLER_CATALOG, HandlerError, HandlerRegistry
from app.services.monitoring.health_service import HealthService
from app.services.monitoring.resource_slots import occupied_slots

logger = get_logger("automation")
SessionFactory = Callable[[], Session]
AI_KINDS = {
    "social_drafts",
    "article_generate",
    "website_blog_prepare",
    "planned_keywords_generate",
}
PUBLISH_KINDS = {"social_publish", "article_publish", "website_blog_publish"}
WEBSITE_BLOG_KINDS = {"website_blog_prepare", "website_blog_publish"}
REPLAY_SAFE = {
    "scan",
    "keywords",
    "approval_prep",
    "index_recheck",
    "daily_report",
    "content_source_refresh",
    "sports_schedule_sync",
    "backlink_prepare",
    "random_prepare",
    "medium_targets",
    "manual_task_creation",
    "backlink_detect",
    "backlink_verify",
    "backlink_indexnow",
    "backlink_google_inspect",
    "backlink_index_recheck",
    "website_blog_prepare",
    "website_blog_publish",
    "planned_keywords_generate",
}
ACTIVE = {"pending", "scheduled", "queued", "running", "deferred", "needs_verification"}


def next_schedule(rule: RuleSettings | AutomationRule, after: datetime) -> datetime:
    """Return the first occurrence strictly after a UTC-naive timestamp."""
    if rule.frequency == "interval":
        return after + timedelta(minutes=rule.interval_minutes)
    zone = ZoneInfo(rule.timezone)
    hour, minute = map(int, rule.time.split(":"))
    local = after.replace(tzinfo=UTC).astimezone(zone)
    if rule.frequency == "hourly":
        offset = (minute - local.minute) % 60
        candidate = after.replace(second=0, microsecond=0) + timedelta(minutes=offset)
        return candidate if candidate > after else candidate + timedelta(hours=1)

    # Calendar schedules follow wall-clock time. On an ambiguous fall-back hour
    # run once at fold 0. A missing spring-forward hour moves forward by the gap.
    for days in range(32):
        date = local.date() + timedelta(days=days)
        if rule.frequency in {"weekly", "specific_days"} and date.weekday() not in rule.weekdays:
            continue
        if rule.frequency == "monthly" and date.day != rule.day_of_month:
            continue
        candidate = datetime(date.year, date.month, date.day, hour, minute, tzinfo=zone)
        utc_candidate = candidate.astimezone(UTC).replace(tzinfo=None)
        if utc_candidate > after:
            return utc_candidate
    raise ValueError("The schedule does not contain an occurrence within 32 days.")


def _safe_text(value: str) -> str:
    value = re.sub(r"https?://[^/@\s]+:[^/@\s]+@", "https://[REDACTED]@", value)
    value = re.sub(r"(?i)\b(?:set-cookie|authorization|cookie)\s*:[^\n]+", "[REDACTED]", value)
    return redact_text(value)[:1024]


def _safe_value(value: Any, level: int = 0) -> Any:
    """Bound and redact worker output before writing it to history."""
    if level > 4:
        return None
    if isinstance(value, dict):
        measured_tokens = {
            "gemini_input_tokens",
            "gemini_output_tokens",
            "input_tokens",
            "output_tokens",
            "total_tokens",
        }
        hidden = (
            "header",
            "secret",
            "password",
            "cookie",
            "authorization",
            "api_key",
            "apikey",
            "credential",
            "token",
            "private_key",
        )
        return {
            _safe_text(str(key))[:96]: (
                "[REDACTED]"
                if any(part in str(key).lower() for part in hidden)
                and not (key in measured_tokens and type(item) is int)
                else _safe_value(item, level + 1)
            )
            for key, item in list(value.items())[:30]
        }
    if isinstance(value, list | tuple):
        return [_safe_value(item, level + 1) for item in value[:30]]
    if isinstance(value, str):
        return _safe_text(value)
    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, float):
        return value if value == value and abs(value) != float("inf") else None
    return None


def _active_key(
    kind: str, website_id: int, dry_run: bool, parameters: dict[str, Any] | None = None
) -> str:
    if kind == "content_source_refresh" and parameters and parameters.get("source_id"):
        return f"{website_id}:source:{parameters['source_id']}"
    return f"{website_id}:{'dry' if dry_run else 'live'}:{kind}"


def _resource_key(job: AutomationJob) -> str:
    if not job.dry_run and job.kind in {"content_source_refresh", "sports_schedule_sync"}:
        return "content-source-refresh"
    if not job.dry_run and job.kind in {
        "index_recheck",
        "backlink_google_inspect",
        "backlink_index_recheck",
    }:
        return "shared-index-inspection"
    if not job.dry_run and job.kind == "index_recheck":
        return "google-inspection-budget"
    if not job.dry_run and job.kind in {"scan", "keywords", "approval_prep"}:
        return f"{job.website_id}:content"
    if not job.dry_run and job.kind in AI_KINDS:
        return f"{job.website_id}:generation"
    assert job.active_key
    return job.active_key


def _rule_settings(rule: AutomationRule | None, timezone: str) -> RuleSettings:
    if rule is None:
        return RuleSettings(timezone=timezone)
    return RuleSettings.model_validate(rule, from_attributes=True)


def _new_job(
    rule: AutomationRule,
    now: datetime,
    *,
    trigger: str,
    dry_run: bool = False,
    due: datetime | None = None,
    dependency_reason: str | None = None,
) -> AutomationJob:
    stamp = due.isoformat(timespec="seconds") if due is not None else str(uuid4())
    status = "blocked" if dependency_reason else "scheduled" if due is not None else "queued"
    return AutomationJob(
        rule_id=rule.id,
        website_id=rule.website_id,
        kind=rule.kind,
        status=status,
        idempotency_key=f"{trigger}:{rule.id}:{stamp}",
        active_key=None if dependency_reason else _active_key(rule.kind, rule.website_id, dry_run),
        priority=rule.priority,
        max_attempts=rule.max_attempts,
        scheduled_at=now.replace(microsecond=0),
        trigger=trigger,
        dry_run=dry_run,
        dependency_reason=dependency_reason,
        error_code="DEPENDENCY_BLOCKED" if dependency_reason else None,
        finished_at=now if dependency_reason else None,
    )


class AutomationService:
    def __init__(self, settings: Settings, db: Session) -> None:
        self.settings = settings
        self.repo = AutomationRepository(db)
        self.registry = HandlerRegistry(settings, db)

    def _validate_kind(self, kind: str) -> None:
        if kind not in HANDLER_CATALOG:
            raise NotFoundError("Unknown automation type.")

    def _validate_site(self, website_id: int) -> None:
        if not self.repo.website_exists(website_id):
            raise NotFoundError("Website not found.")

    def _readiness(self, kind: str, website_id: int) -> Readiness:
        if not self.settings.automation_managed_schedules:
            return Readiness(ready=False, reason="Managed automation is disabled in settings.")
        result = self.registry.readiness(kind, website_id)
        reason = result.get("reason")
        return Readiness(
            ready=bool(result.get("ready")), reason=_safe_text(reason) if reason else None
        )

    def control(self, row: AutomationControl | None = None) -> ControlResponse:
        row = row or self.repo.control()
        worker_timeout = timedelta(
            seconds=max(
                45,
                3 * self.settings.automation_worker_poll_seconds,
                self.settings.automation_lease_seconds * 2 / 3,
            )
        )
        return ControlResponse(
            paused=row.paused,
            managed=self.settings.automation_managed_schedules,
            scheduler_checked_at=ensure_utc(row.scheduler_checked_at),
            worker_checked_at=ensure_utc(row.worker_checked_at),
            retention_days=self.settings.automation_history_retention_days,
            worker_available=bool(
                row.worker_checked_at and utc_now_naive() - row.worker_checked_at <= worker_timeout
            ),
        )

    def set_paused(self, paused: bool, *, actor: str) -> ControlResponse:
        row = self.repo.control(lock=True)
        if row.paused != paused:
            row.paused = paused
            self.repo.event(
                None,
                "paused" if paused else "resumed",
                created_at=utc_now_naive(),
                detail=(
                    "Automation emergency pause activated."
                    if paused
                    else "Automation emergency pause lifted."
                ),
                actor=actor,
            )
        self.repo.db.commit()
        return self.control(row)

    def list_rules(self, website_id: int) -> list[RuleResponse]:
        self._validate_site(website_id)
        control = self.repo.control()
        rules = {row.kind: row for row in self.repo.rules(website_id)}
        latest = self.repo.latest_jobs(website_id)
        executions = self.repo.latest_executions(website_id)
        return [
            self._rule_response(
                kind,
                website_id,
                rules.get(kind),
                latest.get(kind),
                executions.get(kind),
                control.paused,
            )
            for kind in HANDLER_CATALOG
        ]

    def _rule_response(
        self,
        kind: str,
        website_id: int,
        rule: AutomationRule | None,
        latest: AutomationJob | None,
        execution: AutomationJob | None,
        paused: bool,
    ) -> RuleResponse:
        config = _rule_settings(rule, self.settings.app_timezone)
        readiness = self._readiness(kind, website_id)
        status = "idle"
        if latest and latest.status in ACTIVE:
            status = "paused" if latest.error_code == "OPERATOR_PAUSE" else latest.status
        elif not readiness.ready:
            status = "blocked"
        elif not config.enabled:
            status = "disabled"
        elif paused:
            status = "paused"
        elif latest:
            status = latest.status
        return RuleResponse(
            **config.model_dump(),
            id=rule.id if rule else None,
            website_id=website_id,
            kind=kind,
            label=HANDLER_CATALOG[kind].label,
            readiness=readiness,
            status=status,
            next_run_at=ensure_utc(rule.next_run_at) if rule else None,
            last_run_at=ensure_utc(execution.started_at) if execution else None,
            last_result=execution.result if execution else None,
        )

    def update_rule(
        self,
        website_id: int,
        kind: str,
        data: RuleSettings,
        *,
        actor: str,
        website_settings: bool = False,
        commit: bool = True,
    ) -> RuleResponse:
        self._validate_kind(kind)
        if kind in WEBSITE_BLOG_KINDS and not website_settings:
            raise ConflictError("Configure this rule in the website's Blog Generation settings.")
        control = self.repo.control(lock=True)
        self._validate_site(website_id)
        if data.enabled and not (readiness := self._readiness(kind, website_id)).ready:
            raise ConflictError(readiness.reason or "Automation dependencies are unavailable.")
        rule = self.repo.rule(website_id, kind)
        now = utc_now_naive()
        values = data.model_dump()
        schedule_fields = {
            "enabled",
            "frequency",
            "timezone",
            "time",
            "weekdays",
            "day_of_month",
            "interval_minutes",
        }
        previous = _rule_settings(rule, self.settings.app_timezone)
        if not rule:
            rule = AutomationRule(website_id=website_id, kind=kind, **values)
            self.repo.add_rule(rule)
        else:
            for name, value in values.items():
                setattr(rule, name, value)
        if not data.enabled:
            rule.next_run_at = None
        elif rule.next_run_at is None or any(
            values[name] != getattr(previous, name) for name in schedule_fields
        ):
            rule.next_run_at = next_schedule(data, now)
        self.repo.event(
            None,
            "configured",
            created_at=now,
            actor=actor,
            detail=f"Updated {kind} automation for website #{website_id}.",
        )
        if commit:
            self.repo.db.commit()
        else:
            self.repo.db.flush()
        return self._rule_response(
            kind,
            website_id,
            rule,
            self.repo.latest_jobs(website_id).get(kind),
            self.repo.latest_executions(website_id).get(kind),
            control.paused,
        )

    def run_now(
        self,
        website_id: int,
        kind: str,
        *,
        dry_run: bool,
        actor: str,
        parameters: dict[str, Any] | None = None,
    ) -> AutomationJob:
        self._validate_kind(kind)
        if not self.settings.automation_managed_schedules:
            raise ConflictError("Managed automation is disabled in settings.")
        control = self.repo.control(lock=True)
        self._validate_site(website_id)
        if control.paused and not dry_run:
            raise ConflictError("Resume automation before requesting a live run.")
        rule = self.repo.rule(website_id, kind)
        if not rule:
            config = _rule_settings(None, self.settings.app_timezone)
            rule = AutomationRule(website_id=website_id, kind=kind, **config.model_dump())
            self.repo.add_rule(rule)

        key = _active_key(kind, website_id, dry_run, parameters)
        if existing := self.repo.active_job(key):
            if existing.kind == kind:
                if parameters and (
                    (existing.parameters or {}).get("week_start") != parameters.get("week_start")
                ):
                    raise ConflictError("Wait for the active blog preparation week to finish.")
                self.repo.db.commit()
                return existing
            raise ConflictError("A different automation already controls this website resource.")

        dependency_reason = None
        if not dry_run:
            status = self._readiness(kind, website_id)
            if not status.ready:
                dependency_reason = status.reason or "Automation dependencies are unavailable."
            elif kind in PUBLISH_KINDS and not rule.enabled:
                dependency_reason = "Enable this verified publishing rule before a live run."
        now = utc_now_naive()
        job = _new_job(
            rule, now, trigger="manual", dry_run=dry_run, dependency_reason=dependency_reason
        )
        job.parameters = parameters
        if job.active_key:
            job.active_key = key
        self.repo.add_job(job)
        self.repo.event(
            job,
            job.status,
            created_at=now,
            actor=actor,
            detail=dependency_reason,
            error_code=job.error_code,
        )
        self.repo.db.commit()
        return job

    def sync_website_blog_rules(
        self, website_id: int, data: BlogGenerationSettings, *, actor: str,
    ) -> None:
        self.update_rule(
            website_id, "website_blog_prepare",
            RuleSettings(
                enabled=data.automatic_generation_enabled,
                frequency="weekly",
                time=data.generation_time.strftime("%H:%M"),
                weekdays=[data.generation_day],
                timezone="Asia/Manila",
            ),
            actor=actor, website_settings=True, commit=False,
        )
        self.update_rule(
            website_id, "website_blog_publish",
            RuleSettings(
                enabled=data.publishing_profile_id is not None,
                frequency="interval", interval_minutes=5, timezone="Asia/Manila",
            ),
            actor=actor, website_settings=True, commit=False,
        )
        self.repo.db.commit()

    def get_job(self, job_id: int, *, lock: bool = False) -> AutomationJob:
        job = self.repo.job(job_id, lock=lock)
        if not job:
            raise NotFoundError("Automation job not found.")
        return job

    def operate(self, job_id: int, action: str, *, actor: str) -> AutomationJob:
        if action in {"resume", "retry"} and not self.settings.automation_managed_schedules:
            raise ConflictError("Managed automation is disabled in settings.")
        control = self.repo.control(lock=True)
        job = self.get_job(job_id, lock=True)
        now = utc_now_naive()
        if action == "pause" and job.status in CLAIMABLE:
            job.status = "pending"
            job.error = "Paused by the administrator."
            job.error_code = "OPERATOR_PAUSE"
        elif action == "cancel" and (job.status in (*CLAIMABLE, "pending")):
            job.status = "cancelled"
            job.finished_at = now
            job.active_key = None
            job.error = "Cancelled by the administrator."
            job.error_code = "OPERATOR_CANCEL"
        elif action == "resume" and job.status == "pending" and job.error_code == "OPERATOR_PAUSE":
            job.status = "queued"
            job.scheduled_at = now.replace(microsecond=0)
            job.error = None
            job.error_code = None
        elif action == "retry" and job.status in {"failed", "blocked"}:
            if not job.dry_run and control.paused:
                raise ConflictError("Resume automation before retrying a live job.")
            if not job.dry_run and not (rd := self._readiness(job.kind, job.website_id)).ready:
                raise ConflictError(rd.reason or "Automation dependencies are unavailable.")
            key = _active_key(job.kind, job.website_id, job.dry_run, job.parameters)
            if self.repo.active_job(key):
                raise ConflictError("An automation already controls this website resource.")
            job.active_key = key
            job.status = "queued"
            job.attempt_count = 0
            job.progress = 0
            job.scheduled_at = now.replace(microsecond=0)
            job.started_at = None
            job.finished_at = None
            job.heartbeat_at = None
            job.result = None
            job.error = None
            job.error_code = None
            job.dependency_reason = None
        else:
            raise ConflictError(f"'{action}' is unavailable while this job is {job.status}.")
        self.repo.event(
            job,
            job.status,
            created_at=now,
            actor=actor,
            detail=job.error,
            error_code=job.error_code,
        )
        self.repo.db.commit()
        return job


def dispatch_once(settings: Settings, session_factory: SessionFactory) -> int:
    if not settings.automation_managed_schedules:
        return 0
    now = utc_now_naive()
    count = 0
    with session_factory() as db:
        repo = AutomationRepository(db)
        control = repo.control(lock=True)
        control.scheduler_checked_at = now
        if not control.paused:
            for rule in repo.due_rules(now):
                due = rule.next_run_at
                rule.next_run_at = next_schedule(rule, now)
                if repo.active_job(_active_key(rule.kind, rule.website_id, False)):
                    continue
                if rule.kind == "website_blog_publish" and not (
                    SQLAlchemyEditorialRepository(db).list_due_publication_jobs(
                        limit=1, website_blog_id=rule.website_id,
                        stale_before=now - timedelta(
                            minutes=settings.publishing_stale_timeout_minutes,
                        ),
                    )
                ):
                    continue
                job = _new_job(rule, now, trigger="schedule", due=due)
                repo.add_job(job)
                repo.event(job, "scheduled", created_at=now)
                count += 1
        db.commit()
    return count


def _retry_delay(attempt: int, retry_after: int | None = None) -> timedelta:
    seconds = min(3600, 30 * 2 ** max(0, min(attempt - 1, 8)))
    return timedelta(seconds=max(seconds, min(86400, retry_after or 0)))


def _finish(
    repo: AutomationRepository,
    job: AutomationJob,
    status: str,
    now: datetime,
    *,
    error: str | None = None,
    code: str | None = None,
    result: dict[str, Any] | None = None,
    recheck_at: datetime | None = None,
) -> None:
    job.status = status
    job.error = _safe_text(error) if error else None
    job.error_code = _safe_text(code)[:64] if code else None
    job.claim_token = None
    job.lease_expires_at = None
    if status == "deferred":
        assert recheck_at is not None
        job.scheduled_at = recheck_at
    else:
        job.finished_at = now
        if status != "needs_verification":
            job.active_key = None
    if status == "completed":
        job.progress = 100
        job.result = _safe_value(result or {})
    if status == "blocked":
        job.dependency_reason = job.error
    repo.event(job, status, created_at=now, detail=job.error, error_code=job.error_code)


def _recover(repo: AutomationRepository, now: datetime) -> None:
    for job in repo.expired(now):
        detail = "The worker lease expired before the outcome was recorded."
        if not job.dry_run and job.kind not in REPLAY_SAFE:
            _finish(repo, job, "needs_verification", now, error=detail, code="WORKER_INTERRUPTED")
        elif job.attempt_count >= job.max_attempts:
            _finish(repo, job, "failed", now, error=detail, code="WORKER_INTERRUPTED")
        else:
            _finish(
                repo,
                job,
                "deferred",
                now,
                error=detail,
                code="WORKER_INTERRUPTED",
                recheck_at=now + _retry_delay(job.attempt_count),
            )


def _capacity_problem(
    settings: Settings,
    repo: AutomationRepository,
    job: AutomationJob,
    now: datetime,
    resources: Any,
) -> str | None:
    if resources is None:
        return "Resource Guardian could not verify the current host capacity."
    if resources.guardian_status != "normal":
        return " ".join(resources.guardian_reasons) or "Resource Guardian detected pressure."
    if job.kind in AI_KINDS:
        limit = min(settings.automation_max_ai_jobs, resources.thresholds.max_concurrent_generation)
        running = max(
            repo.running_count(AI_KINDS),
            occupied_slots(settings.resolved_storage_root, "ai", limit),
            repo.native_ai_running(now - timedelta(minutes=settings.ai_job_stale_timeout_minutes)),
        )
        if running >= limit:
            return "The AI generation concurrency limit is currently reached."
    if job.kind == "scan" and settings.scanner_enable_playwright:
        limit = min(
            settings.automation_max_playwright_jobs, resources.thresholds.max_concurrent_browsers
        )
        occupied = occupied_slots(settings.resolved_storage_root, "playwright", limit)
        if max(repo.running_count({"scan"}), occupied) >= limit:
            return "The Playwright concurrency limit is currently reached."
    return None


def _claim(
    settings: Settings,
    session_factory: SessionFactory,
    worker_id: str,
) -> AutomationJob | None:
    with session_factory() as db:
        # Fetch settings before serializing the queue claim. Threshold settings are
        # text/numeric snapshots and the host sample is never taken under the lock.
        overrides = SQLAlchemySettingsRepository(db).list_all()
        settings_map = {row.setting_key: row.value_json for row in overrides if not row.is_secret}
        try:
            resources = HealthService(settings=settings).get_system_resources(
                effective_settings=settings_map,
            )
        except (OSError, ValueError, TypeError):
            resources = None
        db.rollback()
        now = utc_now_naive()
        repo = AutomationRepository(db)
        control = repo.control(lock=True)
        if control.worker_checked_at is None or (
            now - control.worker_checked_at >= timedelta(seconds=15)
        ):
            control.worker_checked_at = now
        _recover(repo, now)
        db.flush()
        registry = HandlerRegistry(settings, db)
        claimed = None
        for job in repo.queued_jobs(now, dry_only=control.paused):
            reason = None
            if not job.dry_run:
                rule = repo.rule_by_id(job.rule_id)
                if (job.trigger == "schedule" or job.kind in PUBLISH_KINDS) and (
                    not rule or not rule.enabled
                ):
                    reason = "This automation rule is disabled."
                elif not (readiness := registry.readiness(job.kind, job.website_id)).get("ready"):
                    reason = readiness.get("reason") or "Automation dependencies are unavailable."
            if reason:
                _finish(repo, job, "blocked", now, error=reason, code="DEPENDENCY_BLOCKED")
                continue
            if not job.dry_run and (
                reason := _capacity_problem(settings, repo, job, now, resources)
            ):
                delay = resources.thresholds.recheck_interval_minutes if resources else 5
                _finish(
                    repo,
                    job,
                    "deferred",
                    now,
                    error=reason,
                    code="RESOURCE_GUARDIAN",
                    recheck_at=now + timedelta(minutes=delay),
                )
                continue
            job.status = "running"
            job.attempt_count += 1
            job.progress = max(1, job.progress)
            job.started_at = job.started_at or now
            job.worker_id = _safe_text(worker_id)[:96]
            job.claim_token = str(uuid4())
            job.heartbeat_at = now
            job.lease_expires_at = now + timedelta(seconds=settings.automation_lease_seconds)
            job.finished_at = None
            job.error = None
            job.error_code = None
            job.dependency_reason = None
            repo.event(job, "running", created_at=now, actor=job.worker_id)
            claimed = job
            break
        db.commit()
        if claimed:
            if db.expire_on_commit:
                db.refresh(claimed)
            db.expunge(claimed)
        return claimed


def _heartbeat(
    settings: Settings,
    session_factory: SessionFactory,
    job_id: int,
    token: str,
    stop: Event,
) -> None:
    delay = max(2, settings.automation_lease_seconds / 3)
    while not stop.wait(delay):
        try:
            with session_factory() as db:
                repo = AutomationRepository(db)
                control = repo.control(lock=True)
                now = utc_now_naive()
                if not repo.heartbeat(job_id, token, now, settings.automation_lease_seconds):
                    return
                control.worker_checked_at = now
                db.commit()
        except SQLAlchemyError:
            logger.warning("Automation heartbeat interrupted for job %s", job_id)


@contextmanager
def _execution_lock(
    session_factory: SessionFactory,
    database_name: str,
    key: str,
) -> Iterator[bool]:
    """Hold a server lock on one dedicated connection during actual execution."""
    digest = hashlib.sha256(f"{database_name}:{key}".encode()).hexdigest()[:48]
    name = f"automation:{digest}"
    with session_factory() as db:
        acquired = db.scalar(text("SELECT GET_LOCK(:name, 0)"), {"name": name}) == 1
        try:
            yield acquired
        finally:
            if acquired:
                db.scalar(text("SELECT RELEASE_LOCK(:name)"), {"name": name})


def _record_outcome(
    session_factory: SessionFactory,
    job: AutomationJob,
    *,
    status: str,
    error: str | None = None,
    code: str | None = None,
    result: dict[str, Any] | None = None,
    retry_after: int | None = None,
    unstarted: bool = False,
) -> None:
    with session_factory() as db:
        repo = AutomationRepository(db)
        repo.control(lock=True)
        current = repo.job(job.id, lock=True)
        if not current or current.claim_token != job.claim_token or current.status != "running":
            # A different worker has already resolved the expired lease.
            return
        now = utc_now_naive()
        if unstarted:
            current.attempt_count -= 1
            if current.attempt_count == 0:
                current.started_at = None
        if not unstarted and status == "deferred" and current.attempt_count >= current.max_attempts:
            status = "failed"
        _finish(
            repo,
            current,
            status,
            now,
            error=error,
            code=code,
            result=result,
            recheck_at=now + _retry_delay(current.attempt_count, retry_after),
        )
        db.commit()


def _job_allowed_before_handler(
    session_factory: SessionFactory,
    job: AutomationJob,
) -> bool:
    with session_factory() as db:
        repo = AutomationRepository(db)
        control = repo.control(lock=True)
        current = repo.job(job.id, lock=True)
        if current and not job.dry_run and (job.trigger == "schedule" or job.kind in PUBLISH_KINDS):
            rule = repo.rule_by_id(current.rule_id)
            if not rule or not rule.enabled:
                return False
        return bool(
            current
            and current.status == "running"
            and current.claim_token == job.claim_token
            and current.lease_expires_at
            and current.lease_expires_at > utc_now_naive()
            and (job.dry_run or not control.paused)
        )


def run_worker_once(settings: Settings, session_factory: SessionFactory, worker_id: str) -> bool:
    if not settings.automation_managed_schedules:
        return False
    job = _claim(settings, session_factory, worker_id)
    if not job:
        return False
    assert job.claim_token and job.active_key
    stop = Event()
    heartbeat = Thread(
        target=_heartbeat,
        args=(settings, session_factory, job.id, job.claim_token, stop),
        name=f"automation-heartbeat-{job.id}",
        daemon=True,
    )
    heartbeat.start()
    try:
        with _execution_lock(session_factory, settings.db_name, _resource_key(job)) as acquired:
            if not acquired or not _job_allowed_before_handler(session_factory, job):
                _record_outcome(
                    session_factory,
                    job,
                    status="deferred",
                    error="An administrator pause or an active resource prevented the run.",
                    code="EXECUTION_PAUSED",
                    unstarted=True,
                )
                return True
            with session_factory() as db:
                registry = HandlerRegistry(settings, db)
                if job.dry_run:
                    result = registry.dry_run(job.kind, job.website_id)
                    db.rollback()
                else:
                    result = registry.execute(job.kind, job.website_id, run_id=job.id)
                    db.commit()
            _record_outcome(session_factory, job, status="completed", result=result)
    except HandlerError as exc:
        status = (
            "needs_verification"
            if exc.needs_verification
            else ("deferred" if exc.retryable else "failed")
        )
        _record_outcome(
            session_factory,
            job,
            status=status,
            error=exc.detail,
            code="HANDLER_ERROR",
            retry_after=exc.retry_after_seconds,
        )
    except AppError as exc:
        retryable = exc.status_code in (429, 502, 503, 504)
        ambiguous = not job.dry_run and job.kind in PUBLISH_KINDS and exc.status_code >= 500
        status = "needs_verification" if ambiguous else "deferred" if retryable else "failed"
        retry_after = exc.headers.get("Retry-After", "")
        _record_outcome(
            session_factory,
            job,
            status=status,
            error=exc.detail,
            code=exc.code,
            retry_after=int(retry_after)
            if retry_after.isascii() and retry_after.isdecimal() and len(retry_after) <= 8
            else None,
        )
    except (OperationalError, httpx.TransportError):
        status = "deferred" if job.dry_run or job.kind in REPLAY_SAFE else "needs_verification"
        _record_outcome(
            session_factory,
            job,
            status=status,
            error="The database or provider connection was interrupted.",
            code="CONNECTION_INTERRUPTED",
        )
    except Exception as exc:
        logger.error("Automation job %s handler failed (%s)", job.id, type(exc).__name__)
        _record_outcome(
            session_factory,
            job,
            status="needs_verification" if job.kind in PUBLISH_KINDS else "failed",
            error="The automation handler failed. Review the worker log.",
            code="EXECUTION_FAILED",
        )
    finally:
        stop.set()
        heartbeat.join(timeout=1)
    return True


def prune_history(settings: Settings, session_factory: SessionFactory) -> int:
    cutoff = utc_now_naive() - timedelta(days=settings.automation_history_retention_days)
    with session_factory() as db:
        repo = AutomationRepository(db)
        repo.control(lock=True)
        pruned = repo.prune(cutoff)
        db.commit()
        return pruned
