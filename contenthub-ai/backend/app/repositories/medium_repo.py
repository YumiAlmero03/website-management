from __future__ import annotations

from datetime import datetime
from urllib.parse import urlsplit

from sqlalchemy import case, or_, select
from sqlalchemy.orm import Session

from app.models.content_approval import ContentApproval
from app.models.content_keyword import ContentKeyword
from app.models.editorial import ArticlePublishingProfile
from app.models.medium import (
    Medium,
    MediumManualTask,
    MediumPlatform,
    MediumReservation,
    WebsiteMediumAssignment,
)
from app.models.platform import Platform
from app.models.social_profile import SocialProfile
from app.models.website import Website
from app.models.website_content import WebsiteContent


class MediumRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def platform(self, platform_id: int, *, lock: bool = False) -> MediumPlatform | None:
        stmt = select(MediumPlatform).where(MediumPlatform.id == platform_id)
        if lock:
            stmt = stmt.with_for_update(read=True).execution_options(populate_existing=True)
        return self.db.scalar(stmt)

    def platform_by_key(self, category: str, key: str) -> MediumPlatform | None:
        return self.db.scalar(
            select(MediumPlatform).where(
                MediumPlatform.category == category,
                MediumPlatform.key == key,
            )
        )

    def platforms(self, category: str | None) -> list[MediumPlatform]:
        stmt = select(MediumPlatform)
        if category is not None:
            stmt = stmt.where(MediumPlatform.category == category)
        return list(self.db.scalars(stmt.order_by(MediumPlatform.category, MediumPlatform.name)))

    def website_ids(self, website_ids: set[int]) -> set[int]:
        return set(self.db.scalars(select(Website.id).where(Website.id.in_(website_ids))))

    def mediums(
        self,
        *,
        category: str | None,
        website_id: int | None,
        search: str | None,
        include_archived: bool,
        is_active: bool | None,
    ) -> list[tuple[Medium, MediumPlatform]]:
        stmt = select(Medium, MediumPlatform).join(
            MediumPlatform,
            MediumPlatform.id == Medium.platform_id,
        )
        if not include_archived:
            stmt = stmt.where(Medium.is_archived.is_(False))
        if category is not None:
            stmt = stmt.where(MediumPlatform.category == category)
        if is_active is not None:
            stmt = stmt.where(Medium.is_active.is_(is_active))
        if search:
            stmt = stmt.where(
                or_(
                    Medium.account_name.icontains(search, autoescape=True),
                    MediumPlatform.name.icontains(search, autoescape=True),
                    Medium.notes.icontains(search, autoescape=True),
                )
            )
        if website_id is not None:
            stmt = stmt.where(
                select(WebsiteMediumAssignment.medium_id)
                .where(
                    WebsiteMediumAssignment.medium_id == Medium.id,
                    WebsiteMediumAssignment.website_id == website_id,
                )
                .exists(),
            )
        return list(self.db.execute(stmt.order_by(Medium.account_name, Medium.id)).tuples())

    def medium(self, medium_id: int, *, lock: bool = False) -> Medium | None:
        stmt = select(Medium).where(Medium.id == medium_id)
        if lock:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self.db.scalar(stmt)

    def assignments(
        self,
        medium_id: int,
        *,
        lock: bool = False,
    ) -> list[WebsiteMediumAssignment]:
        stmt = (
            select(WebsiteMediumAssignment)
            .where(WebsiteMediumAssignment.medium_id == medium_id)
            .order_by(WebsiteMediumAssignment.website_id)
        )
        if lock:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return list(self.db.scalars(stmt))

    def assignment(
        self,
        medium_id: int,
        website_id: int,
        *,
        lock: bool = False,
    ) -> WebsiteMediumAssignment | None:
        stmt = select(WebsiteMediumAssignment).where(
            WebsiteMediumAssignment.medium_id == medium_id,
            WebsiteMediumAssignment.website_id == website_id,
        )
        if lock:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self.db.scalar(stmt)

    def social_profile(
        self,
        profile_id: int,
        *,
        lock: bool = False,
    ) -> tuple[SocialProfile, Platform] | None:
        stmt = (
            select(SocialProfile, Platform)
            .join(
                Platform,
                Platform.id == SocialProfile.platform_id,
            )
            .where(SocialProfile.id == profile_id)
        )
        if lock:
            stmt = stmt.with_for_update(of=SocialProfile).execution_options(populate_existing=True)
        return self.db.execute(stmt).tuples().one_or_none()

    def social_profiles(self, medium_id: int) -> list[tuple[SocialProfile, Platform]]:
        stmt = (
            select(SocialProfile, Platform)
            .join(
                Platform,
                Platform.id == SocialProfile.platform_id,
            )
            .where(SocialProfile.medium_id == medium_id)
            .order_by(SocialProfile.id)
        )
        return list(self.db.execute(stmt).tuples())

    def editorial_profiles(self, medium_id: int) -> list[ArticlePublishingProfile]:
        stmt = (
            select(ArticlePublishingProfile)
            .where(ArticlePublishingProfile.medium_id == medium_id)
            .order_by(ArticlePublishingProfile.id)
        )
        return list(self.db.scalars(stmt))

    def approval_matches(self, website_id: int, target_url: str) -> bool:
        exact_urls = {target_url}
        components = urlsplit(target_url)
        if components.path in {"", "/"}:
            exact_urls.update(components._replace(path=path).geturl() for path in ("", "/"))
        stmt = (
            select(WebsiteContent.url)
            .join(ContentApproval, ContentApproval.website_content_id == WebsiteContent.id)
            .join(ContentKeyword, ContentKeyword.website_content_id == WebsiteContent.id)
            .where(
                WebsiteContent.website_id == website_id,
                WebsiteContent.is_excluded.is_(False),
                WebsiteContent.extraction_status == "extracted",
                WebsiteContent.url.in_(exact_urls),
                WebsiteContent.content_hash == ContentApproval.submitted_content_hash,
                ContentApproval.status == "approved",
                ContentKeyword.approval_status == "approved",
                ContentKeyword.focus_keyphrase != "",
            )
        )
        # MySQL's case-insensitive collation applies to the SQL lookup. The URL
        # path remains case-sensitive when resolving the actual approved page.
        return any(url in exact_urls for url in self.db.scalars(stmt))

    def reservations_for_window(
        self,
        medium_id: int,
        start: datetime,
        end: datetime,
        *,
        lock: bool = False,
    ) -> list[tuple[str, str, datetime, int]]:
        # The reservation date consumes capacity until publication. A published
        # slot instead counts on the verified or administrator-reported publish date.
        effective_at = case(
            (MediumReservation.status == "published", MediumReservation.published_at),
            else_=MediumReservation.scheduled_at,
        )
        stmt = select(
            MediumReservation.post_type,
            MediumReservation.status,
            effective_at,
            MediumReservation.website_id,
        ).where(MediumReservation.medium_id == medium_id, effective_at >= start, effective_at < end)
        if lock:
            stmt = stmt.with_for_update()
        return list(self.db.execute(stmt).tuples())

    def reservations(
        self,
        medium_id: int,
        website_id: int | None,
        limit: int,
    ) -> list[MediumReservation]:
        stmt = select(MediumReservation).where(MediumReservation.medium_id == medium_id)
        if website_id is not None:
            stmt = stmt.where(MediumReservation.website_id == website_id)
        return list(
            self.db.scalars(
                stmt.order_by(
                    MediumReservation.scheduled_at.desc(), MediumReservation.id.desc()
                ).limit(limit),
            )
        )

    def reservation(
        self,
        medium_id: int,
        reservation_id: int,
        *,
        lock: bool = False,
    ) -> MediumReservation | None:
        stmt = select(MediumReservation).where(
            MediumReservation.medium_id == medium_id,
            MediumReservation.id == reservation_id,
        )
        if lock:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self.db.scalar(stmt)

    def reservation_by_key(
        self,
        medium_id: int,
        key: str,
    ) -> MediumReservation | None:
        stmt = (
            select(MediumReservation)
            .where(
                MediumReservation.medium_id == medium_id,
                MediumReservation.idempotency_key == key,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return self.db.scalar(stmt)

    def manual_task(
        self,
        task_id: int,
    ) -> tuple[MediumManualTask, MediumReservation] | None:
        stmt = (
            select(MediumManualTask, MediumReservation)
            .join(
                MediumReservation,
                MediumReservation.id == MediumManualTask.reservation_id,
            )
            .where(MediumManualTask.id == task_id)
        )
        return self.db.execute(stmt).tuples().one_or_none()

    def manual_task_by_reservation(self, reservation_id: int) -> MediumManualTask | None:
        return self.db.scalar(
            select(MediumManualTask)
            .where(MediumManualTask.reservation_id == reservation_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    def manual_tasks(
        self,
        *,
        medium_id: int | None,
        website_id: int | None,
        status: str | None,
        limit: int,
    ) -> list[tuple[MediumManualTask, MediumReservation, Medium]]:
        stmt = (
            select(MediumManualTask, MediumReservation, Medium)
            .join(MediumReservation, MediumReservation.id == MediumManualTask.reservation_id)
            .join(Medium, Medium.id == MediumReservation.medium_id)
        )
        if medium_id is not None:
            stmt = stmt.where(Medium.id == medium_id)
        if website_id is not None:
            stmt = stmt.where(MediumReservation.website_id == website_id)
        if status is not None:
            accepted = (
                ("planned", "reserved")
                if status == "pending"
                else ("published",)
                if status == "completed"
                else ("cancelled", "failed")
            )
            stmt = stmt.where(MediumReservation.status.in_(accepted))
        stmt = stmt.order_by(MediumReservation.scheduled_at.desc(), MediumManualTask.id.desc())
        return list(self.db.execute(stmt.limit(limit)).tuples())
