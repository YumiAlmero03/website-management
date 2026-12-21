from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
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
from sqlalchemy import delete, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.cli import _build_publishing_service
from app.config import BACKEND_ROOT, Settings
from app.core.dependencies import get_publisher_registry
from app.core.exceptions import ConflictError
from app.database import DatabaseDiagnostic, create_mysql_engine
from app.models.medium import (
    Medium,
    MediumManualTask,
    MediumPlatform,
    MediumReservation,
    WebsiteMediumAssignment,
)
from app.models.platform import Platform
from app.models.social_post import SocialPost
from app.models.social_profile import SocialProfile
from app.models.website import Website
from app.repositories.medium_repo import MediumRepository
from app.repositories.social_profile_repo import SQLAlchemySocialProfileRepository
from app.schemas.medium import ManualTaskCreate, MediumCreate, MediumUpdate, PostingLimits
from app.schemas.publishing import CancelScheduleRequest, SchedulePostRequest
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
        datetime(2026, 11, 29, 16),
        datetime(2026, 12, 6, 16),
        datetime(2026, 11, 30, 16),
        datetime(2026, 12, 31, 16),
    )
    medium = Medium(
        backlink_posts_per_day=3,
        backlink_posts_per_week=5,
        backlink_posts_per_month=4,
        random_posts_per_day=0,
        random_posts_per_week=2,
        random_posts_per_month=None,
    )
    nearby = datetime(2026, 12, 3, 9)
    rows = [
        ("backlink_post", "reserved", nearby, 1),
        ("backlink_post", "planned", nearby, 2),
        ("backlink_post", "published", datetime(2026, 12, 2, 15, 59), 1),
        ("backlink_post", "published", datetime(2026, 11, 29, 16, 0), 1),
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
    assert targets.weekly.published == 2
    assert targets.weekly.remaining == 1
    assert targets.monthly.published == 1
    assert targets.monthly.remaining == 1
    random = _period_counts(rows, medium, "random_post", bounds)
    assert random.daily.published == 1 and random.daily.remaining == 0
    assert random.weekly.published == 1 and random.weekly.remaining == 1
    assert random.monthly.remaining is None


def test_weekly_posting_limit_enforces_cross_month_manila_week() -> None:
    db = Mock(spec=Session)
    service = MediumService(db)
    service.repo = Mock()
    service.repo.medium.return_value = Medium(
        id=9,
        platform_id=4,
        is_active=True,
        is_archived=False,
        backlink_posts_per_week=1,
    )
    service.repo.platform.return_value = MediumPlatform(id=4, is_active=True)
    service.repo.reservation_by_key.return_value = None
    service.repo.website_status.return_value = "active"
    service.repo.assignment.return_value = WebsiteMediumAssignment(
        medium_id=9,
        website_id=2,
    )
    # Monday 2026-11-30 09:00 Asia/Manila == 2026-11-30 01:00 UTC (previous calendar month)
    monday_slot = datetime(2026, 11, 30, 1)
    # Thursday 2026-12-03 10:00 Asia/Manila == 2026-12-03 02:00 UTC (same Manila Mon-Sun week)
    thursday_request = datetime(2026, 12, 3, 2, tzinfo=UTC)
    service.repo.reservations_for_window.return_value = [
        ("backlink_post", "reserved", monday_slot, 2),
    ]
    with pytest.raises(ConflictError, match="Medium weekly") as blocked:
        service.reserve(9, 2, "backlink_post", thursday_request, "weekly-key")
    assert blocked.value.code == "MEDIUM_POSTING_LIMIT"
    win_start, win_end = service.repo.reservations_for_window.call_args.args[1:3]
    assert win_start == datetime(2026, 11, 29, 16)
    assert win_end == datetime(2026, 12, 31, 16)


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
    service.repo.website_status.return_value = "active"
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
        "website_status",
        "assignment",
        "reservations_for_window",
    ]
    service.repo.medium.assert_called_once_with(9, lock=True)
    assert service.repo.reservations_for_window.call_args.kwargs["lock"] is True
    db.add.assert_not_called()


@pytest.fixture
def medium_transaction(isolated_medium_sessions: sessionmaker[Session]):
    with (
        isolated_medium_sessions() as outer,
        Session(bind=outer.connection(), join_transaction_mode="rollback_only") as db,
    ):
        yield db


def test_native_custom_alias_uses_canonical_platform_in_caller_transaction() -> None:
    db = Mock(spec=Session)
    db.scalar.return_value = MediumPlatform(id=3, is_active=True)
    repo = MediumRepository(db)
    repo.existing_social_medium = Mock(return_value=None)
    db.flush.side_effect = lambda: setattr(db.add.call_args.args[0], "id", 17)
    medium = repo.create_for_legacy_profile(
        category="social",
        platform_key="custom_social",
        account_name="Custom profile",
        profile_url="https://test:password@example.test/unsafe",
        website_id=4,
    )

    params = db.scalar.call_args.args[0].compile().params
    assert set(params.values()) == {"social", "custom"}
    assert medium.id == 17 and medium.platform_id == 3
    assert medium.profile_url is None
    assignment = db.add.call_args.args[0]
    assert isinstance(assignment, WebsiteMediumAssignment)
    assert (assignment.medium_id, assignment.website_id) == (17, 4)
    db.commit.assert_not_called()


@pytest.mark.mysql
def test_linked_social_profiles_follow_active_assigned_mediums(medium_transaction: Session) -> None:
    db = medium_transaction
    suffix = uuid4().hex[:12]
    platform_key = f"phase61-social-{suffix}"
    native = Platform(platform_key=platform_key, display_name="Test Social")
    sites = [
        Website(
            name=f"Web {index}", brand_name="Web", domain=f"web-{suffix}-{index}.example.test",
            status="active",
        )
        for index in range(2)
    ]
    social_platform = MediumPlatform(category="social", key=platform_key, name="Test Social")
    manual_platform = MediumPlatform(category="manual", key=platform_key, name="Test Manual")
    db.add_all([native, social_platform, manual_platform, *sites])
    db.flush()

    profiles = SQLAlchemySocialProfileRepository(db)
    linked = profiles.create({
        "website_id": sites[0].id,
        "platform_id": native.id,
        "profile_name": "First native profile",
        "profile_url": "https://example.test/first",
        "automatic_generation_enabled": True,
        "encrypted_access_token": "first-encrypted-placeholder",
    })
    second = profiles.create({
        "website_id": sites[1].id,
        "platform_id": native.id,
        "profile_name": "Second native profile",
        "profile_url": "https://example.test/second",
        "automatic_generation_enabled": True,
        "encrypted_access_token": "second-encrypted-placeholder",
    })
    assert linked.medium_id is not None and second.medium_id is not None
    assert linked.medium_id != second.medium_id
    assert linked.encrypted_access_token != second.encrypted_access_token
    assert second.profile_url == "https://example.test/second"
    destination = db.get(Medium, linked.medium_id)
    assert destination is not None
    assert destination.account_name == linked.profile_name
    assert destination.profile_url == linked.profile_url
    assert set(db.scalars(select(WebsiteMediumAssignment.website_id).where(
        WebsiteMediumAssignment.medium_id == destination.id,
    ))) == {sites[0].id}

    destination.ai_instructions = "Make it technical"
    manual_destination = Medium(platform_id=manual_platform.id, account_name="Manual")
    db.add(manual_destination)
    db.flush()
    standalone = SocialProfile(
        website_id=sites[0].id,
        platform_id=native.id,
        profile_name="Historical standalone profile",
        automatic_generation_enabled=True,
    )
    manual = SocialProfile(
        website_id=sites[0].id,
        platform_id=native.id,
        medium_id=manual_destination.id,
        profile_name="Manual profile",
        automatic_generation_enabled=True,
    )
    db.add_all([standalone, manual])
    db.flush()
    active = {"active_only": True, "generation_only": True, "automatic_only": True}
    assert profiles.list_for_website(sites[0].id, **active) == [linked, standalone, manual]
    assert profiles.medium_ai_instructions(standalone, platform_key) == ""
    assert profiles.medium_ai_instructions(linked, platform_key) == "Make it technical"
    assert profiles.medium_block_reason(standalone, external=True) is None
    assert profiles.medium_block_reason(linked, external=True) is None
    assert profiles.medium_block_reason(manual) is None
    assert profiles.medium_block_reason(manual, external=True) == (
        "This Medium account uses manual posting."
    )

    destination.is_archived = True
    db.flush()
    assert profiles.list_for_website(sites[0].id, **active) == [standalone, manual]
    assert profiles.list_for_website(sites[0].id) == [linked, standalone, manual]
    assert profiles.medium_block_reason(linked, external=True)
    assert profiles.get_by_id(linked.id) is linked

    destination.is_archived = False
    social_platform.is_active = False
    db.flush()
    assert profiles.list_for_website(sites[0].id, **active) == [standalone, manual]
    assert profiles.medium_block_reason(standalone, external=True) is None
    social_platform.is_active = True
    sites[0].status = "paused"
    db.flush()
    assert profiles.list_for_website(sites[0].id, **active) == [standalone]
    assert profiles.medium_block_reason(linked)


@pytest.mark.mysql
def test_global_active_websites_and_multiple_accounts_per_platform(
    isolated_medium_sessions: sessionmaker[Session],
) -> None:
    sessions = isolated_medium_sessions
    suffix = uuid4().hex[:10]
    website_ids: list[int] = []
    platform_ids: list[int] = []
    medium_ids: list[int] = []

    try:
        with sessions() as db:
            site1 = Website(
                name=f"Global 1 {suffix}",
                brand_name="W1",
                domain=f"g1-{suffix}.test",
                status="active",
            )
            site2 = Website(
                name=f"Global 2 {suffix}",
                brand_name="W2",
                domain=f"g2-{suffix}.test",
                status="active",
            )
            site3 = Website(
                name=f"Paused 3 {suffix}",
                brand_name="W3",
                domain=f"g3-{suffix}.test",
                status="paused",
            )
            fb = MediumPlatform(
                category="social", key=f"fb_{suffix}", name=f"FB {suffix}", is_active=True
            )
            quora = MediumPlatform(
                category="manual", key=f"q_{suffix}", name=f"Quora {suffix}", is_active=True
            )
            wp = MediumPlatform(
                category="editorial", key=f"wp_{suffix}", name=f"WP {suffix}", is_active=True
            )
            db.add_all([site1, site2, site3, fb, quora, wp])
            db.commit()
            website_ids = [site1.id, site2.id, site3.id]
            platform_ids = [fb.id, quora.id, wp.id]

            svc = MediumService(db)
            fb_medium = svc.create_medium(
                MediumCreate(
                    platform_id=fb.id,
                    account_name=f"Facebook Global {suffix}",
                    ai_instructions="  Make it technical  ",
                    backlink_posts_per_day=2,
                )
            )
            medium_ids.append(fb_medium.id)
            assert fb_medium.ai_instructions == "Make it technical"
            cleared = svc.update_medium(fb_medium.id, MediumUpdate(ai_instructions="   "))
            assert cleared.ai_instructions is None
            fb_medium = svc.update_medium(
                fb_medium.id, MediumUpdate(ai_instructions="Make it technical")
            )
            assert fb_medium.ai_instructions == "Make it technical"
            assert {site1.id, site2.id}.issubset(set(fb_medium.assigned_website_ids))
            assert site3.id not in fb_medium.assigned_website_ids
            assert svc.validate_assignment(fb_medium.id, site1.id).id == fb_medium.id
            assert svc.validate_assignment(fb_medium.id, site2.id).id == fb_medium.id
            with pytest.raises(ConflictError, match="Activate this website"):
                svc.validate_assignment(fb_medium.id, site3.id)

            other_fb = svc.create_medium(
                MediumCreate(platform_id=fb.id, account_name=f"Facebook Community {suffix}")
            )
            medium_ids.append(other_fb.id)
            assert other_fb.id != fb_medium.id and other_fb.platform_id == fb_medium.platform_id

            quora_medium = svc.create_medium(
                MediumCreate(platform_id=quora.id, account_name=f"Quora One {suffix}")
            )
            other_quora = svc.create_medium(
                MediumCreate(platform_id=quora.id, account_name=f"Quora Two {suffix}")
            )
            medium_ids.extend([quora_medium.id, other_quora.id])
            assert quora_medium.id != other_quora.id
            assert quora_medium.platform_id == other_quora.platform_id

            svc.archive_medium(quora_medium.id)
            recreated = svc.create_medium(
                MediumCreate(platform_id=quora.id, account_name=f"Quora Replacement {suffix}")
            )
            medium_ids.append(recreated.id)
            assert recreated.id != quora_medium.id

            wp1 = svc.create_medium(MediumCreate(platform_id=wp.id, account_name=f"WP 01 {suffix}"))
            wp2 = svc.create_medium(MediumCreate(platform_id=wp.id, account_name=f"WP 02 {suffix}"))
            medium_ids.extend([wp1.id, wp2.id])
            assert wp1.id != wp2.id

            # Cross-site quota on Social medium without explicit WebsiteMediumAssignment
            when = datetime(2026, 12, 3, 2, tzinfo=UTC)
            svc.reserve(fb_medium.id, site1.id, "backlink_post", when, "w1-1", commit=True)
            svc.reserve(fb_medium.id, site2.id, "backlink_post", when, "w2-1", commit=True)
            with pytest.raises(ConflictError, match="Medium daily backlink post limit reached"):
                svc.reserve(fb_medium.id, site2.id, "backlink_post", when, "w2-2", commit=True)

            # Optional per-website allocation cap works on demand
            updated_alloc = svc.set_allocation(
                fb_medium.id, site1.id, PostingLimits(backlink_posts_per_day=1)
            )
            assert len(updated_alloc.website_allocations) == 1
            assert svc.list_mediums(website_id=site3.id) == []
    finally:
        with sessions() as db:
            if medium_ids:
                db.execute(
                    delete(MediumReservation).where(MediumReservation.medium_id.in_(medium_ids))
                )
                db.execute(
                    delete(WebsiteMediumAssignment).where(
                        WebsiteMediumAssignment.medium_id.in_(medium_ids)
                    )
                )
                db.execute(delete(Medium).where(Medium.id.in_(medium_ids)))
            if platform_ids:
                db.execute(delete(MediumPlatform).where(MediumPlatform.id.in_(platform_ids)))
            if website_ids:
                db.execute(delete(Website).where(Website.id.in_(website_ids)))
            db.commit()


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
    platform_ids: list[int] = []
    medium_ids: list[int] = []

    try:
        with sessions() as db:
            for index in range(2):
                plat = MediumPlatform(
                    category="manual",
                    key=f"man_{suffix}_{index}",
                    name=f"Manual {suffix} {index}",
                    is_active=True,
                )
                db.add(plat)
                db.flush()
                platform_ids.append(plat.id)
                name = f"medium-test-{suffix}-{index}"
                site = Website(name=name, brand_name=name, domain=f"{name}.example.test")
                db.add(site)
                db.flush()
                website_ids.append(site.id)
            db.commit()
            service = MediumService(db)
            for index, pid in enumerate(platform_ids):
                response = service.create_medium(
                    MediumCreate(
                        platform_id=pid,
                        account_name=f"Medium quota {suffix} account {index}",
                        backlink_posts_per_day=1,
                        backlink_posts_per_month=2,
                        random_posts_per_day=2,
                        random_posts_per_month=3,
                    )
                )
                medium_ids.append(response.id)
                assert set(website_ids).issubset(set(response.assigned_website_ids))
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
            if platform_ids:
                db.execute(delete(MediumPlatform).where(MediumPlatform.id.in_(platform_ids)))
            db.execute(delete(Website).where(Website.id.in_(website_ids)))
            db.commit()


@pytest.mark.mysql
def test_social_facebook_profiles_across_websites_enforce_medium_daily_limit(
    isolated_medium_sessions: sessionmaker[Session],
) -> None:
    sessions = isolated_medium_sessions
    suffix = uuid4().hex[:10]
    website_ids: list[int] = []
    profile_ids: list[int] = []
    post_ids: list[int] = []
    created_medium_id: int | None = None
    settings, _ = _get_isolated_test_url()

    try:
        with sessions() as db:
            fb_platform = db.scalar(select(Platform).where(Platform.platform_key == "facebook"))
            fb_medium_plat = db.scalar(
                select(MediumPlatform).where(
                    MediumPlatform.category == "social",
                    MediumPlatform.key == "facebook",
                )
            )
            assert fb_platform is not None and fb_medium_plat is not None

            created_medium = MediumService(db).create_medium(
                MediumCreate(
                    platform_id=fb_medium_plat.id,
                    account_name=f"FB Rules {suffix}",
                    backlink_posts_per_day=2,
                )
            )
            created_medium_id = created_medium.id

            for idx in range(2):
                site = Website(
                    name=f"FB Site {suffix} {idx}",
                    brand_name=f"FB{idx}",
                    domain=f"fb-{suffix}-{idx}.example.test",
                    status="active",
                )
                db.add(site)
                db.flush()
                website_ids.append(site.id)
                profile = SocialProfile(
                    website_id=site.id,
                    platform_id=fb_platform.id,
                    profile_name=f"FB Page {idx}",
                    medium_id=created_medium_id,
                    publishing_method="manual",
                    credential_status="configured",
                    is_active=True,
                )
                db.add(profile)
                db.flush()
                profile_ids.append(profile.id)

            for count, (wid, pid) in enumerate(
                [
                    (website_ids[0], profile_ids[0]),
                    (website_ids[1], profile_ids[1]),
                    (website_ids[1], profile_ids[1]),
                ],
                1,
            ):
                post = SocialPost(
                    website_id=wid,
                    social_profile_id=pid,
                    platform_id=fb_platform.id,
                    caption=f"FB Post {count}",
                    assembled_content=f"FB Post {count}",
                    hashtags_json=[],
                    validation_warnings_json=[],
                    source_url=f"https://example.test/post-{count}",
                    language="en",
                    character_count=10,
                    status="approved",
                    current_version=1,
                )
                db.add(post)
                db.flush()
                post_ids.append(post.id)
            db.commit()

        with sessions() as db:
            if created_medium_id is not None:
                pub_svc = _build_publishing_service(db, settings)
                tomorrow = datetime.now(UTC) + timedelta(days=1)
                day_after = tomorrow + timedelta(days=1)

                pub_svc.schedule_post(
                    post_ids[0],
                    SchedulePostRequest(scheduled_at=tomorrow, display_timezone="Asia/Manila"),
                    user_id=None,
                    ip_address=None,
                )
                pub_svc.schedule_post(
                    post_ids[1],
                    SchedulePostRequest(scheduled_at=tomorrow, display_timezone="Asia/Manila"),
                    user_id=None,
                    ip_address=None,
                )
                with pytest.raises(ConflictError, match="Medium daily backlink post limit reached"):
                    pub_svc.schedule_post(
                        post_ids[2],
                        SchedulePostRequest(scheduled_at=tomorrow, display_timezone="Asia/Manila"),
                        user_id=None,
                        ip_address=None,
                    )

                # Scheduling on a different Manila day is allowed
                pub_svc.schedule_post(
                    post_ids[2],
                    SchedulePostRequest(scheduled_at=day_after, display_timezone="Asia/Manila"),
                    user_id=None,
                    ip_address=None,
                )

                # Cancelling post 0 frees today's slot cleanly
                pub_svc.cancel_schedule(
                    post_ids[0],
                    CancelScheduleRequest(reason="Free slot"),
                    user_id=None,
                    ip_address=None,
                )
                targets = MediumService(db).posting_targets(
                    created_medium_id,
                    tomorrow.date(),
                )
                assert targets.backlink_post.daily.remaining >= 1
    finally:
        with sessions() as db:
            from app.models.publishing import PublishingLog, PublishingSchedule

            if post_ids:
                db.execute(delete(PublishingLog).where(PublishingLog.social_post_id.in_(post_ids)))
                db.execute(delete(PublishingSchedule).where(PublishingSchedule.social_post_id.in_(post_ids)))
                for pid in post_ids:
                    db.execute(
                        delete(MediumReservation).where(
                            MediumReservation.idempotency_key.startswith(f"social:{pid}:")
                        )
                    )
                db.execute(delete(SocialPost).where(SocialPost.id.in_(post_ids)))
            if profile_ids:
                db.execute(delete(SocialProfile).where(SocialProfile.id.in_(profile_ids)))
            if created_medium_id is not None:
                db.execute(
                    delete(MediumReservation).where(
                        MediumReservation.medium_id == created_medium_id
                    )
                )
                db.execute(delete(Medium).where(Medium.id == created_medium_id))
            if website_ids:
                db.execute(delete(Website).where(Website.id.in_(website_ids)))
            db.commit()
