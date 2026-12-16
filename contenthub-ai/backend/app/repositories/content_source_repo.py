from __future__ import annotations

from datetime import datetime

from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.orm import Session

from app.models.base import ensure_utc
from app.models.content_source import (
    ContentSource,
    ContentSourceItem,
    ContentSourceMedium,
    ContentSourceWebsite,
    SportsScheduleItem,
)
from app.models.editorial import EditorialArticle
from app.models.medium import Medium
from app.models.website import Website
from app.services.match_eligibility import ELIGIBLE_STATUSES, first_eligible_start


def source_for_website(website_id: int) -> ColumnElement[bool]:
    assignments = select(ContentSourceWebsite.source_id).where(
        ContentSourceWebsite.source_id == ContentSource.id
    )
    return or_(
        ~assignments.exists(),
        assignments.where(ContentSourceWebsite.website_id == website_id).exists(),
    )


class SQLAlchemyContentSourceRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get(self, source_id: int, *, lock: bool = False) -> ContentSource | None:
        return self.db.get(ContentSource, source_id, populate_existing=lock, with_for_update=lock)

    def list_sources(
        self,
        website_id: int | None = None,
        *,
        source_type: str | None = None,
        active_only: bool = False,
        unrestricted_medium: bool = False,
    ) -> list[ContentSource]:
        statement = select(ContentSource)
        if website_id is not None:
            site_filter = select(Website.id).where(Website.id == website_id)
            if active_only:
                site_filter = site_filter.where(Website.status == "active")
            statement = statement.where(site_filter.exists(), source_for_website(website_id))
        if unrestricted_medium:
            statement = statement.where(
                ~select(ContentSourceMedium.source_id)
                .where(ContentSourceMedium.source_id == ContentSource.id)
                .exists()
            )
        if source_type is not None:
            statement = statement.where(ContentSource.source_type == source_type)
        if active_only:
            statement = statement.where(
                ContentSource.is_active.is_(True), ContentSource.archived_at.is_(None)
            ).order_by(ContentSource.last_checked_at, ContentSource.id)
        else:
            statement = statement.order_by(ContentSource.name, ContentSource.id)
        return list(self.db.scalars(statement))

    def active_website_ids(self) -> list[int]:
        return list(
            self.db.scalars(
                select(Website.id).where(Website.status == "active").order_by(Website.id)
            )
        )

    def assignments(
        self, source_ids: list[int]
    ) -> tuple[dict[int, list[int]], dict[int, list[int]]]:
        websites: dict[int, list[int]] = {source_id: [] for source_id in source_ids}
        mediums = {source_id: [] for source_id in source_ids}
        if source_ids:
            for source_id, site_id in self.db.execute(
                select(ContentSourceWebsite.source_id, ContentSourceWebsite.website_id)
                .where(ContentSourceWebsite.source_id.in_(source_ids))
                .order_by(ContentSourceWebsite.source_id, ContentSourceWebsite.website_id)
            ).tuples():
                websites[source_id].append(site_id)
            for source_id, medium_id in self.db.execute(
                select(ContentSourceMedium.source_id, ContentSourceMedium.medium_id)
                .where(ContentSourceMedium.source_id.in_(source_ids))
                .order_by(ContentSourceMedium.source_id, ContentSourceMedium.medium_id)
            ).tuples():
                mediums[source_id].append(medium_id)
        return websites, mediums

    def website_ids_exist(self, website_ids: list[int]) -> bool:
        if not website_ids:
            return True
        existing = set(self.db.scalars(select(Website.id).where(Website.id.in_(website_ids))))
        return existing == set(website_ids)

    def medium_ids_exist(self, medium_ids: list[int]) -> bool:
        if not medium_ids:
            return True
        existing = set(self.db.scalars(select(Medium.id).where(Medium.id.in_(medium_ids))))
        return existing == set(medium_ids)

    def save_assignments(
        self, source: ContentSource, website_ids: list[int], medium_ids: list[int]
    ) -> None:
        self.db.add(source)
        self.db.flush()
        for model in (ContentSourceWebsite, ContentSourceMedium):
            for row in self.db.scalars(select(model).where(model.source_id == source.id)):
                self.db.delete(row)
        self.db.flush()
        self.db.add_all(
            ContentSourceWebsite(source_id=source.id, website_id=website_id)
            for website_id in website_ids
        )
        self.db.add_all(
            ContentSourceMedium(source_id=source.id, medium_id=medium_id)
            for medium_id in medium_ids
        )

    def assigned(self, source_id: int, website_id: int, *, lock: bool = False) -> bool:
        site_status = self.db.scalar(select(Website.status).where(Website.id == website_id))
        if site_status != "active":
            return False
        statement = select(ContentSource.id).where(
            ContentSource.id == source_id,
            ContentSource.is_active.is_(True),
            ContentSource.archived_at.is_(None),
            source_for_website(website_id),
        )
        if lock:
            statement = statement.with_for_update()
        return self.db.scalar(statement) is not None

    def current_sports_items(
        self, source_id: int, last_success: datetime
    ) -> list[ContentSourceItem]:
        return list(self.db.scalars(select(ContentSourceItem).where(
            ContentSourceItem.source_id == source_id,
            ContentSourceItem.retrieval_method != "manual",
            ContentSourceItem.retrieved_at >= last_success,
        )))

    def match_projections(
        self, source_id: int, identities: list[str]
    ) -> dict[str, ContentSourceItem]:
        return {
            item.identity_hash: item for item in self.db.scalars(
                select(ContentSourceItem).where(
                    ContentSourceItem.source_id == source_id,
                    ContentSourceItem.identity_hash.in_(identities),
                )
            )
        }

    def matching_teams(self, source_id: int, league: str) -> list[SportsScheduleItem]:
        return list(self.db.scalars(select(SportsScheduleItem).where(
            SportsScheduleItem.source_id == source_id, SportsScheduleItem.league == league
        )))

    def list_items(self, source_id: int, limit: int) -> list[ContentSourceItem]:
        return list(
            self.db.scalars(
                select(ContentSourceItem)
                .where(ContentSourceItem.source_id == source_id)
                .order_by(ContentSourceItem.retrieved_at.desc(), ContentSourceItem.id.desc())
                .limit(limit)
            )
        )

    def list_matches(self, source_id: int, limit: int) -> list[SportsScheduleItem]:
        return list(
            self.db.scalars(
                select(SportsScheduleItem)
                .where(SportsScheduleItem.source_id == source_id)
                .order_by(
                    SportsScheduleItem.updated_at.desc(),
                    SportsScheduleItem.starts_at,
                    SportsScheduleItem.id,
                )
                .limit(limit)
            )
        )

    def upcoming_matches(
        self, source_id: int, publication_at: datetime, now: datetime
    ) -> list[SportsScheduleItem]:
        # Include undated rows last for an actionable diagnostic if nothing is confirmed.
        return list(self.db.scalars(
            select(SportsScheduleItem).where(
                SportsScheduleItem.source_id == source_id,
                or_(
                    SportsScheduleItem.starts_at.is_(None),
                    (SportsScheduleItem.starts_at >= first_eligible_start(publication_at))
                    & (SportsScheduleItem.starts_at > ensure_utc(now).replace(tzinfo=None))
                    & SportsScheduleItem.status.in_(ELIGIBLE_STATUSES),
                ),
            ).order_by(
                SportsScheduleItem.starts_at.is_(None), SportsScheduleItem.starts_at,
                SportsScheduleItem.id,
            ).limit(200)
        ))

    def reserved_blog_matches(self, website_id: int, article_id: int) -> set[int]:
        # Research always places its verified fixture first. An explicit retry may
        # reuse this article's own fixture, but never another active article's.
        item_id = EditorialArticle.blog_generation_json[
            "references"
        ][0]["facts"]["source_item_id"].as_integer()
        return set(self.db.scalars(
            select(item_id).where(
                EditorialArticle.website_id == website_id,
                EditorialArticle.id != article_id,
                EditorialArticle.status.not_in(("archived", "rejected", "cancelled")),
                item_id.is_not(None),
            )
        ))

    def item(self, source_id: int, identity: str) -> ContentSourceItem | None:
        return self.db.scalar(
            select(ContentSourceItem).where(
                ContentSourceItem.source_id == source_id,
                ContentSourceItem.identity_hash == identity,
            )
        )

    def match(self, source_id: int, identity: str) -> SportsScheduleItem | None:
        return self.db.scalar(
            select(SportsScheduleItem).where(
                SportsScheduleItem.source_id == source_id,
                SportsScheduleItem.identity_hash == identity,
            )
        )

    def add_item(self, row: ContentSourceItem | SportsScheduleItem) -> None:
        self.db.add(row)
