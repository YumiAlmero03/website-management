from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.orm import Session

from app.repositories.daily_activity_repo import get_daily_counts
from app.schemas.daily_activity import DailyActivityResponse


def build_daily_activity(
    db: Session, *, timezone: str, website_id: int | None = None, category_id: int | None = None,
    now: datetime | None = None,
) -> DailyActivityResponse:
    try:
        zone = ZoneInfo(timezone)
    except ZoneInfoNotFoundError:
        zone = ZoneInfo("UTC")
    local = (now or datetime.now(UTC)).astimezone(zone)
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    return DailyActivityResponse(
        date=local.date(), timezone=zone.key,
        **get_daily_counts(
            db,
            start=start.astimezone(UTC).replace(tzinfo=None),
            end=end.astimezone(UTC).replace(tzinfo=None),
            website_id=website_id,
            category_id=category_id,
        ),
    )
