from datetime import datetime, timedelta
from typing import Any
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.core.exceptions import ConflictError
from app.models.automation import AutomationJob
from app.routers.automation import automation_service
from app.schemas.automation import RuleSettings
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
    fake.run_all.return_value = 3
    fake.dispatch.return_value = 2
    monkeypatch.setitem(client.app.dependency_overrides, automation_service, lambda: fake)
    path = "/api/v1/automation/rules/daily_report/run"
    assert authenticated.post(path, json={"dry_run": True}).status_code == 403
    response = authenticated.post(path, json={"dry_run": True}, headers={"X-CSRF-Token": csrf})
    assert response.status_code == 200
    assert response.json() == {"queued": 3}
    fake.run_all.assert_called_once()
    path = "/api/v1/automation/run-due"
    assert authenticated.post(path).status_code == 403
    assert authenticated.post(path, headers={"X-CSRF-Token": csrf}).json() == {"queued": 2}
    assert anonymous.get("/api/v1/automation/rules").status_code == 401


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


def test_task_order_respects_transitive_prerequisites_and_independent_frequency() -> None:
    from app.models.automation import AutomationRule
    from app.services.automation_handlers import HANDLER_CATALOG
    from app.services.automation_plan import DEFAULT_ORDER, task_order

    assert set(DEFAULT_ORDER) == set(HANDLER_CATALOG)
    rules = [
        AutomationRule(kind="website_blog_prepare", priority=1),
        AutomationRule(kind="scan", priority=99),
        AutomationRule(kind="daily_report", priority=2),
        AutomationRule(kind="social_publish", priority=100),
    ]
    # Extraction and planned keywords are not due in this batch.
    assert [rule.kind for rule in task_order(rules)] == [
        "social_publish",
        "daily_report",
        "scan",
        "website_blog_prepare",
    ]


def test_deferred_prerequisites_do_not_consume_attempts_or_cross_websites() -> None:
    from app.services.automation import _wait_for_dependencies

    now = datetime(2026, 12, 16)
    job = AutomationJob(
        website_id=2,
        kind="keywords",
        status="queued",
        prerequisite_ids=[12],
        active_key="2:live:keywords",
        attempt_count=0,
    )
    waiting = AutomationJob(
        id=12, website_id=2, kind="scan", status="deferred", scheduled_at=now + timedelta(hours=1)
    )
    repo = Mock()
    repo.dependencies.return_value = [waiting]
    assert _wait_for_dependencies(repo, job, now)
    assert job.status == "deferred" and job.attempt_count == 0
    assert job.scheduled_at == waiting.scheduled_at
    waiting.status = "failed"
    assert _wait_for_dependencies(repo, job, now)
    assert job.status == "blocked" and job.active_key is None
    assert job.dependency_reason and "#12" in job.dependency_reason
    other = AutomationJob(website_id=3, kind="keywords", status="queued", prerequisite_ids=[])
    assert not _wait_for_dependencies(repo, other, now)


def test_shared_source_filter_and_provider_backoff(test_settings: Settings) -> None:
    from app.models.content_source import ContentSource
    from app.services.automation import _active_key
    from app.services.content_source import ContentSourceService

    service = ContentSourceService(Mock(), test_settings)
    now = datetime(2026, 12, 16)
    service.repo = Mock()
    sources = [
        ContentSource(id=i, source_url="https://example.test/games", source_type="sports_schedule")
        for i in range(1, 5)
    ]
    sources[2].retry_after_at = now + timedelta(minutes=1)
    service.repo.list_sources.return_value = sources
    service.repo.assignments.return_value = ({1: [2, 3], 2: [4], 3: [3], 4: []}, {})
    assert service.automation_sources([1, 2, 3], "sports_schedule_sync", now) == [(1, 2), (4, 1)]
    params = {"source_id": 1}
    live = _active_key("content_source_refresh", 2, False, params)
    assert _active_key("sports_schedule_sync", None, False, params) == live
    assert _active_key("content_source_refresh", 3, True, params) != live


def test_global_catalog_defaults_and_review_gates(test_settings: Settings) -> None:
    from app.services.automation_handlers import HANDLER_CATALOG

    settings = test_settings.model_copy(update={"automation_managed_schedules": True})
    service = AutomationService(settings, Mock())
    repo = Mock()
    service.repo = repo
    repo.control.return_value.paused = False
    repo.rules.return_value = []
    repo.latest_jobs.return_value = {}
    repo.last_runs.return_value = {}
    items = service.list_rules()
    rules = {item.kind: item for item in items}
    assert len(items) == len(rules) == len(HANDLER_CATALOG)
    assert all(not item.enabled for item in items)
    assert rules["website_blog_prepare"].frequency == "weekly"
    assert rules["social_publish"].approval_required
    assert rules["scan"].scope == "website"
    assert rules["daily_report"].scope == "global"
    assert rules["medium_targets"].scope == "medium"
    assert rules["content_source_refresh"].scope == "source"
    repo.rule.return_value = None
    with pytest.raises(ConflictError, match="Verify and approve"):
        service.update_rule("social_publish", RuleSettings(enabled=True), actor="test")
    with pytest.raises(ConflictError, match="enable"):
        service.run_all("scan", dry_run=False, actor="test")


def test_managed_social_publishing_rejects_wrong_site_and_changed_revision() -> None:
    from types import SimpleNamespace

    from app.services.publishing_service import PublishingService

    service = Mock()
    child = SimpleNamespace(
        id=1, website_id=3, status="queued", approved_revision_id=11, social_post_id=4
    )
    service.pub_repo.get_job_by_id.return_value = child
    with pytest.raises(ConflictError):
        PublishingService.execute_job(service, 1, automation_website_id=2)
    service.pub_repo.claim_job.assert_not_called()
    service.health_service.get_system_resources.return_value.guardian_status = "normal"
    service.pub_repo.count_processing_jobs.return_value = 0
    service.settings.publishing_max_concurrent_jobs = 1
    service.pub_repo.claim_job.return_value = child
    service.pub_repo.get_latest_published_for_post.return_value = None
    service.post_repo.get_by_id.return_value = SimpleNamespace(id=4, current_version=2)
    service.post_repo.get_revision_by_id.return_value = SimpleNamespace(
        social_post_id=4,
        version_number=1,
    )
    service._gather_preflight_context.return_value = {
        "weekly": False,
        "profile": Mock(),
        "platform": Mock(),
        "connection": Mock(),
    }
    PublishingService.execute_job(service, 1, automation_website_id=3)
    service._mark_job_failed.assert_called_once()
    assert "revision" in service._mark_job_failed.call_args.kwargs["message"]
    service._prepare_media_inputs.assert_not_called()


@pytest.mark.parametrize("kind", ["social_publish", "article_publish", "website_blog_publish"])
def test_dispatch_due_publications_enqueues_without_waiting_for_daily_rule(
    test_settings: Settings, kind: str,
) -> None:
    from app.models.automation import AutomationRule

    settings = test_settings.model_copy(update={"automation_managed_schedules": True})
    service = AutomationService(settings, Mock())
    repo = Mock()
    service.repo = repo

    # Fast lock-free path when no queued post is due yet.
    repo.due_publication_targets.return_value = []
    assert service.dispatch_due_publications() == 0
    repo.control.assert_not_called()

    # When a queued post hits its planned post date, enqueue its handler immediately
    # without disturbing the daily rule's next_run_at.
    tomorrow = datetime(2026, 12, 27, 1, 0)
    rule = AutomationRule(
        id=18,
        kind=kind,
        global_kind=kind,
        enabled=True,
        frequency="daily",
        time="09:00",
        priority=1,
        max_attempts=3,
        next_run_at=tomorrow,
        review_reason=None,
    )
    repo.due_publication_targets.return_value = [(kind, 2)]
    repo.control.return_value.paused = False
    repo.rule.return_value = rule
    repo.active_job.return_value = None
    repo.recent_publish_failure.return_value = False

    assert service.dispatch_due_publications() == 1
    repo.add_job.assert_called_once()
    enqueued_job = repo.add_job.call_args.args[0]
    assert enqueued_job.kind == kind
    assert enqueued_job.website_id == 2
    assert enqueued_job.parameters == {"due_only": True}
    assert rule.next_run_at == tomorrow
    repo.db.commit.assert_called_once()

    repo.add_job.reset_mock()
    repo.active_job.return_value = enqueued_job
    assert service.dispatch_due_publications() == 0
    repo.active_job.return_value = None
    rule.enabled = False
    assert service.dispatch_due_publications() == 0
    rule.enabled = True
    rule.review_reason = "Needs verification"
    assert service.dispatch_due_publications() == 0
    rule.review_reason = None
    repo.add_job.assert_not_called()

    # Cooldown prevents tight re-enqueue loops after a recent failure/skip.
    repo.add_job.reset_mock()
    repo.recent_publish_failure.return_value = True
    assert service.dispatch_due_publications() == 0
    repo.add_job.assert_not_called()

    # Emergency pause blocks due post dispatch.
    repo.recent_publish_failure.return_value = False
    repo.control.return_value.paused = True
    assert service.dispatch_due_publications() == 0
    repo.add_job.assert_not_called()


def test_due_poll_uses_mysql_schedules_and_retry_times_without_loading_content():
    from sqlalchemy.dialects import mysql

    from app.repositories.automation_repo import AutomationRepository

    db = Mock()
    db.execute.return_value.tuples.return_value = [("social_publish", 1), ("article_publish", 2)]
    now = datetime(2026, 12, 29, 3, 0)
    targets = AutomationRepository(db).due_publication_targets(
        now, stale_before=now - timedelta(minutes=10),
    )
    assert targets == [("social_publish", 1), ("article_publish", 2)]
    stmt = db.execute.call_args.args[0]
    sql = str(stmt.compile(dialect=mysql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "UNION ALL" in sql
    assert "publishing_jobs.next_retry_at" in sql
    assert "publishing_jobs.scheduled_at <=" in sql
    assert "article_publication_jobs.available_at <=" in sql
    assert "website_blog_publish" in sql and "website_cms" in sql
    assert "encrypted_credentials" not in sql and "body_html" not in sql
