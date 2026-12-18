from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import delete, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.config import BACKEND_ROOT, Settings
from app.core.exceptions import ConflictError
from app.database import create_mysql_engine
from app.models.automation import AutomationControl, AutomationEvent, AutomationJob, AutomationRule
from app.models.base import utc_now_naive
from app.models.website import Website
from app.schemas.automation import RuleSettings
from app.services.automation import AutomationService, dispatch_once, run_worker_once
from app.services.daily_activity import build_daily_activity
from tests.test_mysql_live import _get_isolated_test_url


@pytest.fixture(scope="module")
def phase6_mysql():
    settings, test_url = _get_isolated_test_url()
    url = make_url(test_url)
    assert url.database != settings.db_name
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", test_url.replace("%", "%%"))
    command.upgrade(config, "head")
    engine = create_mysql_engine(settings=settings, url_override=test_url)
    sessions = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    settings = settings.model_copy(
        update={"automation_managed_schedules": True, "db_name": url.database}
    )
    try:
        yield settings, sessions
    finally:
        engine.dispose()


@pytest.mark.mysql
def test_automation_persists_deduplicates_and_dispatches_after_pause(
    monkeypatch: pytest.MonkeyPatch,
    phase6_mysql: tuple[Settings, sessionmaker],
) -> None:
    settings, sessions = phase6_mysql
    sample = SimpleNamespace(
        guardian_status="normal",
        guardian_reasons=[],
        thresholds=SimpleNamespace(
            max_concurrent_generation=1, max_concurrent_browsers=1, recheck_interval_minutes=5
        ),
    )
    monkeypatch.setattr(
        "app.services.automation.HealthService.get_system_resources",
        lambda *_args, **_kw: sample,
    )
    name = f"phase6-test-{uuid4().hex[:12]}"
    with sessions() as db:
        control = db.get(AutomationControl, 1)
        assert control is not None
        saved = (control.paused, control.worker_checked_at, control.scheduler_checked_at)
        assert db.scalar(select(AutomationRule.id).where(AutomationRule.enabled.is_(True))) is None
        assert (
            db.scalar(
                select(AutomationRule.id).where(
                    AutomationRule.kind.in_(("daily_report", "backlink"))
                )
            )
            is None
        )
        site = Website(name=name, brand_name=name, domain=f"{name}.example.test")
        db.add(site)
        db.commit()
        site_id = site.id

    try:
        with sessions() as db:
            service = AutomationService(settings, db)
            service.set_paused(False, actor=name)
            before = service.list_rules()
            assert all(not rule.enabled for rule in before)
            service.update_rule(
                "daily_report",
                RuleSettings(enabled=True, frequency="interval", interval_minutes=10),
                actor=name,
            )
            rule = service.repo.rule("daily_report")
            assert rule is not None
            rule.next_run_at = utc_now_naive() - timedelta(days=3)
            db.commit()

        with ThreadPoolExecutor(max_workers=2) as pool:
            dispatches = list(pool.map(lambda _: dispatch_once(settings, sessions), range(2)))
        assert sum(dispatches) == 1
        with sessions() as db:
            service = AutomationService(settings, db)
            live = db.scalar(
                select(AutomationJob).where(
                    AutomationJob.kind == "daily_report", AutomationJob.website_id.is_(None)
                )
            )
            assert live is not None
            live_id = live.id
            service.set_paused(True, actor=name)
            preview = service.run_now(site_id, "backlink", dry_run=True, actor=name)
            preview_id = preview.id
            assert service.run_now(site_id, "backlink", dry_run=True, actor=name).id == preview_id

        assert run_worker_once(settings, sessions, worker_id="isolated-preview")
        with sessions() as db:
            service = AutomationService(settings, db)
            assert service.get_job(live_id).status == "scheduled"
            preview = service.get_job(preview_id)
            assert preview.status == "completed"
            assert preview.result is not None and preview.result["api_calls"] == 0
            service.set_paused(False, actor=name)

        sample.guardian_status = "critical"
        sample.guardian_reasons = ["Test host is over its memory threshold."]
        assert not run_worker_once(settings, sessions, worker_id="isolated-pressure")
        with sessions() as db:
            service = AutomationService(settings, db)
            deferred = service.get_job(live_id)
            assert deferred.status == "deferred" and deferred.attempt_count == 0
            assert deferred.error_code == "RESOURCE_GUARDIAN"
            assert service.repo.job(live_id).scheduled_at > utc_now_naive()
            service.repo.job(live_id).scheduled_at = utc_now_naive() - timedelta(seconds=1)
            db.commit()
        sample.guardian_status = "normal"
        sample.guardian_reasons = []

        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = list(
                pool.map(
                    lambda index: run_worker_once(settings, sessions, f"isolated-worker-{index}"),
                    range(2),
                )
            )
        assert sum(attempts) == 1
        with sessions() as db:
            service = AutomationService(settings, db)
            live = service.get_job(live_id)
            assert live.status == "completed" and live.attempt_count == 1
            assert live.result is not None and live.result["activity"]["gemini_output_tokens"] == 0
            summary = build_daily_activity(db, timezone="Asia/Manila", website_id=site_id)
            assert summary.urls_inspected == 0 and summary.failed_tasks == 0
            assert service.control().worker_available
            items, count = service.repo.list_jobs(
                website_id=None,
                status="completed",
                kind=None,
                search=f"#{live_id}",
                date_from=None,
                date_to=None,
                page=1,
                page_size=10,
            )
            assert count == 1 and items[0].id == live_id
            pending = service.run_now(site_id, "daily_report", dry_run=True, actor=name)
            assert service.operate(pending.id, "pause", actor=name).status == "pending"
            assert service.operate(pending.id, "resume", actor=name).status == "queued"
            assert service.operate(pending.id, "cancel", actor=name).status == "cancelled"
    finally:
        with sessions() as db:
            db.execute(
                delete(AutomationEvent).where(
                    (AutomationEvent.website_id == site_id)
                    | (AutomationEvent.kind == "daily_report")
                    | (AutomationEvent.actor == name)
                    | AutomationEvent.detail.like(f"%website #{site_id}.")
                )
            )
            db.execute(
                delete(AutomationJob).where(
                    (AutomationJob.website_id == site_id) | (AutomationJob.kind == "daily_report")
                )
            )
            db.execute(
                delete(AutomationRule).where(
                    AutomationRule.global_kind.in_(("daily_report", "backlink"))
                )
            )
            db.execute(delete(Website).where(Website.id == site_id))
            control = db.get(AutomationControl, 1)
            assert control is not None
            control.paused, control.worker_checked_at, control.scheduler_checked_at = saved
            db.commit()


@pytest.mark.mysql
def test_only_recorded_requests_use_the_indexing_budget(
    monkeypatch: pytest.MonkeyPatch,
    phase6_mysql: tuple[Settings, sessionmaker],
) -> None:
    from app.models.indexing import IndexingHistory, IndexingJob
    from app.models.website_content import WebsiteContent
    from app.services.indexing_service import IndexingService
    from app.services.monitoring.health_service import HealthService
    from app.services.scanner.url_normalizer import hash_url

    settings, sessions = phase6_mysql
    settings = settings.model_copy(
        update={
            "automation_managed_schedules": True,
            "automation_index_daily_limit": 1,
            "automation_index_monitoring_days": 30,
            "google_service_account_json": "mocked-credentials",
        }
    )
    name = f"phase6-index-{uuid4().hex[:12]}"
    property_url = f"https://{name}.example.test/"
    inspected: list[str] = []

    monkeypatch.setattr(
        IndexingService, "_get_access_token", lambda *_args, **_kwargs: "mock-token"
    )
    monkeypatch.setattr(
        IndexingService, "_technical_check", lambda *_args, **_kwargs: {"status": "ready"}
    )
    monkeypatch.setattr(
        HealthService,
        "get_system_resources",
        lambda *_args, **_kwargs: SimpleNamespace(guardian_status="normal"),
    )

    def inspect_url(_self, _property, target, *_args, **_kwargs):
        inspected.append(target)
        return {
            "inspectionResult": {
                "indexStatusResult": {
                    "verdict": "PASS",
                    "coverageState": "Submitted and indexed",
                }
            }
        }

    monkeypatch.setattr(IndexingService, "_inspect_url", inspect_url)
    with sessions() as db:
        site = Website(
            name=name,
            brand_name=name,
            domain=f"{name}.example.test",
            gsc_property_url=property_url,
            gsc_property_verified_at=utc_now_naive(),
        )
        db.add(site)
        db.flush()
        contents = []
        for label in ("first", "second", "expired", "unrequested", "next", "exact"):
            exact_url = property_url + label
            row = WebsiteContent(
                website_id=site.id,
                url=exact_url,
                canonical_url=exact_url,
                title=label,
                url_hash=hash_url(exact_url),
                content_hash=hash_url(label),
                extraction_status="extracted",
            )
            db.add(row)
            contents.append(row)
        db.commit()
        site_id = site.id
        first, second, expired, _unrequested, next_content, exact = contents
        service = IndexingService(
            db=db, settings=settings, health_service=HealthService(settings=settings)
        )
        try:
            assert service.run_confirmed_rechecks(site_id, automation_run_id=1001)["processed"] == 0
            service.record_indexing_request(site_id, first.id, requested_at=None)
            service.record_indexing_request(
                site_id, expired.id, requested_at=utc_now_naive() - timedelta(days=31)
            )
            result = service.run_confirmed_rechecks(site_id, automation_run_id=1002)
            assert result["newly_indexed"] == 1 and inspected == [first.url]
            service.record_indexing_request(site_id, second.id, requested_at=None)
            deferred = service.run_confirmed_rechecks(site_id, automation_run_id=1003)
            assert deferred["worker_status"] == "deferred" and inspected == [first.url]
            service.settings = settings.model_copy(update={"automation_index_daily_limit": 2})
            result = service.run_confirmed_rechecks(site_id, automation_run_id=1004)
            assert result["newly_indexed"] == 1 and inspected == [first.url, second.url]
            result = service.run_confirmed_rechecks(site_id, automation_run_id=1005)
            assert result["processed"] == 0

            service.record_indexing_request(site_id, next_content.id, requested_at=None)
            service.record_indexing_request(site_id, exact.id, requested_at=None)
            service.settings = settings.model_copy(update={"automation_index_daily_limit": 3})
            automation = AutomationService(settings, db)
            parent = automation.run_now(site_id, "index_recheck", dry_run=True, actor=name)
            parent_id = parent.id
            deferred = service.run_confirmed_rechecks(site_id, automation_run_id=parent_id)
            assert deferred["worker_status"] == "deferred"
            assert inspected == [first.url, second.url, next_content.url]
            child_id = deferred["child_ids"][0]
            with pytest.raises(ConflictError, match="Automation"):
                service.execute_job(child_id)
            db.rollback()

            assert automation.operate(parent_id, "pause", actor=name).status == "pending"
            dispatched: list[int] = []
            service.dispatcher = dispatched.append
            service.start(site_id, limit=1)
            assert len(dispatched) == 1 and dispatched[0] != child_id
            with pytest.raises(ConflictError, match="indexing job"):
                service.run_confirmed_rechecks(site_id, automation_run_id=parent_id)
            db.rollback()
            db.get(IndexingJob, dispatched[0]).status = "failed"
            db.get(IndexingJob, child_id).available_at = utc_now_naive() - timedelta(seconds=1)
            exact.url = property_url + "Exact"
            db.commit()
            service.settings = settings.model_copy(update={"automation_index_daily_limit": 4})
            result = service.run_confirmed_rechecks(site_id, automation_run_id=parent_id)
            assert result["worker_status"] == "completed" and result["skipped"] == 1
            assert inspected == [first.url, second.url, next_content.url]
        finally:
            db.rollback()
            db.execute(delete(AutomationEvent).where(AutomationEvent.website_id == site_id))
            db.execute(delete(AutomationJob).where(AutomationJob.website_id == site_id))
            db.execute(delete(AutomationRule).where(AutomationRule.website_id == site_id))
            db.execute(delete(IndexingHistory).where(IndexingHistory.website_id == site_id))
            db.execute(delete(IndexingJob).where(IndexingJob.website_id == site_id))
            db.execute(delete(WebsiteContent).where(WebsiteContent.website_id == site_id))
            db.execute(delete(Website).where(Website.id == site_id))
            db.commit()


@pytest.mark.mysql
def test_global_task_order_isolation_and_publishing_lane(
    phase6_mysql: tuple[Settings, sessionmaker],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.content_source import ContentSource
    from app.models.medium import Medium, MediumPlatform, WebsiteMediumAssignment
    from app.services.automation import PUBLISH_KINDS, _claim, _record_outcome
    from app.services.automation_handlers import HandlerRegistry

    settings, sessions = phase6_mysql
    name = f"queue-{uuid4().hex[:10]}"
    now = utc_now_naive() - timedelta(seconds=5)
    kinds = [
        "scan",
        "keywords",
        "weekly_plan",
        "daily_report",
        "social_publish",
        "medium_targets",
        "sports_schedule_sync",
        "content_source_refresh",
    ]
    monkeypatch.setattr(
        "app.services.automation.HealthService.get_system_resources",
        lambda *_args, **_kw: SimpleNamespace(
            guardian_status="normal",
            thresholds=SimpleNamespace(
                max_concurrent_generation=1,
                max_concurrent_browsers=1,
                recheck_interval_minutes=5,
            ),
        ),
    )
    # Keep all domain side effects local to this test.
    executed = []

    def record(_registry, job):
        executed.append((job.kind, job.website_id))
        return {"succeeded": 1}

    monkeypatch.setattr(HandlerRegistry, "execute_job", record)
    with sessions() as db:
        assert not db.scalar(select(AutomationRule.id).where(AutomationRule.kind.in_(kinds)))
        assert not db.scalar(select(Website.id).where(Website.status == "active"))
        sites = [
            Website(
                name=f"{name}{i}",
                brand_name=name,
                domain=f"{name}{i}.example.test",
                status="active" if i < 2 else "inactive",
            )
            for i in range(3)
        ]
        platform = MediumPlatform(category="editorial", key=name, name=name)
        source = ContentSource(
            name=name, source_type="sports_schedule", source_url="https://example.test/schedule"
        )
        db.add_all([*sites, platform, source])
        db.flush()
        medium = Medium(platform_id=platform.id, account_name=name)
        db.add(medium)
        db.flush()
        a, b, c = [site.id for site in sites]
        db.add_all([WebsiteMediumAssignment(medium_id=medium.id, website_id=i) for i in (a, b)])
        for kind in kinds:
            db.add(
                AutomationRule(
                    kind=kind,
                    global_kind=kind,
                    enabled=True,
                    frequency="weekly" if kind == "weekly_plan" else "daily",
                    weekdays=[0],
                    priority={"scan": 2, "keywords": 1}.get(kind, 10),
                    next_run_at=now + timedelta(days=1)
                    if kind in {"weekly_plan", "social_publish"}
                    else now,
                )
            )
        db.commit()
    try:
        assert dispatch_once(settings, sessions) == 7
        assert dispatch_once(settings, sessions) == 0
        with sessions() as db:
            service = AutomationService(settings, db)
            rows, count = service.repo.list_jobs(
                view="queue",
                publishing=PUBLISH_KINDS,
                website_id=None,
                kind=None,
                status=None,
                search=None,
                date_from=None,
                date_to=None,
                page=1,
                page_size=20,
            )
            assert count == 7
            assert [job.position for job in rows] == list(range(1, 8))
            assert [job.website_name for job in rows[:2]] == [name + "0", name + "1"]
            assert [(job.kind, job.website_id) for job in rows[:4]] == [
                ("scan", a),
                ("scan", b),
                ("keywords", a),
                ("keywords", b),
            ]
            assert rows[2].prerequisite_ids == [rows[0].id]
            assert rows[3].prerequisite_ids == [rows[1].id]
            assert sum((job.parameters or {}).get("source_id") == source.id for job in rows) == 1
            assert sum((job.parameters or {}).get("medium_id") == medium.id for job in rows) == 1
            assert rows[-1].kind == "daily_report" and rows[-1].website_id is None
            assert service.run_all("scan", dry_run=False, actor=name) == 0
        first = _claim(settings, sessions, "scanner")
        assert first and first.website_id == a
        assert _claim(settings, sessions, "second") is None
        with sessions() as db:
            service = AutomationService(settings, db)
            assert service.run_all("social_publish", dry_run=False, actor=name) == 2
        assert run_worker_once(settings, sessions, "publishing", publish_only=True)
        assert executed == [("social_publish", a)]
        _record_outcome(sessions, first, status="failed", error="Test failure")
        for _ in range(10):
            if not run_worker_once(settings, sessions, "worker"):
                break
        assert ("keywords", a) not in executed and ("keywords", b) in executed
        with sessions() as db:
            assert db.get(AutomationJob, rows[2].id).status == "blocked"
            assert db.get(AutomationJob, rows[3].id).status == "completed"
            service = AutomationService(settings, db)
            service.repo.rule("scan").next_run_at = now
            db.commit()
        # Replaying an already completed slot must be harmless.
        assert dispatch_once(settings, sessions) == 0
        with sessions() as db:
            db.get(Website, c).status = "active"
            service = AutomationService(settings, db)
            service.repo.rule("scan").next_run_at = now + timedelta(seconds=1)
            db.commit()
        assert dispatch_once(settings, sessions) == 3
        with sessions() as db:
            assert db.scalar(
                select(AutomationJob.id).where(
                    AutomationJob.website_id == c, AutomationJob.kind == "scan"
                )
            )
    finally:
        with sessions() as db:
            rule_ids = select(AutomationRule.id).where(AutomationRule.global_kind.in_(kinds))
            jobs = select(AutomationJob.id).where(AutomationJob.rule_id.in_(rule_ids))
            db.execute(delete(AutomationEvent).where(AutomationEvent.job_id.in_(jobs)))
            db.execute(delete(AutomationJob).where(AutomationJob.rule_id.in_(rule_ids)))
            db.execute(delete(AutomationRule).where(AutomationRule.global_kind.in_(kinds)))
            db.execute(delete(Medium).where(Medium.id == medium.id))
            db.execute(delete(MediumPlatform).where(MediumPlatform.id == platform.id))
            db.execute(delete(ContentSource).where(ContentSource.id == source.id))
            db.execute(delete(Website).where(Website.id.in_([a, b, c])))
            db.commit()
