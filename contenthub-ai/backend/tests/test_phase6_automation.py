from datetime import datetime, timedelta
from typing import Any
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.core.exceptions import ConflictError
from app.models.automation import AutomationJob
from app.routers.automation import automation_service
from app.schemas.automation import JobResponse, RuleSettings
from app.services.automation import (
    AutomationService,
    _recover,
    _resource_key,
    _retry_delay,
    _safe_value,
    next_schedule,
)
from app.services.automation_handlers import HandlerRegistry
from app.services.daily_activity import build_daily_activity


@pytest.mark.parametrize(
    ("schedule", "expected"),
    [
        ({"frequency": "hourly", "time": "00:30"}, datetime(2026, 12, 2, 9, 30)),
        ({"frequency": "daily", "time": "17:00"}, datetime(2026, 12, 3, 9)),
        ({"frequency": "weekly", "weekdays": [0]}, datetime(2026, 12, 7, 1)),
        ({"frequency": "monthly", "day_of_month": 1}, datetime(2027, 1, 1, 1)),
        ({"frequency": "interval", "interval_minutes": 15}, datetime(2026, 12, 2, 9, 25)),
        ({"frequency": "specific_days", "weekdays": [3, 5]}, datetime(2026, 12, 3, 1)),
    ],
)
def test_scheduler_calculates_first_future_occurrence(
    schedule: dict[str, Any],
    expected: datetime,
) -> None:
    assert next_schedule(RuleSettings(**schedule), datetime(2026, 12, 2, 9, 10)) == expected


def test_automation_rule_notes_are_trimmed_and_length_limited() -> None:
    assert RuleSettings(notes="  Checks my website for new pages.  ").notes == (
        "Checks my website for new pages."
    )
    assert RuleSettings(notes=None).notes == ""
    with pytest.raises(ValueError):
        RuleSettings(notes="x" * 2001)


def test_interrupted_jobs_defer_or_require_verification() -> None:
    now = datetime(2026, 12, 2)
    jobs = [
        AutomationJob(kind="scan", status="running", attempt_count=1, max_attempts=3),
        AutomationJob(kind="social_publish", status="running", attempt_count=1, max_attempts=3),
        AutomationJob(kind="scan", status="running", attempt_count=3, max_attempts=3),
    ]
    repo = Mock()
    repo.expired.return_value = jobs
    _recover(repo, now)
    assert [job.status for job in jobs] == ["deferred", "needs_verification", "failed"]
    assert jobs[0].scheduled_at == now + timedelta(seconds=30)
    assert _retry_delay(2, 900) == timedelta(seconds=900)
    assert _retry_delay(10) == timedelta(hours=1)


def test_automation_resource_locks_separate_dry_runs_and_share_index_budget() -> None:
    dry = AutomationJob(kind="index_recheck", website_id=1, dry_run=True, active_key="1:dry")
    live = AutomationJob(kind="index_recheck", website_id=1, dry_run=False)
    other = AutomationJob(kind="index_recheck", website_id=2, dry_run=False)
    assert _resource_key(dry) == "1:dry"
    assert _resource_key(live) == _resource_key(other)


def test_blocked_handler_preview_is_local_and_redacts_credentials(test_settings: Settings) -> None:
    db = Mock()
    registry = HandlerRegistry(test_settings, db)
    result = registry.dry_run("backlink", 1)
    assert result["dependency"]["ready"] is False
    assert result["api_calls"] == 0
    assert db.mock_calls == []
    value = _safe_value({"secret": "sensitive", "activity": {"gemini_input_tokens": 45}})
    assert value == {"secret": "[REDACTED]", "activity": {"gemini_input_tokens": 45}}


def test_disabled_engine_blocks_new_dry_runs(test_settings: Settings) -> None:
    settings = test_settings.model_copy(update={"automation_managed_schedules": False})
    db = Mock()
    service = AutomationService(settings, db)
    with pytest.raises(ConflictError, match="Managed automation is disabled"):
        service.run_now(1, "daily_report", dry_run=True, actor="admin:1")
    assert not db.mock_calls


def test_automation_actions_require_auth_and_csrf(
    client: TestClient,
    auth_client: tuple[TestClient, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    authenticated, csrf = auth_client
    anonymous = TestClient(client.app)
    assert anonymous.get("/api/v1/automation/settings").status_code == 401
    fake = Mock()
    fake.run_now.return_value = JobResponse(
        id=1,
        website_id=1,
        kind="daily_report",
        status="queued",
        progress=0,
        priority=50,
        attempt_count=0,
        max_attempts=3,
        scheduled_at=datetime(2026, 12, 2),
        created_at=datetime(2026, 12, 2),
        updated_at=datetime(2026, 12, 2),
        started_at=None,
        finished_at=None,
        worker_id=None,
        heartbeat_at=None,
        lease_expires_at=None,
        dry_run=True,
        trigger="manual",
        result=None,
        error=None,
        error_code=None,
        dependency_reason=None,
    )
    monkeypatch.setitem(client.app.dependency_overrides, automation_service, lambda: fake)
    path = "/api/v1/automation/websites/1/rules/daily_report/run"
    assert authenticated.post(path, json={"dry_run": True}).status_code == 403
    response = authenticated.post(path, json={"dry_run": True}, headers={"X-CSRF-Token": csrf})
    assert response.status_code == 200
    assert response.json()["dry_run"] is True
    fake.run_now.assert_called_once()


def test_daily_metrics_use_local_midnight_and_website_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    names = set(build_daily_activity.__annotations__)  # The result itself is checked below.
    assert "website_id" in names
    counts = Mock(
        return_value={
            key: 0
            for key in (
                "websites_scanned",
                "new_content",
                "updated_content",
                "keywords_extracted",
                "pending_content_approvals",
                "social_drafts_generated",
                "pending_social_approvals",
                "published_posts",
                "urls_inspected",
                "newly_indexed_urls",
                "backlinks_verified",
                "failed_tasks",
                "deferred_tasks",
                "blocked_dependencies",
                "gemini_requests",
                "gemini_input_tokens",
                "gemini_output_tokens",
                "resource_guardian_events",
            )
        }
    )
    db = Mock()
    monkeypatch.setattr("app.services.daily_activity.get_daily_counts", counts)
    now = datetime.fromisoformat("2026-12-01T19:00:00+00:00")
    summary = build_daily_activity(db, timezone="Asia/Manila", website_id=2, now=now)
    assert summary.date.isoformat() == "2026-12-02"
    counts.assert_called_once_with(
        db,
        start=datetime(2026, 12, 1, 16),
        end=datetime(2026, 12, 2, 16),
        website_id=2,
        category_id=None,
    )
