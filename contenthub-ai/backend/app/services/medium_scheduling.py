from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.models.base import ensure_utc

MANILA = ZoneInfo("Asia/Manila")
DAY = timedelta(days=1)
_ACTIVE_STATUSES = {"planned", "reserved", "published"}
_SLOT_INTERVAL = timedelta(minutes=45)


def _utc_naive(instant: datetime) -> datetime:
    return ensure_utc(instant).replace(tzinfo=None)


def _local_day(instant: datetime) -> date:
    return ensure_utc(instant).astimezone(MANILA).date()


def _local_midnight(day: date) -> datetime:
    return datetime.combine(day, time.min, MANILA)


def _calendar_days(day: date, frequency: str) -> tuple[date, date]:
    if frequency == "daily":
        return day, day + DAY
    if frequency == "weekly":
        monday = day - DAY * day.weekday()
        return monday, monday + DAY * 7
    if frequency == "monthly":
        first = day.replace(day=1)
        following = (first.replace(day=28) + DAY * 4).replace(day=1)
        return first, following
    raise ValueError("Posting frequency must be daily, weekly, or monthly.")


def calendar_period_window(day: date, frequency: str) -> tuple[datetime, datetime]:
    """Return UTC-naive bounds for the Philippine calendar period containing day."""
    first, following = _calendar_days(day, frequency)
    return _utc_naive(_local_midnight(first)), _utc_naive(_local_midnight(following))


def cadence_window(start: datetime, end: datetime, frequency: str) -> tuple[datetime, datetime]:
    """Widen an inclusive planning range to include all touched quota periods."""
    if _utc_naive(end) < _utc_naive(start):
        raise ValueError("The planning range ends before it starts.")
    first, _ = calendar_period_window(_local_day(start), frequency)
    _, following = calendar_period_window(_local_day(end), frequency)
    return first, following


def cadence_slots(
    count: int,
    frequency: str,
    start: datetime,
    end: datetime,
    rows: Iterable[tuple[str, str, datetime, int]],
    post_type: str,
    *,
    limit: int = 100,
    max_per_day: int | None = None,
    respect_all_post_types_per_day: bool = False,
) -> list[tuple[datetime, int]]:
    """Return Philippine midnights and per-day offsets for unused publishing slots.

    Distribute the target over the full period first. A clipped range can select
    its own dates without moving missed targets onto subsequent days. Allocations
    from other websites count toward the shared period even outside the range.
    """
    first_day, last_day = _local_day(start), _local_day(end)
    period_start, period_end = _calendar_days(first_day, frequency)
    if count <= 0 or limit <= 0 or _utc_naive(end) < _utc_naive(start):
        return []

    day_usage: Counter[date] = Counter()
    all_day_usage: Counter[date] = Counter()
    for kind, status, instant, _website_id in rows:
        if status in _ACTIVE_STATUSES:
            local_d = _local_day(instant)
            all_day_usage[local_d] += 1
            if kind == post_type:
                day_usage[local_d] += 1

    slots: list[tuple[datetime, int]] = []
    while period_start <= last_day and len(slots) < limit:
        days_in_period = (period_end - period_start).days
        used = sum(day_usage[period_start + DAY * index] for index in range(days_in_period))
        remaining = min(max(0, count - used), limit - len(slots))
        first_index = (max(first_day, period_start) - period_start).days
        last_index = (min(last_day, period_end - DAY) - period_start).days
        if max_per_day is not None or respect_all_post_types_per_day:
            cap = max_per_day if max_per_day is not None else count
            eligible_days = [
                period_start + DAY * index
                for index in range(first_index, last_index + 1)
                if (all_day_usage if respect_all_post_types_per_day else day_usage)[
                    period_start + DAY * index
                ]
                < cap
            ]
            total_eligible = len(eligible_days)
            if total_eligible and remaining > 0:
                target = min(remaining, total_eligible * cap) if frequency != "daily" else remaining
                for pos, day in enumerate(eligible_days):
                    if not remaining:
                        break
                    used_for_day = (
                        all_day_usage[day] if respect_all_post_types_per_day else day_usage[day]
                    )
                    if frequency == "daily":
                        wanted = min(max(0, cap - used_for_day), remaining)
                    else:
                        before = (pos * target + total_eligible // 2) // total_eligible
                        after = ((pos + 1) * target + total_eligible // 2) // total_eligible
                        wanted = min(max(0, after - before), max(0, cap - used_for_day), remaining)
                    if wanted:
                        midnight = _local_midnight(day)
                        offset_base = (
                            all_day_usage[day]
                            if respect_all_post_types_per_day
                            else day_usage[day]
                        )
                        slots.extend((midnight, offset_base + offset) for offset in range(wanted))
                        day_usage[day] += wanted
                        all_day_usage[day] += wanted
                        remaining -= wanted
        else:
            for index in range(first_index, last_index + 1):
                if not remaining:
                    break
                day = period_start + DAY * index
                # Rounded cumulative targets place one slot near each interval's midpoint.
                before = (index * count + days_in_period // 2) // days_in_period
                after = ((index + 1) * count + days_in_period // 2) // days_in_period
                used_today = day_usage[day]
                available = min(max(0, after - before - used_today), remaining)
                if available:
                    midnight = _local_midnight(day)
                    slots.extend((midnight, used_today + offset) for offset in range(available))
                    remaining -= available
        if period_end > last_day:
            break
        period_start, period_end = _calendar_days(period_end, frequency)
    return slots


def _first_unoccupied_interval(
    floor: datetime,
    deadline: datetime,
    occupied_utc: set[datetime],
) -> datetime | None:
    for step in (timedelta(minutes=15), timedelta(minutes=5), timedelta(minutes=1)):
        probe = floor
        while probe <= deadline:
            if probe not in occupied_utc:
                return probe
            probe += step
    return None


def publication_slot(
    day: datetime,
    offset: int,
    start: datetime,
    end: datetime,
    preferred_times: Sequence[str] = (),
    *,
    occupied: Iterable[datetime] = (),
    allow_later_same_day: bool = False,
) -> datetime | None:
    """Place a date's slot at a preferred Philippine time inside the exact UTC range."""
    if offset < 0:
        return None
    local_day = day.date()
    times: set[time] = set()
    for value in preferred_times:
        try:
            hour, minute = value.split(":")
            times.add(time(int(hour), int(minute)))
        except ValueError:
            continue
    candidates = [
        datetime.combine(local_day, choice, MANILA) for choice in sorted(times or {time(9)})
    ]
    preferred_count = len(candidates)
    instant = candidates[-1]
    while instant + _SLOT_INTERVAL < _local_midnight(local_day + DAY):
        instant += _SLOT_INTERVAL
        candidates.append(instant)
    start, end = _utc_naive(start), _utc_naive(end)
    deadline = min(end, _utc_naive(_local_midnight(local_day + DAY)) - timedelta(seconds=1))
    occupied_utc = {_utc_naive(instant) for instant in occupied}
    skipped_occupied = False
    for index, local in enumerate(candidates[offset:], start=offset):
        instant_utc = _utc_naive(local)
        if instant_utc < start:
            # Try a later configured time without moving an expired slot.
            if index + 1 >= preferred_count:
                break
            continue
        if instant_utc > end:
            break
        if instant_utc not in occupied_utc:
            return instant_utc
        skipped_occupied = True

    if skipped_occupied and not (allow_later_same_day and _local_day(start) == local_day):
        first_valid = next(
            (
                _utc_naive(local)
                for local in candidates
                if start <= _utc_naive(local) <= deadline
            ),
            None,
        )
        if first_valid is not None:
            return _first_unoccupied_interval(first_valid, deadline, occupied_utc)
        return None

    if not allow_later_same_day or _local_day(start) != local_day:
        return None

    candidate_floor = start.replace(second=0, microsecond=0)
    if candidate_floor < start:
        candidate_floor += timedelta(minutes=1)
    # The next Philippine midnight belongs to the next day's target.
    if offset > (deadline - candidate_floor) // _SLOT_INTERVAL:
        if skipped_occupied:
            return _first_unoccupied_interval(candidate_floor, deadline, occupied_utc)
        return None
    candidate = candidate_floor + offset * _SLOT_INTERVAL
    while candidate <= deadline:
        if candidate not in occupied_utc:
            return candidate
        skipped_occupied = True
        candidate += _SLOT_INTERVAL
    if skipped_occupied:
        return _first_unoccupied_interval(candidate_floor, deadline, occupied_utc)
    return None
