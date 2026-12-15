"""Publication dates use Manila calendar days. Stored naive timestamps are UTC."""

from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from app.models.base import ensure_utc, utc_now

MANILA = ZoneInfo("Asia/Manila")
ELIGIBLE_STATUSES = ("scheduled", "rescheduled", "upcoming")
MATCH_MAX_AGE = timedelta(days=7)
MATCH_REVIEW_MESSAGE = (
    "Review the match and refresh its source. A confirmed, current match is required "
    "at least one Manila calendar day after the publication date."
)


def match_reference(item: Any) -> dict[str, Any]:
    return {
        "source_item_id": item.id,
        "source_id": item.source_id,
        "content_hash": item.content_hash,
    }


def first_eligible_start(publication_at: datetime) -> datetime:
    local_day = ensure_utc(publication_at).astimezone(MANILA).date()
    midnight = datetime.combine(local_day + timedelta(days=1), time.min, tzinfo=MANILA)
    return midnight.astimezone(UTC).replace(tzinfo=None)


def eligible_match(
    match: Any, publication_at: datetime | None, *, now: datetime | None = None
) -> bool:
    if not publication_at or not match or match.status not in ELIGIBLE_STATUSES:
        return False
    kickoff = ensure_utc(match.starts_at)
    return bool(
        kickoff
        and kickoff > ensure_utc(now or utc_now())
        and kickoff.replace(tzinfo=None) >= first_eligible_start(publication_at)
    )


def fresh_match_record(retrieved_at: datetime | None, *, now: datetime | None = None) -> bool:
    checked = ensure_utc(retrieved_at)
    stamp = ensure_utc(now or utc_now())
    return bool(checked and stamp - MATCH_MAX_AGE <= checked <= stamp)
