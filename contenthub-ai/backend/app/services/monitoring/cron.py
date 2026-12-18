from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from app.config import Settings
from app.core.logging import get_logger
from app.schemas.cron import CronRun, CronStatus, CronTask

logger = get_logger("cron")
HISTORY_LIMIT = 30
LEGACY_MANAGED_TASKS = {
    "scans", "ai", "publishing", "indexing", "indexing-scheduler", "google-submissions",
}
TASKS = {
    "automation": ("Automation dispatcher", 1),
    "google-submissions": ("Website Google submission schedule", 1440),
    "scans": ("Website scans", 5),
    "ai": ("Pending AI jobs", 5),
    "publishing": ("Scheduled publishing", 1),
    "indexing": ("Daily indexing cron", 1440),
    "indexing-scheduler": ("Built-in indexing scheduler", 1440),
}


@dataclass
class CronOutcome:
    status: str = "succeeded"
    detail: str = "Command completed."

    def set(self, status: str, detail: str) -> None:
        self.status = status
        self.detail = detail


def _prune_old_runs(directory: Path) -> None:
    try:
        latest_work_found = False
        for index, (old, previous) in enumerate(_read_runs(directory)):
            keep_work = not latest_work_found and previous.status != "skipped"
            latest_work_found |= keep_work
            if index >= HISTORY_LIMIT and not keep_work:
                old.unlink(missing_ok=True)
    except (OSError, ValueError) as exc:
        logger.warning(
            "Could not prune cron history for %s (%s)", directory.name, type(exc).__name__
        )


def should_record_periodic_heartbeat(
    settings: Settings,
    task: str,
    *,
    now: datetime | None = None,
    max_age: timedelta = timedelta(hours=12),
) -> tuple[bool, str]:
    """Return whether a healthy idle scheduler check should persist a run record."""
    current = now or datetime.now(UTC)
    directory = settings.resolved_storage_root / "logs" / "cron-runs" / task
    latest_pair = next(_read_runs(directory), None)
    if latest_pair is None:
        return True, "initial"
    _path, latest = latest_pair
    if latest.status == "failed":
        return True, "recovery"
    if current - latest.started_at >= max_age:
        return True, "heartbeat"
    return False, "recent"


def record_completed_run(
    settings: Settings,
    task: str,
    started_at: datetime,
    outcome: CronOutcome,
) -> None:
    """Persist one already-completed cron run without running a wrapper callable."""
    directory = settings.resolved_storage_root / "logs" / "cron-runs" / task
    path = directory / f"{started_at.strftime('%Y%m%dT%H%M%S%f')}-{uuid4().hex}.json"
    run = CronRun(
        started_at=started_at,
        finished_at=datetime.now(UTC),
        status=outcome.status,
        detail=outcome.detail,
    )
    _write_run(path, run)
    _prune_old_runs(directory)
    logger.info(
        "Recorded cron run for %s: status=%s detail=%s",
        task,
        outcome.status,
        outcome.detail,
        extra={
            "structured_extra": {
                "task": task,
                "status": outcome.status,
                "detail": outcome.detail,
            }
        },
    )


def track_run(
    settings: Settings,
    task: str,
    command: Callable[[CronOutcome], int],
) -> int:
    started = datetime.now(UTC)
    directory = settings.resolved_storage_root / "logs" / "cron-runs" / task
    path = directory / f"{started.strftime('%Y%m%dT%H%M%S%f')}-{uuid4().hex}.json"
    run = CronRun(started_at=started, status="running", detail="Command started.")
    outcome = CronOutcome()
    _write_run(path, run)
    try:
        code = command(outcome)
        if code and outcome.status == "succeeded":
            outcome.set("failed", f"Command exited with code {code}. Check its server log.")
        return code
    except BaseException as exc:
        outcome.set("failed", f"Command interrupted by {type(exc).__name__}. Check its server log.")
        raise
    finally:
        run.finished_at = datetime.now(UTC)
        run.status = outcome.status
        run.detail = outcome.detail
        _write_run(path, run)
        _prune_old_runs(directory)
        logger.info(
            "Tracked cron run finished for %s: status=%s detail=%s",
            task,
            outcome.status,
            outcome.detail,
            extra={
                "structured_extra": {
                    "task": task,
                    "status": outcome.status,
                    "detail": outcome.detail,
                }
            },
        )


def _write_run(path: Path, run: CronRun) -> None:
    temporary = path.with_suffix(".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(run.model_dump_json(), encoding="utf-8")
        temporary.replace(path)
    except OSError as exc:
        logger.warning(
            "Could not save cron history for %s (%s)", path.parent.name, type(exc).__name__
        )
        with suppress(OSError):
            temporary.unlink(missing_ok=True)


def _read_runs(directory: Path) -> Iterator[tuple[Path, CronRun]]:
    try:
        paths = sorted(directory.iterdir(), reverse=True)
    except FileNotFoundError:
        return
    for path in paths:
        if path.suffix == ".json":
            with suppress(FileNotFoundError):
                yield path, CronRun.model_validate_json(path.read_bytes())


def get_cron_status(
    settings: Settings,
    *,
    scheduler_check: datetime | None,
    scheduler_running: bool,
    submission_scheduler_check: datetime | None = None,
    submission_scheduler_running: bool = False,
) -> CronStatus:
    now = datetime.now(UTC)
    tasks = []
    for task, (label, minutes) in TASKS.items():
        if task == "automation":
            minutes = settings.automation_dispatch_interval_minutes
        managed = settings.automation_managed_schedules and task in LEGACY_MANAGED_TASKS
        directory = settings.resolved_storage_root / "logs" / "cron-runs" / task
        try:
            runs = [run for _, run in _read_runs(directory)]
        except (OSError, ValueError):
            tasks.append(
                CronTask(id=task, label=label, interval_minutes=minutes, status="unavailable")
            )
            continue
        latest = next((run for run in runs if run.status != "skipped"), None)
        status = latest.status if latest else ("skipped" if runs else "unobserved")
        missed_trigger = runs and now - runs[0].started_at > timedelta(minutes=minutes * 2)
        stalled_run = (
            latest and latest.status == "running" and now - latest.started_at > timedelta(hours=1)
        )
        if stalled_run or (missed_trigger and status != "running"):
            status = "overdue"
        if managed:
            status = "disabled"
        tasks.append(
            CronTask(
                id=task,
                label=label,
                interval_minutes=minutes,
                status=status,
                last_triggered_at=runs[0].started_at if runs else None,
                runs=runs[:HISTORY_LIMIT],
            )
        )

    scheduler_status = "inactive"
    if not settings.indexing_daily_schedule_enabled or settings.automation_managed_schedules:
        scheduler_status = "disabled"
    elif scheduler_running:
        scheduler_status = "running"
    elif scheduler_check and now - scheduler_check <= timedelta(seconds=90):
        scheduler_status = "active"

    sub_poll = int(settings.google_submission_scheduler_poll_seconds)
    sub_status = "inactive"
    if sub_poll <= 0 or settings.automation_managed_schedules:
        sub_status = "disabled"
    elif submission_scheduler_running:
        sub_status = "running"
    elif submission_scheduler_check and now - submission_scheduler_check <= timedelta(
        seconds=max(90, sub_poll * 2)
    ):
        sub_status = "active"

    return CronStatus(
        timezone=settings.app_timezone,
        indexing_time=f"{settings.indexing_daily_run_hour:02d}:{settings.indexing_daily_run_minute:02d}",
        scheduler_status=scheduler_status,
        scheduler_last_checked_at=scheduler_check,
        google_submission_scheduler_status=sub_status,
        google_submission_scheduler_last_checked_at=submission_scheduler_check,
        google_submission_poll_seconds=sub_poll,
        checked_at=now,
        tasks=tasks,
    )
