from datetime import UTC, datetime, timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.schemas.cron import CronRun
from app.services.monitoring.cron import CronOutcome, track_run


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
