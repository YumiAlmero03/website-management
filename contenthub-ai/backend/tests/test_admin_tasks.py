from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app.core.dependencies import require_admin, require_csrf
from app.core.exceptions import AppError, NotFoundError, ValidationAppError
from app.models.base import utc_now_naive
from app.routers import tasks as tasks_router
from app.schemas.admin_task import AdminTaskCreateRequest, AdminTaskUpdateRequest
from app.services.admin_task_service import AdminTaskService, SystemTaskSignal


class _MemoryAdminTaskRepo:
    def __init__(self, websites: dict[int, str] | None = None) -> None:
        self.rows: dict[int, Any] = {}
        self.websites = websites or {1: "Jade SportsBet PH", 2: "Demo Site"}
        self._next_id = 1
        self.commits = 0

    def list_all(self) -> list[Any]:
        return sorted(self.rows.values(), key=lambda r: r.id, reverse=True)

    def get_by_id(self, task_id: int) -> Any | None:
        return self.rows.get(task_id)

    def get_by_dedupe_key(self, dedupe_key: str) -> Any | None:
        return next((r for r in self.rows.values() if r.dedupe_key == dedupe_key), None)

    def list_system_tasks(self) -> list[Any]:
        return [r for r in self.rows.values() if r.source == "system" and r.dedupe_key]

    def create(self, data: dict[str, Any], *, commit: bool = True) -> Any:
        now = utc_now_naive()
        row = SimpleNamespace(
            id=self._next_id,
            created_at=now,
            updated_at=now,
            **data,
        )
        self.rows[self._next_id] = row
        self._next_id += 1
        if commit:
            self.commits += 1
        return row

    def update(self, task: Any, data: dict[str, Any], *, commit: bool = True) -> Any:
        for key, value in data.items():
            setattr(task, key, value)
        if "updated_at" not in data:
            task.updated_at = utc_now_naive()
        if commit:
            self.commits += 1
        return task

    def delete(self, task: Any, *, commit: bool = True) -> None:
        self.rows.pop(task.id, None)
        if commit:
            self.commits += 1

    def website_names(self) -> dict[int, str]:
        return dict(self.websites)

    def website_exists(self, website_id: int) -> bool:
        return website_id in self.websites

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        return None


def test_manual_and_assistant_task_crud_validation_and_sorting() -> None:
    repo = _MemoryAdminTaskRepo()
    service = AdminTaskService(repo=repo, signal_collector=lambda: [])

    # Rejects external / protocol-relative action URLs
    with pytest.raises(ValidationAppError, match="internal application path"):
        service.create_task(
            AdminTaskCreateRequest(title="Bad link", action_url="https://evil.example/phish")
        )
    with pytest.raises(ValidationAppError, match="internal application path"):
        service.create_task(AdminTaskCreateRequest(title="Bad link", action_url="//evil.example"))

    # Rejects nonexistent website_id
    with pytest.raises(NotFoundError):
        service.create_task(AdminTaskCreateRequest(title="Ghost site", website_id=999))

    now = datetime.now(UTC)
    low_task = service.create_task(
        AdminTaskCreateRequest(
            title="Low priority review",
            priority="low",
            category="general",
            source="manual",
            website_id=1,
            action_url="/logs",
        ),
        actor_label="Lead Admin",
    )
    high_task = service.create_task(
        AdminTaskCreateRequest(
            title="Check WordPress.com OAuth callback",
            description="Verify single-blog token connection",
            notes="Added by assistant after deployment",
            priority="high",
            category="error",
            source="assistant",
            website_id=1,
            action_url="/mediums",
            due_at=now + timedelta(hours=3),
            created_by_label="assistant",
        ),
        actor_label="assistant",
    )
    assert low_task.website_name == "Jade SportsBet PH"
    assert high_task.source == "assistant"
    assert high_task.created_by_label == "assistant"

    listed = service.list_tasks(sync=False)
    assert [t.id for t in listed.pending] == [high_task.id, low_task.id]
    assert listed.done == []
    assert listed.counts.pending == 2
    assert listed.counts.high_priority == 1
    assert listed.counts.manual == 1
    assert listed.counts.assistant == 1

    # Admin edits assistant task notes and marks it done
    done_task = service.update_task(
        high_task.id,
        AdminTaskUpdateRequest(
            notes="Verified connected and tested OK.",
            status="done",
            action_url=None,
        ),
        actor_label="Lead Admin",
    )
    assert done_task.status == "done"
    assert done_task.completed_at is not None
    assert done_task.user_modified is True
    assert done_task.updated_by_label == "Lead Admin"
    assert done_task.action_url is None

    # Reopen clears completed_at
    reopened = service.update_task(
        high_task.id,
        AdminTaskUpdateRequest(status="pending"),
        actor_label="Lead Admin",
    )
    assert reopened.status == "pending"
    assert reopened.completed_at is None

    # Delete removes task
    service.delete_task(low_task.id)
    assert service.stats().pending_count == 1


def test_system_task_sync_respects_user_edits_manual_completion_and_auto_resolves() -> None:
    repo = _MemoryAdminTaskRepo()
    signals: list[SystemTaskSignal] = [
        SystemTaskSignal(
            dedupe_key="editorial_planner_week:1:2026-12-14",
            title="Generate Editorial Planner for Jade SportsBet PH (Week of Dec 14)",
            description="No weekly editorial planner schedule exists yet.",
            priority="high",
            category="editorial",
            website_id=1,
            action_url="/editorial-planner",
        ),
        SystemTaskSignal(
            dedupe_key="scan_error:1:99",
            title="Check failed website scan for Jade SportsBet PH",
            description="Timeout fetching sitemap.",
            priority="high",
            category="error",
            website_id=1,
            action_url="/websites/1",
        ),
    ]
    service = AdminTaskService(repo=repo, signal_collector=lambda: list(signals))

    # Manual task should never be closed by sync
    manual = service.create_task(
        AdminTaskCreateRequest(title="Manual Friday review", source="manual"),
        actor_label="admin",
    )

    first = service.sync_system_tasks()
    assert first.created == 2
    assert first.resolved == 0
    assert first.pending_count == 3

    # Re-syncing idempotently creates 0 duplicates
    second = service.sync_system_tasks()
    assert second.created == 0
    assert second.updated == 0
    assert second.resolved == 0

    planner_task = repo.get_by_dedupe_key("editorial_planner_week:1:2026-12-14")
    scan_task = repo.get_by_dedupe_key("scan_error:1:99")
    assert planner_task is not None and scan_task is not None

    # Admin edits planner task notes + title; next sync must NOT overwrite custom edits
    service.update_task(
        planner_task.id,
        AdminTaskUpdateRequest(
            title="Generate Weekly Editorial Planner (custom note)",
            notes="Waiting on new promotions before generating.",
        ),
        actor_label="admin",
    )
    # Admin marks scan task done manually; even while signal still present, sync must NOT re-open it
    service.update_task(
        scan_task.id,
        AdminTaskUpdateRequest(status="done"),
        actor_label="admin",
    )

    signals[0] = SystemTaskSignal(
        dedupe_key="editorial_planner_week:1:2026-12-14",
        title="Original System Title",
        description="Updated system description.",
        priority="high",
        category="editorial",
        website_id=1,
        action_url="/editorial-planner",
    )
    third = service.sync_system_tasks()
    assert third.created == 0
    assert third.updated == 0
    updated_planner = repo.get_by_id(planner_task.id)
    assert updated_planner.title == "Generate Weekly Editorial Planner (custom note)"
    assert updated_planner.notes == "Waiting on new promotions before generating."
    assert repo.get_by_id(scan_task.id).status == "done"

    # Once editorial planner is generated (signal disappears), sync auto-resolves planner task
    signals.clear()
    fourth = service.sync_system_tasks()
    assert fourth.resolved == 1
    assert repo.get_by_id(planner_task.id).status == "done"
    assert repo.get_by_id(planner_task.id).completed_at is not None
    # Manual task stays pending
    assert repo.get_by_id(manual.id).status == "pending"


def test_tasks_router_endpoints_support_pending_done_sections_and_filters() -> None:
    repo = _MemoryAdminTaskRepo()
    signals = [
        SystemTaskSignal(
            dedupe_key="editorial_planner_week:1:2026-12-14",
            title="Generate Editorial Planner for Jade SportsBet PH",
            description="Pending weekly plan",
            priority="high",
            category="editorial",
            website_id=1,
            action_url="/editorial-planner",
        )
    ]
    service = AdminTaskService(repo=repo, signal_collector=lambda: list(signals))

    app = FastAPI()

    @app.exception_handler(AppError)
    async def _err_handler(_req: Any, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "code": exc.code},
        )

    app.include_router(tasks_router.router, prefix="/api/v1")
    admin_stub = SimpleNamespace(
        user=SimpleNamespace(id=1, display_name="Engineering Lead", email="admin@local")
    )
    app.dependency_overrides[require_admin] = lambda: admin_stub
    app.dependency_overrides[require_csrf] = lambda: admin_stub
    app.dependency_overrides[tasks_router.get_admin_task_service] = lambda: service

    client = TestClient(app)

    # Initial GET syncs system checks and returns pending & done arrays
    res = client.get("/api/v1/tasks")
    assert res.status_code == 200
    body = res.json()
    assert len(body["pending"]) == 1
    assert body["pending"][0]["source"] == "system"
    assert body["done"] == []

    # Create manual task
    created_resp = client.post(
        "/api/v1/tasks",
        json={
            "title": "Check backlink indexing error",
            "category": "error",
            "priority": "high",
            "notes": "Verify twoindex quota",
            "action_url": "/backlink-indexing",
        },
    )
    assert created_resp.status_code == 201
    created_id = created_resp.json()["id"]
    assert created_resp.json()["created_by_label"] == "Engineering Lead"

    # Stats endpoint reflects 2 pending
    stats_resp = client.get("/api/v1/tasks/stats")
    assert stats_resp.status_code == 200
    assert stats_resp.json()["pending_count"] == 2
    assert stats_resp.json()["high_priority_count"] == 2

    # Mark manual task done
    patch_resp = client.patch(
        f"/api/v1/tasks/{created_id}",
        json={"status": "done", "notes": "Checked and resolved."},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["status"] == "done"

    # Filtered list splits pending and done cleanly
    list_after = client.get("/api/v1/tasks", params={"sync": "false"})
    assert len(list_after.json()["pending"]) == 1
    assert len(list_after.json()["done"]) == 1
    assert list_after.json()["done"][0]["id"] == created_id

    # Delete manual task
    del_resp = client.delete(f"/api/v1/tasks/{created_id}")
    assert del_resp.status_code == 204
    assert client.get("/api/v1/tasks/stats").json()["done_count"] == 0

    # Dependency factory reads Settings.app_timezone cleanly
    from app.config import Settings

    cfg = Settings(
        app_secret_key="0" * 64,
        app_encryption_key="0" * 44,
        db_password="test-password",
        app_timezone="Asia/Manila",
    )
    wired = tasks_router.get_admin_task_service(
        db=SimpleNamespace(), settings=cfg  # type: ignore[arg-type]
    )
    assert wired.timezone_name == "Asia/Manila"
