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
from app.services.automation_handlers import HANDLER_CATALOG, HandlerError, HandlerRegistry
from app.services.automation_plan import (
    DEFAULT_ORDER,
    GLOBAL_KINDS,
    MEDIUM_KINDS,
    PUBLISH_KINDS,
    SOURCE_KINDS,
    prerequisites,
    task_order,
)
from app.services.content_source import ContentSourceService
from app.services.monitoring.health_service import HealthService
from app.services.monitoring.resource_slots import occupied_slots

logger = get_logger("automation")
SessionFactory = Callable[[], Session]
AI_KINDS = {
    "social_drafts",
    "article_generate",
    "website_blog_prepare",
    "planned_keywords_generate",
    "weekly_plan",
    "monthly_plan",
    "keywords",
    "random_prepare",
    "medium_editorial_plan",
}
REVIEW_KINDS = {"social_publish", "weekly_plan", "monthly_plan", "medium_editorial_plan"}
REPLAY_SAFE = {
    "scan",
    "keywords",
    "approval_prep",
    "index_recheck",
    "daily_report",
    "weekly_plan",
    "monthly_plan",
    "maintenance",
    "resource_guardian",
    "content_source_refresh",
    "sports_schedule_sync",
    "backlink_prepare",
    "random_prepare",
    "medium_targets",
    "medium_editorial_plan",
    "manual_task_creation",
    "backlink_detect",
    "backlink_verify",
    "backlink_live_check",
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
    kind: str, website_id: int | None, dry_run: bool, parameters: dict[str, Any] | None = None
) -> str:
    mode = "dry" if dry_run else "live"
    params = parameters or {}
    if kind == "weekly_plan" and params.get("weekly_plan_id"):
        digest = hashlib.sha256(str(params["batch_key"]).encode()).hexdigest()
        return f"week:{digest}"
    if kind in SOURCE_KINDS and params.get("source_id"):
        return f"source:{mode}:{params['source_id']}"
    if kind in MEDIUM_KINDS and params.get("medium_id"):
        return f"medium:{mode}:{kind}:{params['medium_id']}"
    return f"{website_id or 'global'}:{mode}:{kind}"


def _resource_key(job: AutomationJob) -> str:
    # The normal lane serializes even unrelated tasks across processes. A
    # dedicated publishing lock keeps long scans out of the publication path.
    if job.dry_run:
        assert job.active_key
        return job.active_key
    return "publishing" if job.kind in PUBLISH_KINDS else "automation"


def _rule_settings(rule: AutomationRule | None, timezone: str, kind: str) -> RuleSettings:
    if rule:
        return RuleSettings.model_validate(rule, from_attributes=True)
    defaults = RuleSettings(timezone=timezone, priority=DEFAULT_ORDER[kind])
    if kind in PUBLISH_KINDS:
        defaults.frequency, defaults.interval_minutes = "interval", 5
    elif kind in {"weekly_plan", "website_blog_prepare", "medium_editorial_plan"}:
        defaults.frequency, defaults.weekdays = "weekly", [0]
    elif kind == "monthly_plan":
        defaults.frequency = "monthly"
    return defaults


def _scope(kind: str) -> str:
    if kind in GLOBAL_KINDS:
        return "global"
    if kind in SOURCE_KINDS:
        return "source"
    return "medium" if kind in MEDIUM_KINDS else "website"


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

    def _readiness(self, kind: str) -> Readiness:
        reason = HANDLER_CATALOG[kind].blocked_reason
        if not self.settings.automation_managed_schedules:
            reason = "Managed automation is disabled in settings."
        return Readiness(ready=not reason, reason=reason)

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

    def list_rules(self) -> list[RuleResponse]:
        control = self.repo.control()
        rules = {row.kind: row for row in self.repo.rules()}
        latest = self.repo.latest_jobs()
        executions = self.repo.last_runs()
        items = []
        for kind, definition in HANDLER_CATALOG.items():
            rule, job = rules.get(kind), latest.get(kind)
            config = _rule_settings(rule, self.settings.app_timezone, kind)
            readiness = self._readiness(kind)
            status = "idle"
            if rule and rule.review_reason:
                status = "blocked"
            elif job and job.status in ACTIVE:
                status = "paused" if job.error_code == "OPERATOR_PAUSE" else job.status
            elif not readiness.ready:
                status = "blocked"
            elif not config.enabled:
                status = "disabled"
            elif control.paused:
                status = "paused"
            elif job:
                status = job.status
            items.append(
                RuleResponse(
                    **config.model_dump(),
                    id=rule.id if rule else None,
                    kind=kind,
                    scope=_scope(kind),
                    review_reason=rule.review_reason if rule else None,
                    approval_required=kind in REVIEW_KINDS and not config.enabled,
                    label=definition.label,
                    readiness=readiness,
                    status=status,
                    next_run_at=ensure_utc(rule.next_run_at) if rule else None,
                    last_run_at=ensure_utc(executions.get(kind)),
                    last_result=job.result if job else None,
                )
            )
        return sorted(items, key=lambda item: (item.priority, DEFAULT_ORDER[item.kind], item.kind))

    def _ensure_rule(self, kind: str) -> AutomationRule:
        rule = self.repo.rule(kind)
        if not rule:
            config = _rule_settings(None, self.settings.app_timezone, kind)
            rule = AutomationRule(global_kind=kind, kind=kind, **config.model_dump())
            self.repo.add_rule(rule)
        return rule

    def update_rule(
        self, kind: str, data: RuleSettings, *, actor: str, approve_integration: bool = False
    ) -> RuleResponse:
        self._validate_kind(kind)
        self.repo.control(lock=True)
        if data.enabled and not (readiness := self._readiness(kind)).ready:
            raise ConflictError(readiness.reason or "Automation dependencies are unavailable.")
        rule = self._ensure_rule(kind)
        if data.enabled and not rule.enabled and kind in REVIEW_KINDS and not approve_integration:
            raise ConflictError("Verify and approve this integration before enabling it.")
        now = utc_now_naive()
        changed = any(
            getattr(rule, field) != getattr(data, field)
            for field in (
                "frequency",
                "timezone",
                "time",
                "weekdays",
                "day_of_month",
                "interval_minutes",
            )
        )
        for name, value in data.model_dump().items():
            setattr(rule, name, value)
        rule.review_reason = None
        if not data.enabled:
            rule.next_run_at = None
        elif not rule.next_run_at or changed:
            rule.next_run_at = next_schedule(data, now)
        self.repo.event(
            None,
            "configured",
            created_at=now,
            actor=actor,
            detail=f"Updated global {kind} automation.",
        )
        self.repo.db.commit()
        return next(row for row in self.list_rules() if row.kind == kind)

    def _enqueue(
        self,
        rule: AutomationRule,
        website_id: int | None,
        now: datetime,
        *,
        parameters: dict[str, Any] | None = None,
        due: datetime | None = None,
        dry_run: bool = False,
        actor: str | None = None,
        domain_action: bool = False,
    ) -> AutomationJob | None:
        key = _active_key(rule.kind, website_id, dry_run, parameters)
        if self.repo.active_job(key):
            return None
        parents = []
        if (website_id and not dry_run and not (parameters or {}).get("weekly_plan_id")
                and (required := prerequisites(rule.kind))):
            parents = self.repo.prerequisite_jobs(website_id, required)
        stamp = due.isoformat(timespec="seconds") if due else str(uuid4())
        slot = f"{rule.id}:{stamp}:{key}"
        if due and self.repo.slot_exists(slot):
            return None
        job = AutomationJob(
            rule_id=rule.id,
            website_id=website_id,
            kind=rule.kind,
            status="scheduled" if due else "queued",
            trigger="schedule" if due else "manual" if domain_action else "run_now",
            idempotency_key=slot,
            active_key=key,
            priority=rule.priority,
            max_attempts=rule.max_attempts,
            scheduled_at=now.replace(microsecond=0),
            dry_run=dry_run,
            parameters=parameters,
            prerequisite_ids=[p.id for p in parents],
        )
        self.repo.add_job(job)
        self.repo.event(job, job.status, created_at=now, actor=actor)
        return job

    def _targets(
        self, kind: str, sites: list[int], now: datetime, *, scheduled: bool
    ) -> Iterator[tuple[int | None, dict[str, Any] | None]]:
        if kind in GLOBAL_KINDS:
            yield None, None
        elif kind in SOURCE_KINDS:
            service = ContentSourceService(self.repo.db, self.settings)
            for source_id, owner in service.automation_sources(sites, kind, now):
                yield None, {"source_id": source_id, "owner_id": owner}
        elif kind in MEDIUM_KINDS:
            for medium_id, owners in self.registry.medium_owners(kind).items():
                yield None, {"medium_id": medium_id, "owner_ids": owners}
        else:
            for site_id in sites:
                if (
                    scheduled
                    and kind == "website_blog_publish"
                    and not (
                        SQLAlchemyEditorialRepository(self.repo.db).list_due_publication_jobs(
                            limit=1,
                            website_blog_id=site_id,
                            stale_before=now
                            - timedelta(minutes=self.settings.publishing_stale_timeout_minutes),
                        )
                    )
                ):
                    continue
                if (
                    scheduled
                    and kind == "social_publish"
                    and not self.repo.social_due(site_id, now)
                ):
                    continue
                yield site_id, None

    def _prepare(
        self,
        rules: list[AutomationRule],
        now: datetime,
        *,
        scheduled: bool,
        dry_run: bool = False,
        actor: str | None = None,
    ) -> int:
        sites = self.repo.active_sites()
        count = 0
        seen_sources: set[int] = set()
        for rule in task_order(rules):
            due = rule.next_run_at if scheduled else None
            if scheduled:
                rule.next_run_at = next_schedule(rule, now)
            for site_id, params in self._targets(rule.kind, sites, now, scheduled=scheduled):
                if params and (source_id := params.get("source_id")):
                    if source_id in seen_sources:
                        continue
                    seen_sources.add(source_id)
                if self._enqueue(
                    rule, site_id, now, parameters=params, due=due, actor=actor, dry_run=dry_run
                ):
                    count += 1
        return count

    def _due_publication_targets(self, now: datetime) -> list[tuple[str, int]]:
        return self.repo.due_publication_targets(
            now,
            stale_before=now - timedelta(minutes=self.settings.publishing_stale_timeout_minutes),
        )

    def _enqueue_due_publications(
        self, now: datetime, targets: list[tuple[str, int]], *, actor: str | None
    ) -> int:
        rules = {kind: self.repo.rule(kind) for kind in {kind for kind, _ in targets}}
        cooldown_since = now - timedelta(seconds=60)
        count = 0
        for kind, site_id in targets:
            rule = rules[kind]
            if rule is None or not rule.enabled or rule.review_reason:
                continue
            if self.repo.recent_publish_failure(kind, site_id, cooldown_since):
                continue
            if self._enqueue(
                rule, site_id, now, actor=actor or "schedule:due-publication",
                domain_action=True, parameters={"due_only": True},
            ):
                count += 1
        return count

    def dispatch_due_publications(self) -> int:
        if not self.settings.automation_managed_schedules:
            return 0
        targets = self._due_publication_targets(utc_now_naive())
        if not targets:
            return 0
        control = self.repo.control(lock=True)
        if control.paused:
            self.repo.db.rollback()
            return 0
        count = self._enqueue_due_publications(utc_now_naive(), targets, actor=None)
        if count:
            self.repo.db.commit()
        else:
            self.repo.db.rollback()
        return count

    def dispatch(self, *, actor: str | None = None, maintenance_only: bool = False) -> int:
        if not self.settings.automation_managed_schedules:
            return 0
        control = self.repo.control(lock=True)
        now = utc_now_naive()
        if not maintenance_only:
            control.scheduler_checked_at = now
        count = 0
        if not control.paused:
            rules = self.repo.due_rules(now)
            if maintenance_only:
                rules = [rule for rule in rules if rule.kind == "maintenance"]
            if self.repo.outstanding(PUBLISH_KINDS):
                # Leave the next normal batch due until the current one drains.
                rules = [rule for rule in rules if rule.kind in PUBLISH_KINDS]
            if rules:
                count = self._prepare(rules, now, scheduled=True, actor=actor)
            if not maintenance_only:
                count += self._enqueue_due_publications(
                    now, self._due_publication_targets(now), actor=actor
                )
        self.repo.db.commit()
        return count

    def _manual_rule(self, kind: str, dry_run: bool) -> AutomationRule:
        self._validate_kind(kind)
        if not self.settings.automation_managed_schedules:
            raise ConflictError("Managed automation is disabled in settings.")
        if self.repo.control(lock=True).paused and not dry_run:
            raise ConflictError("Resume automation before requesting a live run.")
        rule = self._ensure_rule(kind)
        if kind in PUBLISH_KINDS and not dry_run and not rule.enabled:
            raise ConflictError("Enable the verified publishing rule before a live run.")
        return rule

    def run_all(self, kind: str, *, dry_run: bool, actor: str) -> int:
        rule = self._manual_rule(kind, dry_run)
        if not dry_run and (rule.review_reason or not rule.enabled):
            raise ConflictError("Review and enable this rule before requesting a live run.")
        now = utc_now_naive()
        if not dry_run and kind not in PUBLISH_KINDS and self.repo.outstanding(PUBLISH_KINDS):
            self.repo.db.commit()
            return 0
        count = self._prepare([rule], now, scheduled=False, dry_run=dry_run, actor=actor)
        if not dry_run and rule.next_run_at and rule.next_run_at <= now:
            rule.next_run_at = next_schedule(rule, now)
        self.repo.db.commit()
        return count

    def run_now(
        self,
        website_id: int,
        kind: str,
        *,
        dry_run: bool,
        actor: str,
        parameters: dict[str, Any] | None = None,
    ) -> AutomationJob:
        """Internal entry point for an explicit domain action (source or selected week)."""
        rule = self._manual_rule(kind, dry_run)
        self._validate_site(website_id)
        key = _active_key(kind, website_id, dry_run, parameters)
        job = self.repo.active_job(key)
        if (
            job
            and parameters
            and (job.parameters or {}).get("week_start") != parameters.get("week_start")
        ):
            raise ConflictError("Wait for the active blog preparation week to finish.")
        if not job:
            job = self._enqueue(
                rule,
                website_id,
                utc_now_naive(),
                parameters=parameters,
                domain_action=True,
                dry_run=dry_run,
                actor=actor,
            )
        assert job is not None
        self.repo.db.commit()
        return job

    def weekly_batch(self, rule: AutomationRule, site_id: int | None,
                     params: dict[str, Any], actor: str) -> AutomationJob:
        """Enqueue in the caller's reservation transaction under the global control lock."""
        job = self._enqueue(rule, site_id, utc_now_naive(), parameters=params,
                            actor=actor, domain_action=True)
        if job is None:
            raise ConflictError("Weekly batch already running.")
        return job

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
            if (job.website_id and not (job.parameters or {}).get("weekly_plan_id")
                    and prerequisites(job.kind)):
                parents = self.repo.prerequisite_jobs(job.website_id, prerequisites(job.kind))
                job.prerequisite_ids = [p.id for p in parents]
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
    with session_factory() as db:
        return AutomationService(settings, db).dispatch()


def dispatch_due_publications(
    settings: Settings, session_factory: SessionFactory
) -> int:
    if not settings.automation_managed_schedules:
        return 0
    with session_factory() as db:
        return AutomationService(settings, db).dispatch_due_publications()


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
    if result is not None:
        job.result = _safe_value(result)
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
    if job.kind == "resource_guardian":
        return None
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


def _wait_for_dependencies(repo: AutomationRepository, job: AutomationJob, now: datetime) -> bool:
    if not job.prerequisite_ids:
        return False
    parents = repo.dependencies(job.prerequisite_ids)
    if len(parents) != len(job.prerequisite_ids):
        _finish(
            repo, job, "blocked", now, error="Missing prerequisite history.", code="PREREQUISITE"
        )
        return True
    waiting = None
    for parent in parents:
        if parent.status == "completed":
            continue
        if parent.status in (*CLAIMABLE, "pending", "running"):
            waiting = parent
            continue
        _finish(
            repo,
            job,
            "blocked",
            now,
            code="PREREQUISITE",
            error=f"Prerequisite {parent.kind} #{parent.id} was {parent.status}.",
        )
        return True
    if waiting:
        _finish(
            repo,
            job,
            "deferred",
            now,
            code="PREREQUISITE",
            error=f"Waiting for {waiting.kind} #{waiting.id}.",
            recheck_at=max(now + timedelta(seconds=30), waiting.scheduled_at),
        )
        return True
    return False


def _claim(
    settings: Settings,
    session_factory: SessionFactory,
    worker_id: str,
    publish_only: bool | None = None,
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
        normal_busy = repo.outstanding(PUBLISH_KINDS, running_only=True)
        publish_busy = repo.running_count(PUBLISH_KINDS) > 0
        if (
            (normal_busy and publish_only is False)
            or (publish_busy and publish_only is True)
            or (normal_busy and publish_busy)
        ):
            db.commit()
            return None
        if normal_busy:
            publish_only = True
        elif publish_busy:
            publish_only = False
        for job in repo.queued_jobs(
            now, dry_only=control.paused, publishing=PUBLISH_KINDS, publish_only=publish_only
        ):
            if not job.dry_run:
                rule = repo.rule_by_id(job.rule_id)
                if (job.trigger in {"schedule", "run_now"} or job.kind in PUBLISH_KINDS) and (
                    not rule or not rule.enabled
                ):
                    _finish(
                        repo,
                        job,
                        "blocked",
                        now,
                        error="This automation rule is disabled.",
                        code="DEPENDENCY_BLOCKED",
                    )
                    continue
                if _wait_for_dependencies(repo, job, now):
                    continue
                try:
                    readiness = registry.job_readiness(job)
                except (AppError, ValueError, KeyError, TypeError) as exc:
                    logger.warning(
                        "Readiness check failed for job %s (%s)", job.id, type(exc).__name__
                    )
                    _finish(
                        repo,
                        job,
                        "failed",
                        now,
                        error="Check this task’s target settings.",
                        code="READINESS_FAILED",
                    )
                    continue
                if not readiness["ready"]:
                    reason = readiness.get("reason") or "Automation dependencies are unavailable."
                    blocked = (
                        job.kind not in HANDLER_CATALOG or HANDLER_CATALOG[job.kind].blocked_reason
                    )
                    _finish(
                        repo,
                        job,
                        "blocked" if blocked else "skipped",
                        now,
                        error=reason,
                        code="DEPENDENCY_BLOCKED" if blocked else "INELIGIBLE",
                    )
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
        if (
            current
            and not job.dry_run
            and (job.trigger in {"schedule", "run_now"} or job.kind in PUBLISH_KINDS)
        ):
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


def run_worker_once(
    settings: Settings,
    session_factory: SessionFactory,
    worker_id: str,
    *,
    publish_only: bool | None = None,
) -> bool:
    if not settings.automation_managed_schedules:
        return False
    job = _claim(settings, session_factory, worker_id, publish_only)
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
                    result = registry.preview(job)
                    db.rollback()
                else:
                    result = registry.execute_job(job)
                    db.commit()
            status = "completed"
            error = None
            if not job.dry_run and not result.get("succeeded"):
                if result.get("failed"):
                    status, error = "failed", result.get("summary")
                elif result.get("skip_reason") or (
                    result.get("skipped") and not result.get("processed")
                ):
                    status, error = "skipped", result.get("skip_reason") or result.get("summary")
            _record_outcome(session_factory, job, status=status, result=result, error=error)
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


def dispatch_maintenance(settings: Settings, session_factory: SessionFactory) -> int:
    """Compatibility for old prune cron entries. Respect the global rule and pause."""
    with session_factory() as db:
        return AutomationService(settings, db).dispatch(maintenance_only=True)
