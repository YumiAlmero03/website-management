from datetime import UTC, date, datetime

import pytest

from app.services.medium_scheduling import (
    MANILA,
    cadence_slots,
    cadence_window,
    calendar_period_window,
    publication_slot,
)


def test_calendar_bounds_are_philippine_days_weeks_and_months() -> None:
    sunday = date(2028, 2, 27)
    assert calendar_period_window(sunday, "daily") == (
        datetime(2028, 2, 26, 16),
        datetime(2028, 2, 27, 16),
    )
    assert calendar_period_window(sunday, "weekly") == (
        datetime(2028, 2, 20, 16),
        datetime(2028, 2, 27, 16),
    )
    assert calendar_period_window(sunday, "monthly") == (
        datetime(2028, 1, 31, 16),
        datetime(2028, 2, 29, 16),
    )
    assert cadence_window(
        datetime(2028, 2, 27, 15, 59, tzinfo=UTC), datetime(2028, 2, 27, 16), "weekly"
    ) == (datetime(2028, 2, 20, 16), datetime(2028, 3, 5, 16))


def test_weekly_cadence_spreads_slots_before_clipping() -> None:
    start, end = datetime(2026, 12, 6, 16), datetime(2026, 12, 13, 15, 59)
    all_slots = cadence_slots(3, "weekly", start, end, [], "backlink_post")
    assert all_slots == [
        (datetime(2026, 12, 8, tzinfo=MANILA), 0),
        (datetime(2026, 12, 10, tzinfo=MANILA), 0),
        (datetime(2026, 12, 12, tzinfo=MANILA), 0),
    ]
    assert (
        cadence_slots(3, "weekly", datetime(2026, 12, 10, 16), end, [], "backlink_post")
        == all_slots[2:]
    )


def test_monthly_cadence_uses_actual_month_lengths_across_boundary() -> None:
    slots = cadence_slots(
        4, "monthly", datetime(2028, 2, 18), datetime(2028, 3, 13), [], "random_post"
    )
    assert [day.date() for day, _ in slots] == [
        date(2028, 2, 19),
        date(2028, 2, 26),
        date(2028, 3, 4),
        date(2028, 3, 12),
    ]


def test_shared_active_allocations_consume_period_including_dates_outside_clip() -> None:
    start = datetime(2026, 12, 9, 16)
    end = datetime(2026, 12, 13, 15, 59)
    rows = [
        ("backlink_post", "planned", datetime(2026, 12, 7, 1), 2),
        ("backlink_post", "published", datetime(2026, 12, 13, 1), 3),
        ("backlink_post", "cancelled", datetime(2026, 12, 10, 1), 1),
        ("backlink_post", "failed", datetime(2026, 12, 11, 1), 1),
        ("random_post", "reserved", datetime(2026, 12, 12, 1), 1),
        ("backlink_post", "reserved", datetime(2026, 12, 13, 16), 4),
    ]
    assert cadence_slots(3, "weekly", start, end, rows, "backlink_post") == [
        (datetime(2026, 12, 10, tzinfo=MANILA), 0)
    ]
    assert cadence_slots(2, "weekly", start, end, rows, "backlink_post") == []


def test_daily_slots_consume_same_day_offsets_and_respect_batch_limit() -> None:
    start = datetime(2026, 12, 7, 16, tzinfo=UTC)
    end = datetime(2026, 12, 9, 15, 59)
    occupied = ("random_post", "reserved", datetime(2026, 12, 8, 1), 9)
    assert cadence_slots(3, "daily", start, end, [occupied], "random_post", limit=4) == [
        (datetime(2026, 12, 8, tzinfo=MANILA), 1),
        (datetime(2026, 12, 8, tzinfo=MANILA), 2),
        (datetime(2026, 12, 9, tzinfo=MANILA), 0),
        (datetime(2026, 12, 9, tzinfo=MANILA), 1),
    ]
    assert cadence_slots(0, "daily", start, end, [occupied], "random_post") == []


def test_publication_slot_prefers_site_times_and_skips_occupied_time() -> None:
    day = datetime(2026, 12, 8, tzinfo=MANILA)
    start, end = datetime(2026, 12, 7, 16), datetime(2026, 12, 8, 15, 59)
    assert publication_slot(day, 0, start, end) == datetime(2026, 12, 8, 1)
    occupied = [datetime(2026, 12, 8, 1, tzinfo=UTC)]
    assert publication_slot(day, 0, start, end, ["11:00", "09:00"], occupied=occupied) == datetime(
        2026, 12, 8, 3
    )
    assert publication_slot(day, 2, start, end, ["11:00", "09:00"]) == datetime(2026, 12, 8, 3, 45)


def test_publication_slot_honors_exact_clipped_times_without_moving_missed_slots() -> None:
    day = datetime(2026, 12, 8, tzinfo=MANILA)
    start, end = datetime(2026, 12, 8, 2), datetime(2026, 12, 8, 15, 59)
    assert publication_slot(day, 0, start, end) is None
    assert publication_slot(day, 0, start, end, ["09:00", "11:00"]) == datetime(2026, 12, 8, 3)
    assert publication_slot(day, 1, start, end, ["23:45"]) is None
    assert publication_slot(day, 0, start, datetime(2026, 12, 8, 2, 59), ["11:00"]) is None


def test_invalid_reversed_range_cannot_schedule_slots() -> None:
    first, second = datetime(2026, 12, 8, 1), datetime(2026, 12, 8, 2)
    assert cadence_slots(1, "daily", second, first, [], "random_post") == []
    with pytest.raises(ValueError, match="ends before"):
        cadence_window(second, first, "daily")


def test_daily_slot_can_use_remaining_time_on_start_day() -> None:
    day = datetime(2026, 12, 8, tzinfo=MANILA)
    start = datetime(2026, 12, 8, 5, 12, 30)
    end = datetime(2026, 12, 9, 15, 59)
    assert publication_slot(day, 0, start, end, allow_later_same_day=True) == datetime(
        2026, 12, 8, 5, 13
    )
    assert publication_slot(day, 1, start, end, allow_later_same_day=True) == datetime(
        2026, 12, 8, 5, 58
    )
    assert publication_slot(
        day, 0, start, end, occupied=[datetime(2026, 12, 8, 5, 13)], allow_later_same_day=True
    ) == datetime(2026, 12, 8, 5, 58)
    assert (
        publication_slot(day, 0, start, datetime(2026, 12, 8, 5, 12, 59), allow_later_same_day=True)
        is None
    )
    assert (
        publication_slot(day, 1, datetime(2026, 12, 8, 15, 45), end, allow_later_same_day=True)
        is None
    )
    assert (
        publication_slot(
            datetime(2026, 12, 7, tzinfo=MANILA), 0, start, end, allow_later_same_day=True
        )
        is None
    )
