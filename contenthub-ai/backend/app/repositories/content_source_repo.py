from __future__ import annotations

from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.content_source import (
    ContentSource,
    ContentSourceItem,
    ContentSourceMedium,
    ContentSourceWebsite,
    SportsScheduleItem,
)
from app.models.medium import Medium
from app.models.website import Website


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
    ) -> list[ContentSource]:
        statement = select(ContentSource)
        if website_id is not None:
            statement = statement.join(ContentSourceWebsite).where(
                ContentSourceWebsite.website_id == website_id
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

    def assignments(
        self, source_ids: list[int]
    ) -> tuple[dict[int, list[int]], dict[int, list[int]]]:
        websites: dict[int, list[int]] = defaultdict(list)
        mediums: dict[int, list[int]] = defaultdict(list)
        if not source_ids:
            return websites, mediums
        for source_id, website_id in self.db.execute(
            select(ContentSourceWebsite.source_id, ContentSourceWebsite.website_id)
            .where(ContentSourceWebsite.source_id.in_(source_ids))
            .order_by(ContentSourceWebsite.website_id)
        ):
            websites[source_id].append(website_id)
        for source_id, medium_id in self.db.execute(
            select(ContentSourceMedium.source_id, ContentSourceMedium.medium_id)
            .where(ContentSourceMedium.source_id.in_(source_ids))
            .order_by(ContentSourceMedium.medium_id)
        ):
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
        groups = (
            (ContentSourceWebsite, ContentSourceWebsite.website_id, website_ids),
            (ContentSourceMedium, ContentSourceMedium.medium_id, medium_ids),
        )
        for model, column, selected in groups:
            current = {
                getattr(row, column.key): row
                for row in self.db.scalars(select(model).where(model.source_id == source.id))
            }
            new_ids = set(selected)
            for removed in current.keys() - new_ids:
                self.db.delete(current[removed])
            for added in new_ids - current.keys():
                self.db.add(model(source_id=source.id, **{column.key: added}))

    def assigned(self, source_id: int, website_id: int, *, lock: bool = False) -> bool:
        return (
            self.db.get(
                ContentSourceWebsite,
                (source_id, website_id),
                populate_existing=lock,
                with_for_update=lock,
            )
            is not None
        )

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
