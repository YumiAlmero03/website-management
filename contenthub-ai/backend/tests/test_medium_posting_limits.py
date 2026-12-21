from datetime import UTC, datetime
from importlib import import_module
from unittest.mock import Mock
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from pydantic import ValidationError
from sqlalchemy.dialects.mysql import dialect as mysql_dialect
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError, ValidationAppError
from app.database import create_mysql_engine
from app.models.medium import Medium, MediumPlatform, MediumReservation
from app.repositories.medium_repo import MediumRepository
from app.schemas.medium import MediumCreate, MediumUpdate
from app.services.mediums import MediumService
from tests.test_mysql_live import _get_isolated_test_url


@pytest.mark.parametrize("value", [-1, 1.2, 2.0, True, "2", 2_147_483_648])
def test_posting_count_requires_nonnegative_strict_integer(value: object) -> None:
    with pytest.raises(ValidationError):
        MediumUpdate.model_validate({
            "backlink_post_count": value,
            "backlink_post_frequency": "weekly",
        })


@pytest.mark.parametrize(
    "changes",
    [
        {"random_post_count": 2},
        {"random_post_frequency": "daily"},
        {"random_post_count": None, "random_post_frequency": "daily"},
        {"random_post_count": 1, "random_post_frequency": "yearly"},
        {
            "random_post_count": 1,
            "random_post_frequency": "monthly",
            "random_posts_per_week": 2,
        },
    ],
)
def test_simplified_posting_input_requires_an_unambiguous_pair(changes: dict) -> None:
    with pytest.raises(ValidationError):
        MediumUpdate.model_validate(changes)


def _mocked_medium_service(medium: Medium | None = None) -> MediumService:
    service = MediumService(Mock(spec=Session))
    service.repo = Mock()
    service.repo.existing_social_medium.return_value = None
    service.repo.platform.return_value = MediumPlatform(
        id=4, category="social", key="facebook", name="Facebook", is_active=True,
    )
    service.repo.medium.return_value = medium
    service.repo.assignments.return_value = []
    service.repo.active_website_ids.return_value = [3]
    service.repo.social_profiles.return_value = []
    service.repo.website_status.return_value = "active"
    service.repo.assignment.return_value = None
    service.repo.reservations_for_window.return_value = []
    return service


@pytest.mark.parametrize(
    "changes",
    [
        {"article_min_words": 300},
        {"article_min_words": None, "article_max_words": 500},
        {"article_min_words": 299, "article_max_words": 500},
        {"article_min_words": 500, "article_max_words": 300},
        {"article_min_words": 300, "article_max_words": 3001},
        {"article_min_words": 300.0, "article_max_words": 500},
    ],
)
def test_article_length_requires_an_ordered_pair_of_whole_word_counts(
    changes: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        MediumUpdate.model_validate(changes)


def test_editorial_medium_article_length_can_be_set_preserved_and_cleared() -> None:
    now = datetime(2026, 12, 12, tzinfo=UTC)
    medium = Medium(
        id=9, platform_id=4, account_name="Editorial account", notes="", is_active=True,
        is_archived=False, created_at=now, updated_at=now,
    )
    service = _mocked_medium_service(medium)
    service.repo.platform.return_value = MediumPlatform(
        id=4, category="editorial", key="wordpress", name="WordPress", is_active=True,
    )
    service.repo.editorial_profiles.return_value = []
    saved = service.update_medium(9, MediumUpdate(article_min_words=300, article_max_words=500))
    assert (saved.article_min_words, saved.article_max_words) == (300, 500)
    untouched = service.update_medium(9, MediumUpdate(notes="Updated description"))
    assert (untouched.article_min_words, untouched.article_max_words) == (300, 500)
    cleared = service.update_medium(9, MediumUpdate(article_min_words=None, article_max_words=None))
    assert cleared.article_min_words is cleared.article_max_words is None


def test_non_editorial_medium_rejects_an_article_length_range() -> None:
    service = _mocked_medium_service()
    with pytest.raises(ValidationAppError, match="editorial Mediums"):
        service.create_medium(MediumCreate(
            account_name="Social account", platform_id=4,
            article_min_words=300, article_max_words=500,
        ))
    service.db.add.assert_not_called()


def test_new_accounts_default_to_disabled_and_store_independent_frequency() -> None:
    service = _mocked_medium_service()
    service._response = Mock()
    service.create_medium(MediumCreate(
        account_name="Social account",
        platform_id=4,
        backlink_post_count=3,
        backlink_post_frequency="monthly",
    ))
    medium = service.db.add.call_args.args[0]
    assert (medium.backlink_post_count, medium.backlink_post_frequency) == (3, "monthly")
    assert medium.backlink_posts_per_month == 3
    assert medium.backlink_posts_per_day is medium.backlink_posts_per_week is None
    assert (medium.random_post_count, medium.random_post_frequency) == (0, "daily")
    assert medium.random_posts_per_day == 0


def test_preserves_legacy_caps_until_explicitly_replaced() -> None:
    now = datetime(2026, 12, 3, 0, tzinfo=UTC)
    medium = Medium(
        id=9,
        account_name="Migrated",
        platform_id=4,
        notes="",
        is_active=True,
        is_archived=False,
        created_at=now,
        updated_at=now,
        backlink_posts_per_day=1,
        backlink_posts_per_week=2,
        backlink_posts_per_month=5,
    )
    service = _mocked_medium_service(medium)
    service.repo.reservations_for_window.return_value = [
        ("backlink_post", "published", datetime(2026, 12, 1), 3),
        ("backlink_post", "reserved", datetime(2026, 12, 2), 3),
    ]

    unchanged = service.update_medium(9, MediumUpdate(notes="Edited without changing limits"))
    assert unchanged.backlink_post_limits_need_review
    assert unchanged.backlink_post_count is unchanged.backlink_post_frequency is None
    assert [unchanged.backlink_posts_per_day, unchanged.backlink_posts_per_week,
            unchanged.backlink_posts_per_month] == [1, 2, 5]
    assert not unchanged.random_post_limits_need_review
    assert unchanged.random_post_count is unchanged.random_post_frequency is None
    with pytest.raises(ConflictError, match="weekly backlink post limit"):
        service.check_quota(9, 3, "backlink_post", now)
    service.check_quota(9, 3, "random_post", now)

    updated = service.update_medium(9, MediumUpdate(
        backlink_post_count=3,
        backlink_post_frequency="weekly",
        random_post_count=0,
        random_post_frequency="monthly",
    ))
    assert not updated.backlink_post_limits_need_review
    assert (updated.backlink_post_count, updated.backlink_post_frequency) == (3, "weekly")
    assert updated.backlink_posts_per_week == 3
    assert updated.backlink_posts_per_day is updated.backlink_posts_per_month is None
    assert updated.random_posts_per_month == 0
    service.check_quota(9, 3, "backlink_post", now)
    with pytest.raises(ConflictError, match="monthly random post limit"):
        service.check_quota(9, 3, "random_post", now)

    # Legacy clients can still explicitly add a second cap or clear it.
    legacy = service.update_medium(9, MediumUpdate(backlink_posts_per_month=6))
    assert legacy.backlink_post_limits_need_review
    assert legacy.backlink_posts_per_week == 3 and legacy.backlink_posts_per_month == 6
    synced = service.update_medium(9, MediumUpdate(backlink_posts_per_week=None))
    assert (synced.backlink_post_count, synced.backlink_post_frequency) == (6, "monthly")
    assert not synced.backlink_post_limits_need_review
    unrestricted = service.update_medium(9, MediumUpdate(
        random_post_count=None,
        random_post_frequency=None,
    ))
    assert unrestricted.random_posts_per_month is None
    service.check_quota(9, 3, "random_post", now)


def test_new_slot_required_conflicts_even_when_reservation_date_matches() -> None:
    service = _mocked_medium_service(Medium(id=9, platform_id=4))
    when = datetime(2026, 12, 3)
    existing = MediumReservation(website_id=3, post_type="backlink_post", scheduled_at=when)
    service.repo.reservation_by_key.return_value = existing
    assert service.reserve(9, 3, "backlink_post", when, "planner:slot") is existing
    with pytest.raises(ConflictError) as blocked:
        service.reserve(9, 3, "backlink_post", when, "planner:slot", allow_existing=False)
    assert blocked.value.code == "MEDIUM_POSTING_SLOT_EXISTS"
    service.repo.reservation_by_key.assert_called_with(9, "planner:slot", lock=True)
    service.db.add.assert_not_called()


def test_advisory_reservation_lookup_does_not_take_mysql_gap_lock() -> None:
    db = Mock(spec=Session)
    repo = MediumRepository(db)
    repo.reservation_by_key(9, "planner:slot")
    select_query = db.scalar.call_args.args[0]
    assert "FOR UPDATE" not in str(select_query.compile(dialect=mysql_dialect()))

    repo.reservation_by_key(9, "planner:slot", lock=True)
    locking_query = db.scalar.call_args.args[0]
    assert "FOR UPDATE" in str(locking_query.compile(dialect=mysql_dialect()))
    assert locking_query.get_execution_options()["populate_existing"] is True


def test_editorial_planned_offset_accounts_for_matching_post_type_across_websites() -> None:
    service = _mocked_medium_service(Medium(id=9, platform_id=4, is_active=True, is_archived=False))
    service.repo.platform.return_value.category = "editorial"
    service.repo.reservation_by_key.return_value = None
    when = datetime(2026, 12, 3, 3)
    service.repo.reservations_for_window.return_value = [
        ("backlink_post", "published", datetime(2026, 12, 2, 16), 7),
        ("backlink_post", "planned", when, 7),
        ("backlink_post", "reserved", datetime(2026, 12, 2, 15, 59), 7),
        ("backlink_post", "cancelled", datetime(2026, 12, 3, 4), 7),
        ("random_post", "planned", when, 7),
    ]
    later = datetime(2026, 12, 3, 4)
    for target, offset in ((later, 1), (when, 2)):
        with pytest.raises(ConflictError) as blocked:
            service.reserve(9, 3, "backlink_post", target, "new-slot", planned_slot_offset=offset)
        assert blocked.value.code == "MEDIUM_POSTING_SLOT_EXISTS"
    service.db.add.assert_not_called()

    created = service.reserve(
        9, 3, "backlink_post", later, "new-slot", planned=True, planned_slot_offset=2,
    )
    assert created.scheduled_at == later and created.status == "planned"
    assert service.repo.reservations_for_window.call_args.kwargs["lock"] is True


@pytest.mark.mysql
def test_mysql_backfill_preserves_mixed_zero_and_unset_caps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, test_url = _get_isolated_test_url()
    engine = create_mysql_engine(settings=settings, url_override=test_url)
    migration = import_module("migrations.versions.20261203_0017_simplify_medium_posting_limits")
    table = f"test_medium_caps_{uuid4().hex}"
    monkeypatch.setattr(migration, "TABLE", table)
    try:
        with engine.connect() as db, Operations.context(MigrationContext.configure(db)):
            db.exec_driver_sql(f"""
                CREATE TABLE {table} (
                    id INT PRIMARY KEY,
                    backlink_posts_per_day INT, backlink_posts_per_week INT,
                    backlink_posts_per_month INT, random_posts_per_day INT,
                    random_posts_per_week INT, random_posts_per_month INT
                )
            """)
            try:
                db.exec_driver_sql(f"""
                    INSERT INTO {table} VALUES
                        (1, NULL, 4, NULL, NULL, NULL, 0),
                        (2, 1, 3, 7, NULL, NULL, NULL),
                        (3, NULL, NULL, NULL, 6, NULL, NULL)
                """)
                # Simulate a stopped MySQL migration after the first DDL commit.
                db.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN backlink_post_count INT")
                migration.upgrade()
                migration.upgrade()
                migrated = db.exec_driver_sql(f"""
                    SELECT backlink_post_count, backlink_post_frequency,
                           random_post_count, random_post_frequency
                    FROM {table} ORDER BY id
                """).all()
                assert migrated == [(4, "weekly", 0, "monthly"), (None, None, None, None),
                                    (None, None, 6, "daily")]
                migration.downgrade()
                migration.downgrade()
                assert db.exec_driver_sql(f"SELECT * FROM {table} ORDER BY id").all() == [
                    (1, None, 4, None, None, None, 0),
                    (2, 1, 3, 7, None, None, None),
                    (3, None, None, None, 6, None, None),
                ]
            finally:
                db.exec_driver_sql(f"DROP TABLE {table}")
    finally:
        engine.dispose()
