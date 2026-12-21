from __future__ import annotations

from datetime import datetime
from urllib.parse import urlsplit

from sqlalchemy import case, or_, select
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError
from app.models.content_approval import ContentApproval
from app.models.content_keyword import ContentKeyword
from app.models.editorial import (
    ArticlePublicationRecord,
    ArticlePublishingProfile,
    EditorialArticle,
    EditorialTopic,
)
from app.models.medium import (
    Medium,
    MediumManualTask,
    MediumPlatform,
    MediumReservation,
    WebsiteMediumAssignment,
)
from app.models.platform import Platform
from app.models.publishing import PublicationRecord
from app.models.social_post import SocialPost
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

    def existing_social_medium(
        self,
        platform_id: int,
        *,
        exclude_id: int | None = None,
        lock: bool = False,
    ) -> Medium | None:
        stmt = (
            select(Medium)
            .where(
                Medium.platform_id == platform_id,
                Medium.is_archived.is_(False),
            )
            .order_by(Medium.is_active.desc(), Medium.id.asc())
            .limit(1)
        )
        if exclude_id is not None:
            stmt = stmt.where(Medium.id != exclude_id)
        if lock:
            stmt = stmt.with_for_update()
        return self.db.scalar(stmt)

    def create_for_legacy_profile(
        self,
        *,
        category: str,
        platform_key: str,
        account_name: str,
        profile_url: str | None,
        website_id: int,
        is_active: bool = True,
    ) -> Medium:
        """Associate a new native profile in its caller's transaction.

        For Social platforms, always reuse the single shared Medium for that platform
        across all websites instead of auto-creating per-website duplicate Mediums.
        """
        key = platform_key.strip().lower()
        if category == "social":
            key = {"custom_social": "custom", "x": "twitter", "x_twitter": "twitter"}.get(key, key)
        platform = self.platform_by_key(category, key)
        if platform is None:
            raise NotFoundError("Medium platform not found for the publishing profile.")

        if category == "social":
            existing = self.existing_social_medium(platform.id, lock=True)
            if existing is not None:
                if self.assignment(existing.id, website_id, lock=True) is None:
                    self.db.add(
                        WebsiteMediumAssignment(medium_id=existing.id, website_id=website_id)
                    )
                    self.db.flush()
                return existing

        url = (profile_url or "").strip()
        try:
            parts = urlsplit(url)
            valid_url = (
                parts.scheme in {"http", "https"}
                and bool(parts.hostname)
                and parts.username is None
                and parts.password is None
            )
        except ValueError:
            valid_url = False
        medium = Medium(
            platform_id=platform.id,
            account_name=platform.name if category == "social" else account_name,
            profile_url=None if category == "social" else (url if valid_url else None),
            is_active=is_active and platform.is_active,
        )
        self.db.add(medium)
        self.db.flush()
        self.db.add(WebsiteMediumAssignment(medium_id=medium.id, website_id=website_id))
        return medium

    def platforms(self, category: str | None) -> list[MediumPlatform]:
        stmt = select(MediumPlatform)
        if category is not None:
            stmt = stmt.where(MediumPlatform.category == category)
        return list(self.db.scalars(stmt.order_by(MediumPlatform.category, MediumPlatform.name)))

    def website_ids(self, website_ids: set[int]) -> set[int]:
        return set(self.db.scalars(select(Website.id).where(Website.id.in_(website_ids))))

    def active_website_ids(self) -> list[int]:
        return list(
            self.db.scalars(
                select(Website.id).where(Website.status == "active").order_by(Website.id)
            )
        )

    def website_status(self, website_id: int) -> str | None:
        return self.db.scalar(select(Website.status).where(Website.id == website_id))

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
                select(Website.id)
                .where(
                    Website.id == website_id,
                    Website.status == "active",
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

    def latest_published_at_for_profile(self, profile_id: int) -> datetime | None:
        stmt = (
            select(ArticlePublicationRecord.published_at)
            .where(
                ArticlePublicationRecord.profile_id == profile_id,
                ArticlePublicationRecord.status == "published",
            )
            .order_by(ArticlePublicationRecord.published_at.desc())
            .limit(1)
        )
        return self.db.scalar(stmt)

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
                ContentApproval.exclude_from_backlinks.is_(False),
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
        exclude_key_prefix: str | None = None,
        exclude_reservation_id: int | None = None,
        social_profile_id: int | None = None,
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
        if social_profile_id is not None:
            stmt = stmt.where(
                (MediumReservation.social_profile_id == social_profile_id)
                | MediumReservation.social_profile_id.is_(None)
            )
        if exclude_key_prefix:
            stmt = stmt.where(~MediumReservation.idempotency_key.startswith(exclude_key_prefix))
        if exclude_reservation_id is not None:
            stmt = stmt.where(MediumReservation.id != exclude_reservation_id)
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
        *,
        lock: bool = False,
    ) -> MediumReservation | None:
        stmt = select(MediumReservation).where(
            MediumReservation.medium_id == medium_id,
            MediumReservation.idempotency_key == key,
        )
        if lock:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self.db.scalar(stmt)

    def active_reservations_by_key_prefix(
        self,
        medium_id: int,
        prefix: str,
    ) -> list[MediumReservation]:
        stmt = (
            select(MediumReservation)
            .where(
                MediumReservation.medium_id == medium_id,
                MediumReservation.idempotency_key.startswith(prefix),
                MediumReservation.status.in_(("planned", "reserved")),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return list(self.db.scalars(stmt))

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

    def all_mediums_with_platforms(self) -> list[tuple[Medium, MediumPlatform]]:
        stmt = select(Medium, MediumPlatform).join(
            MediumPlatform,
            MediumPlatform.id == Medium.platform_id,
        )
        return list(self.db.execute(stmt).tuples())

    def website_names(self) -> dict[int, str]:
        rows = self.db.execute(select(Website.id, Website.name)).all()
        return {int(site_id): str(name) for site_id, name in rows}

    def published_article_records(
        self,
    ) -> list[
        tuple[
            ArticlePublicationRecord,
            EditorialArticle,
            EditorialTopic,
            ArticlePublishingProfile | None,
        ]
    ]:
        stmt = (
            select(
                ArticlePublicationRecord,
                EditorialArticle,
                EditorialTopic,
                ArticlePublishingProfile,
            )
            .join(EditorialArticle, EditorialArticle.id == ArticlePublicationRecord.article_id)
            .join(EditorialTopic, EditorialTopic.id == EditorialArticle.topic_id)
            .outerjoin(
                ArticlePublishingProfile,
                ArticlePublishingProfile.id == ArticlePublicationRecord.profile_id,
            )
            .where(ArticlePublicationRecord.status == "published")
            .order_by(
                ArticlePublicationRecord.published_at.desc(),
                ArticlePublicationRecord.id.desc(),
            )
        )
        return list(self.db.execute(stmt).tuples())

    def published_articles_without_records(
        self,
        exclude_article_ids: set[int],
    ) -> list[tuple[EditorialArticle, EditorialTopic, MediumReservation | None]]:
        stmt = (
            select(EditorialArticle, EditorialTopic, MediumReservation)
            .join(EditorialTopic, EditorialTopic.id == EditorialArticle.topic_id)
            .outerjoin(MediumReservation, MediumReservation.id == EditorialTopic.reservation_id)
            .where(EditorialArticle.status == "published")
        )
        if exclude_article_ids:
            stmt = stmt.where(~EditorialArticle.id.in_(exclude_article_ids))
        stmt = stmt.order_by(EditorialArticle.updated_at.desc(), EditorialArticle.id.desc())
        return list(self.db.execute(stmt).tuples())

    def published_social_posts(self) -> list[tuple[SocialPost, SocialProfile, Platform]]:
        stmt = (
            select(SocialPost, SocialProfile, Platform)
            .join(SocialProfile, SocialProfile.id == SocialPost.social_profile_id)
            .join(Platform, Platform.id == SocialPost.platform_id)
            .where(SocialPost.publishing_status.in_(("published", "manually_published")))
            .order_by(SocialPost.published_at.desc(), SocialPost.id.desc())
        )
        return list(self.db.execute(stmt).tuples())

    def published_social_records(self) -> list[tuple[PublicationRecord, SocialProfile | None]]:
        stmt = (
            select(PublicationRecord, SocialProfile)
            .outerjoin(SocialProfile, SocialProfile.id == PublicationRecord.social_profile_id)
            .where(PublicationRecord.outcome.in_(("published", "manually_published")))
            .order_by(PublicationRecord.published_at.desc(), PublicationRecord.id.desc())
        )
        return list(self.db.execute(stmt).tuples())

    def completed_manual_tasks(
        self,
    ) -> list[tuple[MediumManualTask, MediumReservation, Medium, MediumPlatform]]:
        stmt = (
            select(MediumManualTask, MediumReservation, Medium, MediumPlatform)
            .join(MediumReservation, MediumReservation.id == MediumManualTask.reservation_id)
            .join(Medium, Medium.id == MediumReservation.medium_id)
            .join(MediumPlatform, MediumPlatform.id == Medium.platform_id)
            .where(MediumReservation.status == "published")
            .order_by(MediumReservation.published_at.desc(), MediumManualTask.id.desc())
        )
        return list(self.db.execute(stmt).tuples())
