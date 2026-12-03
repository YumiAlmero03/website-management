from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from threading import Barrier
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.config import BACKEND_ROOT, Settings
from app.core.dependencies import get_publisher_registry
from app.core.exceptions import ConflictError
from app.database import DatabaseDiagnostic, create_mysql_engine
from app.models.base import Base
from app.models.medium import (
    Medium,
    MediumManualTask,
    MediumPlatform,
    MediumReservation,
    WebsiteMediumAssignment,
)
from app.models.social_profile import SocialProfile
from app.models.website import Website
from app.repositories.social_profile_repo import SQLAlchemySocialProfileRepository
from app.schemas.medium import ManualTaskCreate, MediumCreate, PostingLimits
from app.services.mediums import MediumService, _bounds, _period_counts
from app.services.publishers.registry import PublisherAdapterRegistry
from tests.test_mysql_live import _get_isolated_test_url
from tests.test_phase4_publishing import (
    _build_pub_service,
    _create_connected_profile,
    _create_website,
    _ok_fb_handler,
    _seed_post_with_approvals,
)


def test_manila_boundaries_and_independent_posting_target_counts() -> None:
    bounds = _bounds(date(2026, 12, 3))
    assert bounds == (
        datetime(2026, 12, 2, 16),
        datetime(2026, 12, 3, 16),
        datetime(2026, 11, 30, 16),
        datetime(2026, 12, 31, 16),
    )
    medium = Medium(
        backlink_posts_per_day=3,
        backlink_posts_per_month=4,
        random_posts_per_day=0,
        random_posts_per_month=None,
    )
    nearby = datetime(2026, 12, 3, 9)
    rows = [
        ("backlink_post", "reserved", nearby, 1),
        ("backlink_post", "planned", nearby, 2),
        ("backlink_post", "published", datetime(2026, 12, 2, 15, 59), 1),
        ("backlink_post", "cancelled", nearby, 1),
        ("backlink_post", "failed", nearby, 1),
        ("random_post", "published", nearby, 1),
    ]
    targets = _period_counts(rows, medium, "backlink_post", bounds)
    assert targets.daily.model_dump() == {
        "limit": 3,
        "planned": 1,
        "reserved": 1,
        "published": 0,
        "failed": 1,
        "cancelled": 1,
        "remaining": 1,
    }
    assert targets.monthly.published == 1
    assert targets.monthly.remaining == 1
    random = _period_counts(rows, medium, "random_post", bounds)
    assert random.daily.published == 1 and random.daily.remaining == 0
    assert random.monthly.remaining is None


def test_reservation_lock_precedes_site_and_account_limit_check() -> None:
    db = Mock(spec=Session)
    service = MediumService(db)
    service.repo = Mock()
    service.repo.medium.return_value = Medium(
        id=9,
        platform_id=4,
        is_active=True,
        is_archived=False,
        backlink_posts_per_day=4,
        backlink_posts_per_month=100,
    )
    service.repo.platform.return_value = MediumPlatform(id=4, is_active=True)
    service.repo.reservation_by_key.return_value = None
    service.repo.assignment.return_value = WebsiteMediumAssignment(
        medium_id=9,
        website_id=2,
        backlink_posts_per_day=1,
    )
    when = datetime(2026, 12, 3, 8, tzinfo=UTC)
    service.repo.reservations_for_window.return_value = [
        ("backlink_post", "reserved", when.replace(tzinfo=None), 2),
    ]
    with pytest.raises(ConflictError, match="Website allocation daily") as blocked:
        service.reserve(9, 2, "backlink_post", when, "key")
    assert blocked.value.code == "MEDIUM_POSTING_LIMIT"
    assert [call[0] for call in service.repo.method_calls] == [
        "medium",
        "platform",
        "reservation_by_key",
        "assignment",
        "reservations_for_window",
    ]
    service.repo.medium.assert_called_once_with(9, lock=True)
    assert service.repo.reservations_for_window.call_args.kwargs["lock"] is True
    db.add.assert_not_called()


def test_linked_social_profiles_follow_active_assigned_mediums() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[
        MediumPlatform.__table__,
        Medium.__table__,
        WebsiteMediumAssignment.__table__,
        SocialProfile.__table__,
    ])
    with Session(engine) as db:
        social_platform = MediumPlatform(id=1, category="social", key="facebook", name="Facebook")
        manual_platform = MediumPlatform(id=2, category="manual", key="custom", name="Custom")
        destination = Medium(id=1, platform_id=1, account_name="Main Page")
        manual_destination = Medium(id=2, platform_id=2, account_name="Manual")
        assigned = WebsiteMediumAssignment(medium_id=1, website_id=1)
        db.add_all([
            social_platform,
            manual_platform,
            destination,
            manual_destination,
            assigned,
            WebsiteMediumAssignment(medium_id=2, website_id=1),
        ])
        standalone, linked, manual = [
            SocialProfile(
                id=index,
                website_id=1,
                platform_id=1,
                profile_name=f"Profile {index}",
                medium_id=medium_id,
                automatic_generation_enabled=True,
            )
            for index, medium_id in enumerate([None, 1, 2], 1)
        ]
        db.add_all([standalone, linked, manual])
        db.commit()
        profiles = SQLAlchemySocialProfileRepository(db)
        active = {
            "active_only": True, "generation_only": True, "automatic_only": True,
        }
        assert profiles.list_for_website(1, **active) == [standalone, linked, manual]
        assert profiles.medium_block_reason(standalone, external=True) is None
        assert profiles.medium_block_reason(linked, external=True) is None
        assert profiles.medium_block_reason(manual) is None
        assert profiles.medium_block_reason(manual, external=True) == (
            "This Medium account uses manual posting."
        )

        destination.is_archived = True
        db.flush()
        assert profiles.list_for_website(1, **active) == [standalone, manual]
        assert profiles.list_for_website(1) == [standalone, linked, manual]
        assert profiles.medium_block_reason(linked, external=True)
        assert profiles.get_by_id(linked.id) is linked

        destination.is_archived = False
        social_platform.is_active = False
        db.flush()
        assert profiles.list_for_website(1, **active) == [standalone, manual]
        social_platform.is_active = True
        db.delete(assigned)
        db.flush()
        assert profiles.list_for_website(1, **active) == [standalone, manual]
        assert profiles.medium_block_reason(linked)


def test_social_publish_worker_rechecks_linked_medium_before_any_external_call(
    app: FastAPI,
    auth_client: tuple[TestClient, str],
    test_settings: Settings,
    db_diagnostic_ok: DatabaseDiagnostic,
    memory_repos: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, csrf = auth_client
    headers = {"X-CSRF-Token": csrf}
    app.dependency_overrides[get_publisher_registry] = lambda: PublisherAdapterRegistry(
        settings=test_settings, transport=httpx.MockTransport(_ok_fb_handler)
    )
    site = _create_website(client, csrf)
    profile = _create_connected_profile(
        client, csrf, memory_repos, site["id"], platform_key="facebook", profile_name="Main Page"
    )
    assert profile["medium_id"] is None
    _content, post = _seed_post_with_approvals(memory_repos, website_id=site["id"], profile=profile)
    queued = client.post(
        f"/api/v1/social-posts/{post.id}/publish", headers=headers, json={"confirm": True},
    )
    assert queued.status_code in {200, 201, 202}, queued.text
    reason = "The linked Medium account must be active and assigned to this website."
    profiles = memory_repos["social_profiles"]
    profiles.update(profile["id"], {"medium_id": 44})
    monkeypatch.setattr(profiles, "medium_block_reason", Mock(return_value=reason))
    saved_credentials = profiles.get_by_id(profile["id"]).encrypted_access_token
    blocked_connection = client.post(
        f"/api/v1/social-profiles/{profile['id']}/connect",
        headers=headers,
        json={"mode": "credentials", "access_token": "replacement-test-token"},
    )
    assert blocked_connection.status_code == 409
    assert profiles.get_by_id(profile["id"]).encrypted_access_token == saved_credentials
    outbound = Mock(side_effect=AssertionError("Unexpected external request"))
    worker = _build_pub_service(
        test_settings=test_settings,
        memory_repos=memory_repos,
        db_diagnostic_ok=db_diagnostic_ok,
        transport=httpx.MockTransport(outbound),
    )
    result = worker.execute_job(queued.json()["id"])
    assert result.status == "failed"
    assert reason in (result.error_message or "")
    outbound.assert_not_called()


@pytest.fixture(scope="module")
def isolated_medium_sessions():
    settings, test_url = _get_isolated_test_url()
    assert make_url(test_url).database != settings.db_name
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", test_url.replace("%", "%%"))
    command.upgrade(config, "head")
    engine = create_mysql_engine(settings=settings, url_override=test_url)
    try:
        yield sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    finally:
        engine.dispose()


@pytest.mark.mysql
def test_concurrent_shared_quota_and_manual_task_lifecycle(
    isolated_medium_sessions: sessionmaker[Session],
) -> None:
    sessions = isolated_medium_sessions
    suffix = uuid4().hex[:12]
    website_ids: list[int] = []
    medium_ids: list[int] = []

    try:
        with sessions() as db:
            email = db.scalar(
                select(MediumPlatform).where(
                    MediumPlatform.category == "manual",
                    MediumPlatform.key == "email",
                )
            )
            assert email is not None
            for index in range(2):
                name = f"medium-test-{suffix}-{index}"
                site = Website(name=name, brand_name=name, domain=f"{name}.example.test")
                db.add(site)
                db.flush()
                website_ids.append(site.id)
            db.commit()
            service = MediumService(db)
            for index in range(2):
                response = service.create_medium(
                    MediumCreate(
                        platform_id=email.id,
                        account_name=f"Medium quota {suffix} account {index}",
                        assigned_website_ids=website_ids,
                        backlink_posts_per_day=1,
                        backlink_posts_per_month=2,
                        random_posts_per_day=2,
                        random_posts_per_month=3,
                    )
                )
                medium_ids.append(response.id)
                assert response.assigned_website_ids == website_ids
            assert {
                item.id for item in service.list_mediums(category="manual", search=suffix)
            } == set(medium_ids)
            assert service.list_mediums(category="editorial", search=suffix) == []

        first, second = medium_ids
        first_site, second_site = website_ids
        scheduled = datetime(2026, 12, 3, 2, tzinfo=UTC)
        barrier = Barrier(2)

        def reserve(website_id: int) -> int | None:
            with sessions() as db:
                barrier.wait(timeout=5)
                try:
                    return (
                        MediumService(db)
                        .reserve(
                            first,
                            website_id,
                            "backlink_post",
                            scheduled,
                            f"race:{website_id}",
                            commit=True,
                        )
                        .id
                    )
                except ConflictError as exc:
                    assert exc.code == "MEDIUM_POSTING_LIMIT"
                    return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(reserve, website_ids))
        (reservation_id,) = [result for result in results if result is not None]

        with sessions() as db:
            svc = MediumService(db)
            baseline = svc.posting_targets(first, scheduled.date())
            assert baseline.backlink_post.daily.reserved == 1
            assert baseline.backlink_post.daily.remaining == 0
            assert baseline.random_post.daily.remaining == 2
            assert svc.posting_targets(second, scheduled.date()).backlink_post.daily.remaining == 1
            svc.transition_reservation(first, reservation_id, "cancelled", commit=True)
            assert svc.posting_targets(first, scheduled.date()).backlink_post.daily.remaining == 1
            svc.set_allocation(first, first_site, PostingLimits(backlink_posts_per_day=0))
            with pytest.raises(ConflictError, match="Website allocation daily"):
                svc.reserve(
                    first,
                    first_site,
                    "backlink_post",
                    scheduled,
                    "zero-allocation",
                    commit=True,
                )
            db.rollback()
            replacement = svc.reserve(
                first,
                second_site,
                "backlink_post",
                scheduled,
                "replacement",
                commit=True,
            )
            assert (
                svc.reserve(
                    first,
                    second_site,
                    "backlink_post",
                    scheduled,
                    "replacement",
                    commit=True,
                ).id
                == replacement.id
            )

            task_data = ManualTaskCreate(
                website_id=first_site,
                post_type="random_post",
                scheduled_at=scheduled,
                idempotency_key="newsletter",
                caption="Prepared newsletter discussion",
            )
            task = svc.create_manual_task(first, task_data)
            assert task.status == "pending"
            assert svc.create_manual_task(first, task_data).id == task.id
            completed = svc.finish_manual_task(task.id, completed=True)
            assert completed.status == "completed" and completed.published_url is None
            assert completed.completed_at is not None
            repeated = svc.finish_manual_task(task.id, completed=True)
            assert repeated.completed_at == completed.completed_at
    finally:
        with sessions() as db:
            reservation_ids = select(MediumReservation.id).where(
                MediumReservation.medium_id.in_(medium_ids)
            )
            db.execute(
                delete(MediumManualTask).where(MediumManualTask.reservation_id.in_(reservation_ids))
            )
            db.execute(delete(MediumReservation).where(MediumReservation.medium_id.in_(medium_ids)))
            db.execute(
                delete(WebsiteMediumAssignment).where(
                    WebsiteMediumAssignment.medium_id.in_(medium_ids)
                )
            )
            db.execute(delete(Medium).where(Medium.id.in_(medium_ids)))
            db.execute(delete(Website).where(Website.id.in_(website_ids)))
            db.commit()
