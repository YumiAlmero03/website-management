"""Transactional storage for weekly plans and their planned publication slots."""

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.ai_generation_log import AiGenerationLog
from app.models.automation import AutomationJob
from app.models.base import utc_now_naive
from app.models.medium import Medium, MediumPlatform, WeeklyPlan
from app.models.medium import MediumReservation as Slot
from app.models.publishing import SocialProfileConnection
from app.models.social_post import SocialPost, SocialPostRevision
from app.models.social_profile import SocialProfile
from app.services.medium_scheduling import cadence_window


class WeeklyRepository:
    def __init__(self, db: Session):
        self.db = db

    def connections(self, medium_id: int):
        return {
            row.social_profile_id: row
            for row in self.db.scalars(
                select(SocialProfileConnection)
                .join(SocialProfile, SocialProfile.id == SocialProfileConnection.social_profile_id)
                .where(SocialProfile.medium_id == medium_id)
            )
        }

    def recent_output(self, provider_id: int) -> list[int]:
        return list(
            self.db.scalars(
                select(AiGenerationLog.measured_output_tokens)
                .where(
                    AiGenerationLog.ai_provider_id == provider_id,
                    AiGenerationLog.task_type == "weekly_social_batch",
                    AiGenerationLog.measured_output_tokens.is_not(None),
                )
                .order_by(AiGenerationLog.id.desc())
                .limit(8)
            )
        )

    def release_unwritten(
        self,
        start: datetime,
        end: datetime,
        website_id: int | None,
        medium_id: int | None,
        post_type: str | None,
    ) -> int:
        stmt = select(Slot).where(
            Slot.weekly_plan_id.is_not(None),
            Slot.social_post_id.is_(None),
            Slot.generation_approved_at.is_(None),
            Slot.scheduled_at.between(start, end),
        )
        if website_id:
            stmt = stmt.where(Slot.website_id == website_id)
        if medium_id:
            stmt = stmt.where(Slot.medium_id == medium_id)
        if post_type:
            stmt = stmt.where(Slot.post_type == post_type)
        rows = list(self.db.scalars(stmt.with_for_update()))
        for row in rows:
            self.db.delete(row)
        self.db.flush()
        return len(rows)

    def plan(self, start: datetime, end: datetime, scope: int) -> WeeklyPlan:
        # The caller holds AutomationControl until every reservation has its job.
        plan = self.db.scalar(
            select(WeeklyPlan)
            .where(
                WeeklyPlan.starts_at == start, WeeklyPlan.ends_at == end, WeeklyPlan.scope == scope
            )
            .with_for_update()
        )
        if not plan:
            plan = WeeklyPlan(starts_at=start, ends_at=end, scope=scope)
            self.db.add(plan)
            self.db.flush()
        return plan

    def capacity(self, medium_id: int, start: datetime, end: datetime):
        rows = list(
            self.db.scalars(
                select(Slot)
                .where(
                    Slot.medium_id == medium_id,
                    Slot.status.in_(("planned", "reserved", "published")),
                    func.coalesce(Slot.published_at, Slot.scheduled_at).between(start, end),
                )
                .with_for_update()
            )
        )
        # Some older posts predate reservations. Never charge a post twice.
        when = func.coalesce(SocialPost.published_at, SocialPost.scheduled_for)
        covered = (
            select(Slot.id)
            .where(
                Slot.social_post_id == SocialPost.id,
                Slot.status.in_(("planned", "reserved", "published")),
            )
            .exists()
        )
        for post in self.db.scalars(
            select(SocialPost)
            .join(SocialProfile, SocialProfile.id == SocialPost.social_profile_id)
            .where(
                SocialProfile.medium_id == medium_id,
                ~covered,
                when.between(start, end),
                SocialPost.status.not_in(("archived", "rejected")),
                SocialPost.publishing_status.not_in(("cancelled", "archived")),
            )
        ):
            rows.append(
                Slot(
                    website_id=post.website_id,
                    social_profile_id=post.social_profile_id,
                    scheduled_at=post.published_at or post.scheduled_for,
                    status="planned",
                    post_type="backlink_post"
                    if post.website_content_id or post.target_url_with_utm or post.source_url
                    else "random_post",
                )
            )
        return rows

    def keys(self, medium_id: int) -> set[str]:
        return set(
            self.db.scalars(
                select(Slot.idempotency_key).where(
                    Slot.medium_id == medium_id, Slot.idempotency_key.startswith("weekly_social:")
                )
            )
        )

    def add(self, slot: Slot) -> None:
        self.db.add(slot)

    def slots(self, ids: list[int], *, lock: bool = False) -> list[Slot]:
        stmt = (
            select(Slot).where(Slot.id.in_(ids), Slot.weekly_plan_id.is_not(None)).order_by(Slot.id)
        )
        if lock:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return list(self.db.scalars(stmt))

    def current(self, start: datetime, end: datetime, website_id: int | None):
        stmt = (
            select(Slot, SocialProfile, AutomationJob, SocialPost)
            .join(SocialProfile, SocialProfile.id == Slot.social_profile_id)
            .outerjoin(AutomationJob, AutomationJob.id == Slot.generation_job_id)
            .outerjoin(SocialPost, SocialPost.id == Slot.social_post_id)
            .where(
                Slot.weekly_plan_id.is_not(None),
                func.coalesce(
                    SocialPost.published_at, SocialPost.scheduled_for, Slot.scheduled_at
                ).between(start, end),
            )
        )
        if website_id:
            stmt = stmt.where(Slot.website_id == website_id)
        return self.db.execute(stmt).tuples().all()

    def editorial_jobs(self, start: datetime, end: datetime, scope: int):
        stmt = (
            select(AutomationJob)
            .join(WeeklyPlan, WeeklyPlan.editorial_job_id == AutomationJob.id)
            .where(
                WeeklyPlan.starts_at == start, WeeklyPlan.ends_at == end, WeeklyPlan.scope == scope
            )
        )
        return list(self.db.scalars(stmt))

    @staticmethod
    def _pending_proposal():
        # Expired, unapproved topics must not hold a source for subsequent weeks.
        return (
            (Slot.status == "planned")
            & Slot.social_post_id.is_(None)
            & Slot.social_proposal.is_not(None)
            & (Slot.generation_approved_at.is_not(None) | (Slot.scheduled_at > utc_now_naive()))
        )

    def proposed_backlinks(self, website_id: int):
        return (
            self.db.execute(
                select(Slot.id, MediumPlatform.key, Slot.social_proposal)
                .join(Medium, Medium.id == Slot.medium_id)
                .join(MediumPlatform, MediumPlatform.id == Medium.platform_id)
                .where(
                    Slot.website_id == website_id,
                    Slot.post_type == "backlink_post",
                    self._pending_proposal(),
                )
            )
            .tuples()
            .all()
        )

    def used_items(self, profile: int) -> set[int]:
        return set(
            self.db.scalars(
                select(Slot.source_item_id).where(
                    Slot.social_profile_id == profile,
                    Slot.source_item_id.is_not(None),
                    Slot.social_post_id.is_not(None) | self._pending_proposal(),
                )
            )
        )

    def duplicate(self, digest: str, account: str, scheduled_at: datetime) -> bool:
        start, end = cadence_window(scheduled_at, scheduled_at, "weekly")
        return (
            self.db.scalar(
                select(Slot.id)
                .where(
                    Slot.caption_hash == digest,
                    (Slot.account_key == account)
                    | ((Slot.scheduled_at >= start) & (Slot.scheduled_at < end)),
                )
                .limit(1)
            )
            is not None
        )

    def save(self, slot: Slot, post: SocialPost, digest: str, item_id: int | None) -> None:
        self.db.add(post)
        self.db.flush()
        self.db.add(
            SocialPostRevision(
                social_post_id=post.id,
                version_number=1,
                title=post.title,
                caption=post.caption,
                assembled_content=post.assembled_content,
                hashtags_json=post.hashtags_json,
                cta_text=post.cta_text,
                generation_model=post.generation_model,
                change_type="initial_generated",
            )
        )
        slot.social_post_id = post.id
        slot.generation_state = "pending_review"
        slot.generation_error = None
        slot.caption_hash = digest
        slot.source_item_id = item_id
        self.db.flush()
