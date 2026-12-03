from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.core.exceptions import ConflictError, ValidationAppError
from app.database import DatabaseDiagnostic
from app.models.website_content import WebsiteContent
from app.schemas.ai import GenerateSocialRequest
from app.services.ai.generation_service import AiGenerationService
from app.services.monitoring.health_service import HealthService
from app.services.settings_service import SettingsService
from tests.test_phase3_ai import _create_provider, _create_website, _seed_extracted_content

RUN_ID = 113


@pytest.fixture()
def managed_generation(
    app: FastAPI,
    auth_client: tuple[TestClient, str],
    test_settings: Settings,
    memory_repos: dict[str, Any],
    db_diagnostic_ok: DatabaseDiagnostic,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[AiGenerationService, WebsiteContent]:
    client, csrf = auth_client
    site_id = _create_website(client, csrf)["id"]
    memory_repos["websites"].update(site_id, {"initial_scan_completed": True})
    _create_provider(client, csrf)
    profile = client.post(
        f"/api/v1/websites/{site_id}/social-profiles",
        headers={"X-CSRF-Token": csrf},
        json={
            "platform_key": "facebook",
            "profile_name": "Managed drafts",
            "automatic_generation_enabled": True,
        },
    )
    assert profile.status_code == 201
    content = _seed_extracted_content(app, site_id)
    approvals = memory_repos["keyword_approvals"]
    approvals.upsert_keyword(
        website_id=site_id,
        website_content_id=content.id,
        data={"focus_keyphrase": "VIP tournament", "approval_status": "approved"},
    )
    approvals.upsert_approval(
        website_id=site_id,
        website_content_id=content.id,
        data={"status": "approved", "submitted_content_hash": content.content_hash},
    )

    settings = test_settings.model_copy(update={"automation_managed_schedules": True})
    service = AiGenerationService(
        settings=settings,
        ai_repo=memory_repos["ai"],
        website_repo=memory_repos["websites"],
        category_repo=memory_repos["categories"],
        content_repo=memory_repos["contents"],
        social_profile_repo=memory_repos["social_profiles"],
        social_post_repo=memory_repos["social_posts"],
        keyword_approval_repo=approvals,
        activity_repo=memory_repos["activities"],
        health_service=HealthService(settings=settings, db_checker=lambda: db_diagnostic_ok),
        settings_service=SettingsService(
            settings=settings,
            settings_repo=memory_repos["settings"],
            activity_repo=memory_repos["activities"],
        ),
        provider_client=memory_repos["ai_client"],
        dispatcher=memory_repos["dispatched_ai_jobs"].append,
    )
    monkeypatch.setattr(service, "_guardian_allows", lambda: (True, "normal"))
    return service, content


def test_managed_ai_child_can_only_be_executed_by_its_own_automation(
    managed_generation: tuple[AiGenerationService, WebsiteContent],
    app: FastAPI,
    memory_repos: dict[str, Any],
) -> None:
    service, content = managed_generation
    managed = service.enqueue_social_generation(
        content.id,
        GenerateSocialRequest(trigger_type="auto_scan"),
        user_id=None,
        ip_address=None,
        dispatch=False,
        automation_run_id=RUN_ID,
    )
    saved = memory_repos["ai"].get_job_by_id(managed.id)
    assert saved.job_payload_json["automation_run_id"] == RUN_ID
    with pytest.raises(ConflictError, match="from the Automation page"):
        service.execute_job(managed.id)
    with pytest.raises(ConflictError, match="from the Automation page"):
        service.execute_job(managed.id, automation_run_id=RUN_ID + 1)
    with pytest.raises(ConflictError, match="from the Automation page"):
        service.retry_job(managed.id, user_id=1, ip_address=None, dispatch=False)
    with pytest.raises(ConflictError, match="from the Automation page"):
        service.cancel_job(managed.id, user_id=1, ip_address=None)
    assert service.get_job(managed.id).status == "queued"
    assert memory_repos["ai_client"].calls == []

    manual_source = _seed_extracted_content(
        app,
        content.website_id,
        url="https://bygame.ph/blog/manual-draft",
        title="Independent Manual Draft",
    )
    manual = service.enqueue_social_generation(
        manual_source.id,
        GenerateSocialRequest(trigger_type="manual"),
        user_id=1,
        ip_address=None,
        dispatch=False,
    )
    assert service.cancel_job(manual.id, user_id=1, ip_address=None).status == "cancelled"
    assert (
        service.retry_job(manual.id, user_id=1, ip_address=None, dispatch=False).status == "queued"
    )
    pending = service.run_pending_jobs()
    assert [(item.id, item.status) for item in pending] == [(manual.id, "completed")]
    assert service.get_job(managed.id).status == "queued"
    assert service.execute_job(managed.id, automation_run_id=RUN_ID).status == "completed"


def test_managed_ai_rejects_stale_content_approval_before_provider_access(
    managed_generation: tuple[AiGenerationService, WebsiteContent],
    memory_repos: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, content = managed_generation
    payload = GenerateSocialRequest(trigger_type="auto_scan")
    job = service.enqueue_social_generation(
        content.id,
        payload,
        user_id=None,
        ip_address=None,
        dispatch=False,
        automation_run_id=RUN_ID,
    )
    memory_repos["contents"].update(content.id, {"content_hash": "revision-2"})
    assert (
        memory_repos["keyword_approvals"]
        .get_approval_by_content_id(
            content.id,
        )
        .status
        == "approved"
    )

    def unexpected_provider(_provider_id: int | None) -> Any:
        pytest.fail("Stale managed approval should fail before provider resolution.")

    monkeypatch.setattr(service, "_resolve_provider_and_key", unexpected_provider)

    failed = service.execute_job(job.id, automation_run_id=RUN_ID)
    assert failed.status == "failed"
    assert failed.error_code == "AUTOMATION_SOURCE_NOT_APPROVED"
    assert "current content revision" in (failed.error_message or "")
    assert memory_repos["ai_client"].calls == []
    with pytest.raises(ValidationAppError, match="current content revision"):
        service.enqueue_social_generation(
            content.id,
            payload,
            user_id=None,
            ip_address=None,
            dispatch=False,
            automation_run_id=RUN_ID + 1,
        )
