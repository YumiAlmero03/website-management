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
LEGACY_MANAGED_TASKS = {"scans", "ai", "publishing", "indexing", "indexing-scheduler"}
TASKS = {
    "automation": ("Automation dispatcher", 1),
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
        try:
            latest_work_found = False
            for index, (old, previous) in enumerate(_read_runs(directory)):
                keep_work = not latest_work_found and previous.status != "skipped"
                latest_work_found |= keep_work
                if index >= HISTORY_LIMIT and not keep_work:
                    old.unlink(missing_ok=True)
        except (OSError, ValueError) as exc:
            logger.warning("Could not prune cron history for %s (%s)", task, type(exc).__name__)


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
    return CronStatus(
        timezone=settings.app_timezone,
        indexing_time=f"{settings.indexing_daily_run_hour:02d}:{settings.indexing_daily_run_minute:02d}",
        scheduler_status=scheduler_status,
        scheduler_last_checked_at=scheduler_check,
        checked_at=now,
        tasks=tasks,
    )
