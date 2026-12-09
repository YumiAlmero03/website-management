import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.core.logging import configure_logging, get_logger
from app.schemas.cron import CronRun
from app.services.monitoring.cron import (
    CronOutcome,
    record_completed_run,
    should_record_periodic_heartbeat,
    track_run,
)


def test_cron_history_requires_admin_and_reports_job_errors(
    app: FastAPI,
    auth_client: tuple[TestClient, str],
    test_settings: Settings,
) -> None:
    with TestClient(app) as anonymous:
        assert anonymous.get("/api/v1/cron").status_code == 401
        assert anonymous.get("/api/v1/health").status_code == 200

    def failed_job(outcome: CronOutcome) -> int:
        outcome.set("failed", "1 scan failed. See website scan history.")
        return 0

    def overlapping_job(outcome: CronOutcome) -> int:
        outcome.set("skipped", "Another run already holds the scheduler lock.")
        return 0

    assert track_run(test_settings, "scans", failed_job) == 0
    track_run(test_settings, "scans", overlapping_job)
    with auth_client[0] as client:
        response = client.get("/api/v1/cron")
    assert response.status_code == 200
    data = response.json()
    assert data["scheduler_status"] == "active"
    tasks = {task["id"]: task for task in data["tasks"]}
    assert tasks["scans"]["status"] == "failed"
    assert [run["status"] for run in tasks["scans"]["runs"]] == ["skipped", "failed"]
    assert tasks["ai"]["status"] == "unobserved"


def test_cron_reports_old_runs_as_overdue(
    auth_client: tuple[TestClient, str],
    test_settings: Settings,
) -> None:
    old = datetime.now(UTC) - timedelta(minutes=20)
    directory = test_settings.resolved_storage_root / "logs" / "cron-runs" / "scans"
    directory.mkdir(parents=True)
    run = CronRun(started_at=old, finished_at=old, status="succeeded", detail="Command completed.")
    (directory / "old.json").write_text(run.model_dump_json(), encoding="utf-8")
    response = auth_client[0].get("/api/v1/cron")
    assert response.status_code == 200
    assert (
        next(task for task in response.json()["tasks"] if task["id"] == "scans")["status"]
        == "overdue"
    )
    assert "google_submission_scheduler_status" in response.json()
    assert any(task["id"] == "google-submissions" for task in response.json()["tasks"])


def test_google_submission_heartbeat_recovers_stale_failure_and_avoids_spam(
    test_settings: Settings,
) -> None:
    now = datetime.now(UTC)

    # 1. No runs yet -> initial heartbeat
    assert should_record_periodic_heartbeat(
        test_settings, "google-submissions", now=now
    ) == (True, "initial")

    # 2. Failed run recorded -> next healthy check triggers immediate recovery
    failed_outcome = CronOutcome(status="failed", detail="MySQL operation failed.")
    record_completed_run(
        test_settings,
        "google-submissions",
        now - timedelta(minutes=2),
        failed_outcome,
    )
    assert should_record_periodic_heartbeat(
        test_settings, "google-submissions", now=now
    ) == (True, "recovery")

    # 3. After recording recovery, subsequent recent polls stay quiet (no disk spam)
    recovered = CronOutcome(
        status="succeeded",
        detail="Checked daily schedules: no active websites have Daily Auto-Submit enabled.",
    )
    record_completed_run(test_settings, "google-submissions", now, recovered)
    assert should_record_periodic_heartbeat(
        test_settings,
        "google-submissions",
        now=now + timedelta(minutes=5),
    ) == (False, "recent")

    # 4. After 12h+, a periodic healthy heartbeat is recorded so task never goes overdue
    assert should_record_periodic_heartbeat(
        test_settings,
        "google-submissions",
        now=now + timedelta(hours=13),
    ) == (True, "heartbeat")


def test_configure_logging_writes_redacted_json_to_file(tmp_path: Path) -> None:
    log_path = tmp_path / "app.log"
    root = logging.getLogger("contenthub")
    original_handlers = list(root.handlers)
    try:
        configure_logging(debug=False, log_file=log_path)
        log = get_logger("test_google_sched")
        log.info(
            "Scheduler check complete token=supersecret123",
            extra={"structured_extra": {"website_id": 1, "api_key": "secret-val"}},
        )
        for handler in root.handlers:
            handler.flush()
        lines = [line for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        assert len(lines) >= 1
        entry = json.loads(lines[-1])
        assert "supersecret123" not in entry["message"]
        assert "[REDACTED]" in entry["message"]
        assert entry["context"]["website_id"] == 1
        assert entry["context"]["api_key"] == "[REDACTED]"
    finally:
        for handler in list(root.handlers):
            if handler not in original_handlers:
                root.removeHandler(handler)
                handler.close()
