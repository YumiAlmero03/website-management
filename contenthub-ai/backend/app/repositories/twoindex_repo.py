from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, aliased

from app.models.backlink_indexing import (
    BacklinkIndexingJob,
    BacklinkIndexingResult,
    BacklinkRecord,
)
from app.models.setting import ApplicationSetting
from app.schemas.backlink_indexing import RunBacklinkIndexingRequest

TWOINDEX_PROJECT_ID_KEY = "indexing.twoindex_project_id"
HELD_SUBMISSIONS = ("accepted", "already_submitted", "submitting", "verification_required")


class TwoIndexRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def project_id(self, *, lock: bool = False) -> int | None:
        stmt = select(ApplicationSetting).where(
            ApplicationSetting.setting_key == TWOINDEX_PROJECT_ID_KEY,
        )
        if lock:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        row = self.db.scalar(stmt)
        value = row.value_json if row is not None else None
        return value if type(value) is int and value > 0 else None

    def active_job(self) -> BacklinkIndexingJob | None:
        return self.db.scalar(
            select(BacklinkIndexingJob)
            .where(
                BacklinkIndexingJob.filters_json["mode"].as_string() == "twoindex",
                BacklinkIndexingJob.status.in_(("queued", "processing", "deferred")),
            )
            .limit(1)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    def backlinks(
        self,
        filters: RunBacklinkIndexingRequest,
        *,
        project_id: int,
        limit: int,
        now: datetime,
        skip_already_indexed: bool,
        busy_hashes: set[str],
    ) -> list[BacklinkRecord]:
        held = aliased(BacklinkIndexingResult)
        matching = select(held.id).where(
            held.referring_url_hash == BacklinkRecord.referring_url_hash,
            held.twoindex_project_id == project_id,
            or_(
                held.twoindex_status.in_(HELD_SUBMISSIONS),
                held.twoindex_retry_after_at > now,
            ),
        )
        stmt = (
            select(BacklinkRecord)
            .join(
                BacklinkIndexingResult,
                BacklinkIndexingResult.backlink_record_id == BacklinkRecord.id,
            )
            .where(
                BacklinkRecord.backlink_verification_status == "verified",
                BacklinkIndexingResult.http_accessible.is_(True),
                BacklinkIndexingResult.is_indexable.is_(True),
                ~matching.exists(),
            )
            .order_by(
                BacklinkRecord.published_at.is_(None),
                func.coalesce(BacklinkRecord.published_at, BacklinkRecord.created_at).desc(),
                BacklinkRecord.id.desc(),
            )
        )
        for column, value in (
            (BacklinkRecord.root_website_id, filters.website_id),
            (BacklinkRecord.medium_id, filters.medium_id),
            (BacklinkRecord.platform_key, filters.platform_key),
            (BacklinkRecord.backlink_tier, filters.backlink_tier),
            (BacklinkRecord.google_index_status, filters.google_index_status),
            (BacklinkRecord.indexnow_status, filters.indexnow_status),
        ):
            if value is not None:
                stmt = stmt.where(column == value)
        if skip_already_indexed:
            stmt = stmt.where(BacklinkRecord.google_index_status != "indexed")
        selected: list[BacklinkRecord] = []
        seen_hashes = set(busy_hashes)
        for record in self.db.scalars(stmt).yield_per(200):
            if record.referring_url_hash in seen_hashes:
                continue
            selected.append(record)
            seen_hashes.add(record.referring_url_hash)
            if len(selected) >= limit:
                break
        return selected

    def state(
        self, backlink_id: int, *, lock: bool = False,
    ) -> tuple[BacklinkRecord, BacklinkIndexingResult | None] | None:
        stmt = select(BacklinkRecord, BacklinkIndexingResult).outerjoin(
            BacklinkIndexingResult, BacklinkIndexingResult.backlink_record_id == BacklinkRecord.id,
        ).where(BacklinkRecord.id == backlink_id)
        if lock:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        row = self.db.execute(stmt).one_or_none()
        return (row[0], row[1]) if row is not None else None

    def job(self, job_id: int) -> BacklinkIndexingJob | None:
        return self.db.get(
            BacklinkIndexingJob, job_id, with_for_update=True, populate_existing=True,
        )
