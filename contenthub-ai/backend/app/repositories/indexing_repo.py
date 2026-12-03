from datetime import datetime

from sqlalchemy import LargeBinary, case, cast, func, select, update
from sqlalchemy.orm import Session

from app.models.automation import AutomationControl, AutomationJob
from app.models.indexing import IndexingHistory, IndexingJob
from app.models.website_content import WebsiteContent


def reset_mismatched_inspections(db: Session) -> None:
    """Invalidate cached results if the most recent inspection used a different URL."""
    inspected_url = (
        select(IndexingHistory.url)
        .where(
            IndexingHistory.website_content_id == WebsiteContent.id,
            IndexingHistory.outcome != "request_recorded",
        )
        .order_by(IndexingHistory.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    db.execute(
        update(WebsiteContent)
        .where(
            WebsiteContent.google_index_status.in_(
                ("indexed", "ready_to_request", "technical_issue", "failed", "unsupported_property")
            ),
            cast(func.trim(WebsiteContent.url), LargeBinary) != cast(inspected_url, LargeBinary),
        )
        .values(
            google_index_status="uninspected",
            google_index_verified_at=None,
            google_index_last_attempt_at=None,
            google_index_coverage_state=None,
            google_index_verdict=None,
            google_index_inspection_json=None,
        )
        .execution_options(synchronize_session=False)
    )
    db.commit()


MANAGED_RECHECK_PREFIX = "automation-recheck:"


def abandon_orphaned_recheck(
    db: Session, job: IndexingJob, *, now: datetime, allow_paused_release: bool = False,
    managed_schedules: bool = True,
) -> bool:
    """Release an idle native child when its owner is done or paused for manual work."""
    if job.status not in {"queued", "deferred"}:
        return False
    suffix = job.job_uuid.removeprefix(MANAGED_RECHECK_PREFIX)
    if suffix == job.job_uuid or not suffix.isdecimal():
        return False
    parent = db.get(AutomationJob, int(suffix), populate_existing=True)
    if parent is not None and parent.status not in {"cancelled", "completed", "failed", "blocked"}:
        if not allow_paused_release:
            return False
        control = db.get(AutomationControl, 1, populate_existing=True)
        if (
            managed_schedules and parent.status != "pending"
            and not (control is not None and control.paused)
        ):
            return False
    job.status = "cancelled"
    job.completed_at = now
    job.deferred_reason = None
    pending = job.content_ids_json[job.progress_count:]
    db.execute(
        update(WebsiteContent)
        .where(
            WebsiteContent.website_id == job.website_id,
            WebsiteContent.id.in_(pending),
            WebsiteContent.google_index_status == "queued",
        )
        .values(
            google_index_status=case(
                (WebsiteContent.google_index_verdict.in_(("NEUTRAL", "FAIL")), "not_indexed"),
                else_="uninspected",
            )
        )
    )
    return True
