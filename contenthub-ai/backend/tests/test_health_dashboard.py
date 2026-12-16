from __future__ import annotations

from fastapi.testclient import TestClient


def test_public_liveness_health_returns_minimal_safe_info(client: TestClient) -> None:
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["app_name"] == "ContentHub AI"
    assert body["timezone"] == "Asia/Manila"
    assert "db_password" not in body
    assert "resources" not in body
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"


def test_protected_health_and_dashboard_require_auth(client: TestClient) -> None:
    assert client.get("/api/v1/health/db").status_code == 401
    assert client.get("/api/v1/health/version").status_code == 401
    assert client.get("/api/v1/health/system").status_code == 401
    assert client.get("/api/v1/dashboard/summary").status_code == 401


def test_authenticated_health_and_dashboard_return_real_phase2_metrics(
    auth_client: tuple[TestClient, str],
) -> None:
    client, _csrf = auth_client

    db_resp = client.get("/api/v1/health/db")
    assert db_resp.status_code == 200
    db_body = db_resp.json()
    assert db_body["connected"] is True
    assert db_body["server_version"] == "8.0.45"
    assert db_body["character_set"] == "utf8mb4"
    assert db_body["innodb_available"] is True

    sys_resp = client.get("/api/v1/health/system")
    assert sys_resp.status_code == 200
    sys_body = sys_resp.json()
    assert sys_body["resources"]["cpu_cores"] >= 1
    assert sys_body["resources"]["ram_total_mb"] > 0
    assert sys_body["resources"]["guardian_status"] in {"normal", "warning", "critical"}
    assert len(sys_body["storage_paths"]) == 5

    dash_resp = client.get("/api/v1/dashboard/summary")
    assert dash_resp.status_code == 200
    dash = dash_resp.json()
    assert dash["current_phase"] == 6
    assert dash["phase1_counts"]["active_sessions"] == 1
    assert dash["phase2_metrics"]["total_categories"] == 8
    assert dash["phase2_metrics"]["active_websites"] == 0
    assert dash["phase2_metrics"]["total_contents"] == 0
    assert dash["phase4_metrics"]["published_today"] == 0

    active_modules = [m for m in dash["modules"] if m["status"] == "active"]
    future_modules = [m for m in dash["modules"] if m["status"] == "not_implemented"]
    assert {m["key"] for m in active_modules} == {
        "websites",
        "content_library",
        "content_approval",
        "ai_management",
        "social_media",
        "connected_accounts",
        "publishing_calendar",
        "automation",
    }
    assert {m["key"] for m in future_modules} == {
        "editorial_planner",
        "articles",
        "analytics",
    }


def test_version_endpoint_and_service_return_build_metadata(
    auth_client: tuple[TestClient, str],
) -> None:
    from app.config import Settings
    from app.services.monitoring.health_service import HealthService

    client, _csrf = auth_client
    resp = client.get("/api/v1/health/version")
    assert resp.status_code == 200
    body = resp.json()
    assert body["app_name"] == "ContentHub AI"
    assert body["version"] == "0.1.0"
    assert isinstance(body["uptime_seconds"], int)
    assert body["uptime_seconds"] >= 0
    assert body["started_at"]

    custom = Settings(
        app_git_commit="abcdef1234567890abcdef1234567890abcdef12",
        app_git_branch="main",
        app_git_commit_message="Deploy version page",
        app_git_commit_date="2026-12-16T15:00:00+08:00",
        app_build_time="2026-12-16T07:05:00Z",
        app_secret_key="0" * 64,
        app_encryption_key="test",
        db_password="test",
    )
    info = HealthService(
        settings=custom,
        alembic_revision_reader=lambda: "20261216_0036",
    ).get_version_info()
    assert info.git_commit == "abcdef1234567890abcdef1234567890abcdef12"
    assert info.git_commit_short == "abcdef1"
    assert info.git_branch == "main"
    assert info.git_commit_message == "Deploy version page"
    assert info.build_time == "2026-12-16T07:05:00Z"
    assert info.alembic_revision == "20261216_0036"

