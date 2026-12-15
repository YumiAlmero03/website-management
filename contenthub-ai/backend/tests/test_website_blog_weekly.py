from datetime import date, time, timedelta

from app.models.base import ensure_utc
from app.schemas.blog_generation import BlogGenerationSettings
from app.services.editorial.weekly_blog_service import MANILA, planned_times


def test_daily_and_weekly_publication_targets_use_manila_time() -> None:
    monday = date(2026, 12, 14)
    daily = planned_times(monday, BlogGenerationSettings(posts=1, frequency="daily"))
    assert len(daily) == 7
    assert [ensure_utc(stamp).astimezone(MANILA).date() for stamp in daily] == [
        monday + timedelta(days=offset) for offset in range(7)
    ]
    assert all(ensure_utc(stamp).astimezone(MANILA).time() == time(9) for stamp in daily)
    assert len(planned_times(monday, BlogGenerationSettings(posts=3, frequency="weekly"))) == 3


def test_monthly_targets_do_not_restart_at_each_week_boundary() -> None:
    config = BlogGenerationSettings(posts=4, frequency="monthly")
    monday = date(2026, 11, 30)
    month_slots = [
        stamp
        for offset in range(5)
        for stamp in planned_times(monday + timedelta(weeks=offset), config)
        if ensure_utc(stamp).astimezone(MANILA).month == 12
    ]
    assert len(set(month_slots)) == len(month_slots) == 4
