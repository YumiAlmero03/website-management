from __future__ import annotations

from datetime import date, datetime
from typing import Any, Protocol

from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.core.exceptions import ConflictError
from app.models.base import utc_now_naive
from app.models.blog_generation import WebsiteBlogGenerationSettings, WebsiteBlogSlot
from app.models.content_approval import ContentApproval
from app.models.content_keyword import ContentKeyword
from app.models.content_source import (
    ContentSource,
    ContentSourceItem,
    ContentSourceMedium,
    SportsScheduleItem,
)
from app.models.editorial import (
    ArticlePublicationJob,
    ArticlePublicationRecord,
    ArticlePublishingProfile,
    EditorialArticle,
    EditorialArticleLink,
    EditorialArticleRevision,
    EditorialArticleSource,
    EditorialPlan,
    EditorialTopic,
    KeywordOpportunity,
    SearchConsoleQueryCache,
    SearchConsoleQueryMetric,
    WebsiteEditorialSettings,
)
from app.models.medium import Medium, MediumManualTask, MediumPlatform, MediumReservation
from app.models.social_post import SocialPost
from app.models.social_profile import SocialProfile
from app.models.website import Website
from app.models.website_content import WebsiteContent
from app.repositories.content_source_repo import source_for_website
from app.repositories.medium_repo import MediumRepository
from app.services.match_eligibility import (
    ELIGIBLE_STATUSES,
    MATCH_MAX_AGE,
    eligible_match,
    first_eligible_start,
    fresh_match_record,
)


def website_publication_filter() -> ColumnElement[bool]:
    """The website rule owns weekly slots and approved standalone website posts."""
    result = ArticlePublicationJob.result_json
    return or_(
        result["website_blog"].as_boolean().is_(True),
        result["website_cms"].as_boolean().is_(True),
    )


class EditorialRepositoryProtocol(Protocol):
    def get_settings(self, website_id: int) -> WebsiteEditorialSettings | None: ...
    def save_settings(
        self, website_id: int, settings: dict[str, Any], updated_by: int | None
    ) -> WebsiteEditorialSettings: ...
    def list_metrics(
        self, website_id: int, start: date, end: date
    ) -> list[SearchConsoleQueryMetric]: ...
    def last_metric_retrieved_at(
        self, website_id: int, start: date, end: date
    ) -> datetime | None: ...
    def latest_metric_cache_retrieved_at(self, website_id: int) -> datetime | None: ...
    def get_metric_cache(
        self, website_id: int, range_key: str
    ) -> SearchConsoleQueryCache | None: ...
    def store_metric_snapshot(
        self,
        website_id: int,
        range_key: str,
        start: date,
        end: date,
        retrieved_at: datetime,
        rows: list[dict[str, Any]],
        truncated: bool,
    ) -> SearchConsoleQueryCache: ...
    def list_opportunities(
        self, website_id: int, *, status: str | None = None, limit: int = 100
    ) -> list[KeywordOpportunity]: ...
    def save_opportunities(
        self, website_id: int, opportunities: list[dict[str, Any]], computed_at: datetime
    ) -> list[KeywordOpportunity]: ...
    def update_opportunity_status(
        self, website_id: int, opportunity_id: int, status: str
    ) -> KeywordOpportunity | None: ...
    def list_plans(self, website_id: int, *, limit: int = 100) -> list[EditorialPlan]: ...
    def create_plan(self, data: dict[str, Any]) -> EditorialPlan: ...
    def create_plan_with_topics(
        self, data: dict[str, Any], topics: list[dict[str, Any]]
    ) -> tuple[EditorialPlan, list[EditorialTopic]]: ...
    def list_blog_topics(
        self,
        *,
        scope: str,
        medium_id: int | None,
        pending_statuses: tuple[str, ...] | None,
        page: int,
        page_size: int,
    ) -> tuple[list[dict[str, Any]], int]: ...
    def list_topics(
        self,
        website_id: int,
        *,
        status: str | None = None,
        starts_at: datetime | None = None,
        ends_at: datetime | None = None,
        limit: int = 200,
    ) -> list[EditorialTopic]: ...
    def get_topic(
        self, website_id: int, topic_id: int, *, for_update: bool = False
    ) -> EditorialTopic | None: ...
    def get_topic_by_hash(self, website_id: int, topic_hash: str) -> EditorialTopic | None: ...
    def create_topic(self, data: dict[str, Any]) -> EditorialTopic: ...
    def update_topic(
        self, topic: EditorialTopic, data: dict[str, Any], *, commit: bool = True
    ) -> EditorialTopic: ...
    def delete_topic(
        self, topic: EditorialTopic, *, article: EditorialArticle | None = None
    ) -> None: ...
    def get_article(
        self, website_id: int, article_id: int, *, for_update: bool = False
    ) -> EditorialArticle | None: ...
    def get_article_for_topic(self, website_id: int, topic_id: int) -> EditorialArticle | None: ...
    def list_articles(self, website_id: int, *, limit: int = 100) -> list[EditorialArticle]: ...
    def save_article(
        self,
        article: EditorialArticle | None,
        data: dict[str, Any],
        *,
        user_id: int | None,
        change_note: str | None = None,
        commit: bool = True,
    ) -> EditorialArticle: ...
    def latest_article_revision_id(self, article_id: int) -> int | None: ...
    def website_blog_profile_id(self, website_id: int) -> int | None: ...
    def list_article_revisions(self, article_id: int) -> list[EditorialArticleRevision]: ...
    def list_sources(self, article_id: int) -> list[EditorialArticleSource]: ...
    def add_source(self, data: dict[str, Any]) -> EditorialArticleSource: ...
    def list_links(self, article_id: int) -> list[EditorialArticleLink]: ...
    def save_link(self, data: dict[str, Any]) -> EditorialArticleLink: ...
    def get_profile(self, website_id: int, profile_id: int) -> ArticlePublishingProfile | None: ...
    def get_profile_by_id(self, profile_id: int) -> ArticlePublishingProfile | None: ...
    def list_profiles(self, website_id: int) -> list[ArticlePublishingProfile]: ...
    def get_profile_for_medium(self, medium_id: int) -> ArticlePublishingProfile | None: ...
    def profile_name_exists(
        self,
        website_id: int,
        platform: str,
        name: str,
        *,
        exclude_profile_id: int | None = None,
    ) -> bool: ...
    def claim_telegraph_account_creation(self, profile_id: int) -> ArticlePublishingProfile: ...
    def medium_sources(
        self,
        website_id: int,
        medium_id: int,
        source_id: int | None = None,
    ) -> list[ContentSource]: ...
    def available_source_items(
        self,
        source_ids: list[int],
        medium_id: int,
        since: datetime,
        *,
        publication_at: datetime | None = None,
        social_profile_id: int | None = None,
    ) -> list[ContentSourceItem]: ...
    def get_source_item(self, item_id: int) -> ContentSourceItem | None: ...
    def destination_instructions(self, topic: EditorialTopic) -> dict[str, Any] | None: ...
    def topic_reference_is_current(
        self, topic: EditorialTopic, *, publication_at: datetime | None = None
    ) -> bool: ...
    def match_reference_is_current(
        self, reference: dict[str, Any], website_id: int, medium_id: int, publication_at: datetime
    ) -> bool: ...
    def create_profile(self, data: dict[str, Any]) -> ArticlePublishingProfile: ...
    def update_profile(
        self, profile: ArticlePublishingProfile, data: dict[str, Any]
    ) -> ArticlePublishingProfile: ...
    def create_publication_job(
        self, data: dict[str, Any], *, commit: bool = True
    ) -> ArticlePublicationJob: ...
    def get_publication_job(
        self, job_id: int, *, for_update: bool = False
    ) -> ArticlePublicationJob | None: ...
    def get_publication_job_by_idempotency_key(
        self, idempotency_key: str
    ) -> ArticlePublicationJob | None: ...
    def list_publication_jobs_for_article(
        self, article_id: int, *, limit: int = 20
    ) -> list[ArticlePublicationJob]: ...
    def claim_publication_job(
        self, job_id: int, *, stale_before: datetime
    ) -> ArticlePublicationJob | None: ...
    def get_article_by_id(self, article_id: int) -> EditorialArticle | None: ...
    def has_active_publication_job(self, article_id: int, profile_id: int) -> bool: ...
    def list_publication_jobs(self, *, limit: int = 20) -> list[ArticlePublicationJob]: ...
    def list_due_publication_jobs(
        self, *, limit: int = 10, platform: str | None = None,
        website_id: int | None = None, website_blog_id: int | None = None,
        stale_before: datetime | None = None,
    ) -> list[ArticlePublicationJob]: ...
    def get_topic_by_id(self, topic_id: int) -> EditorialTopic | None: ...
    def update_publication_job(
        self, job: ArticlePublicationJob, data: dict[str, Any], *, commit: bool = True
    ) -> ArticlePublicationJob: ...
    def create_publication_record(
        self, data: dict[str, Any], *, commit: bool = True
    ) -> ArticlePublicationRecord: ...
    def get_publication_record(self, record_id: int) -> ArticlePublicationRecord | None: ...
    def get_publication_record_by_idempotency_key(
        self, idempotency_key: str
    ) -> ArticlePublicationRecord | None: ...
    def update_publication_record(
        self, record: ArticlePublicationRecord, data: dict[str, Any], *, commit: bool = True
    ) -> ArticlePublicationRecord: ...
    def list_scheduled_publication_records(
        self, *, platform: str, due_before: datetime, limit: int = 100,
        website_id: int | None = None,
    ) -> list[ArticlePublicationRecord]: ...
    def list_publication_records(self, article_id: int) -> list[ArticlePublicationRecord]: ...
    def rollback_publication(self) -> None: ...


class SQLAlchemyEditorialRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_settings(self, website_id: int) -> WebsiteEditorialSettings | None:
        return self.db.get(WebsiteEditorialSettings, website_id)

    def save_settings(
        self, website_id: int, settings: dict[str, Any], updated_by: int | None
    ) -> WebsiteEditorialSettings:
        row = self.get_settings(website_id)
        if row is None:
            row = WebsiteEditorialSettings(
                website_id=website_id, settings_json=settings, updated_by=updated_by
            )
            self.db.add(row)
        else:
            row.settings_json = settings
            row.updated_by = updated_by
        self.db.commit()
        self.db.refresh(row)
        return row

    def list_metrics(
        self, website_id: int, start: date, end: date
    ) -> list[SearchConsoleQueryMetric]:
        statement = (
            select(SearchConsoleQueryMetric)
            .where(
                SearchConsoleQueryMetric.website_id == website_id,
                SearchConsoleQueryMetric.metric_date >= start,
                SearchConsoleQueryMetric.metric_date <= end,
            )
            .order_by(
                SearchConsoleQueryMetric.metric_date.desc(),
                SearchConsoleQueryMetric.impressions.desc(),
            )
        )
        return list(self.db.execute(statement).scalars().all())

    def last_metric_retrieved_at(self, website_id: int, start: date, end: date) -> datetime | None:
        statement = select(func.max(SearchConsoleQueryMetric.retrieved_at)).where(
            SearchConsoleQueryMetric.website_id == website_id,
            SearchConsoleQueryMetric.metric_date >= start,
            SearchConsoleQueryMetric.metric_date <= end,
        )
        return self.db.execute(statement).scalar_one_or_none()

    def latest_metric_cache_retrieved_at(self, website_id: int) -> datetime | None:
        statement = select(func.max(SearchConsoleQueryCache.retrieved_at)).where(
            SearchConsoleQueryCache.website_id == website_id
        )
        return self.db.execute(statement).scalar_one_or_none()

    def get_metric_cache(self, website_id: int, range_key: str) -> SearchConsoleQueryCache | None:
        statement = select(SearchConsoleQueryCache).where(
            SearchConsoleQueryCache.website_id == website_id,
            SearchConsoleQueryCache.range_key == range_key,
        )
        return self.db.execute(statement).scalar_one_or_none()

    def store_metric_snapshot(
        self,
        website_id: int,
        range_key: str,
        start: date,
        end: date,
        retrieved_at: datetime,
        rows: list[dict[str, Any]],
        truncated: bool,
    ) -> SearchConsoleQueryCache:
        # Serialize the data and cache update for one website, after Google has responded.
        self.db.execute(select(Website.id).where(Website.id == website_id).with_for_update())
        cache = self.db.scalar(
            select(SearchConsoleQueryCache)
            .where(
                SearchConsoleQueryCache.website_id == website_id,
                SearchConsoleQueryCache.range_key == range_key,
            )
            .with_for_update()
        )
        if cache is None:
            cache = SearchConsoleQueryCache(website_id=website_id, range_key=range_key)
            self.db.add(cache)
        cache.start_date = start
        cache.end_date = end
        cache.retrieved_at = retrieved_at
        cache.row_count = len(rows)
        cache.truncated = truncated
        self.db.execute(
            delete(SearchConsoleQueryMetric).where(
                SearchConsoleQueryMetric.website_id == website_id,
                SearchConsoleQueryMetric.metric_date >= start,
                SearchConsoleQueryMetric.metric_date <= end,
            )
        )
        self.db.add_all([SearchConsoleQueryMetric(website_id=website_id, **row) for row in rows])
        self.db.commit()
        return cache

    def list_opportunities(
        self, website_id: int, *, status: str | None = None, limit: int = 100
    ) -> list[KeywordOpportunity]:
        statement = select(KeywordOpportunity).where(KeywordOpportunity.website_id == website_id)
        if status:
            statement = statement.where(KeywordOpportunity.status == status)
        statement = statement.order_by(
            KeywordOpportunity.score.desc(), KeywordOpportunity.updated_at.desc()
        ).limit(limit)
        return list(self.db.execute(statement).scalars().all())

    def save_opportunities(
        self, website_id: int, opportunities: list[dict[str, Any]], computed_at: datetime
    ) -> list[KeywordOpportunity]:
        if not opportunities:
            return []
        self.db.execute(select(Website.id).where(Website.id == website_id).with_for_update())
        hashes = [item["keyword_hash"] for item in opportunities]
        rows = self.db.scalars(
            select(KeywordOpportunity)
            .where(
                KeywordOpportunity.website_id == website_id,
                KeywordOpportunity.keyword_hash.in_(hashes),
            )
            .with_for_update()
        )
        existing = {row.keyword_hash: row for row in rows}
        saved: list[KeywordOpportunity] = []
        for item in opportunities:
            row = existing.get(item["keyword_hash"])
            values = {
                "keyword": item["keyword"],
                "opportunity_type": item["opportunity_type"],
                "target_url": item["target_url"],
                "score": item["score"],
                "evidence_json": item["evidence"],
                "last_computed_at": computed_at,
            }
            if row is None:
                row = KeywordOpportunity(
                    website_id=website_id,
                    keyword_hash=item["keyword_hash"],
                    status="suggested",
                    **values,
                )
                self.db.add(row)
                existing[item["keyword_hash"]] = row
            else:
                for key, value in values.items():
                    setattr(row, key, value)
                if row.status not in {"accepted", "saved", "dismissed"}:
                    row.status = "suggested"
            saved.append(row)
        self.db.commit()
        return saved

    def update_opportunity_status(
        self, website_id: int, opportunity_id: int, status: str
    ) -> KeywordOpportunity | None:
        row = self.db.execute(
            select(KeywordOpportunity).where(
                KeywordOpportunity.website_id == website_id,
                KeywordOpportunity.id == opportunity_id,
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        row.status = status
        self.db.commit()
        self.db.refresh(row)
        return row

    def list_plans(self, website_id: int, *, limit: int = 100) -> list[EditorialPlan]:
        statement = (
            select(EditorialPlan)
            .where(EditorialPlan.website_id == website_id)
            .order_by(EditorialPlan.starts_at.desc(), EditorialPlan.id.desc())
            .limit(limit)
        )
        return list(self.db.execute(statement).scalars().all())

    def create_plan(self, data: dict[str, Any]) -> EditorialPlan:
        row = EditorialPlan(**data)
        self.db.add(row)
        self.db.commit()
        self.db.refresh(row)
        return row

    def create_plan_with_topics(
        self, data: dict[str, Any], topics: list[dict[str, Any]]
    ) -> tuple[EditorialPlan, list[EditorialTopic]]:
        plan = EditorialPlan(**data)
        self.db.add(plan)
        try:
            self.db.flush()
            rows = [EditorialTopic(**topic, plan_id=plan.id) for topic in topics]
            self.db.add_all(rows)
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            if exc.orig and exc.orig.args[:1] == (1062,):
                raise ConflictError("A topic was saved concurrently. Refresh and retry.") from exc
            raise
        return plan, rows

    def list_blog_topics(
        self,
        *,
        scope: str,
        medium_id: int | None,
        pending_statuses: tuple[str, ...] | None,
        page: int,
        page_size: int,
    ) -> tuple[list[dict[str, Any]], int]:
        """One summary per topic across sites. Fetch article bodies only in the editor."""
        topic, article = EditorialTopic, EditorialArticle
        stmt = (
            select(
                topic.id, topic.website_id, Website.name.label("website_name"),
                topic.medium_id, topic.title, topic.status, topic.target_publish_at,
                article.id.label("article_id"), article.title.label("article_title"),
                article.status.label("article_status"),
                func.coalesce(article.focus_keyphrase, topic.focus_keyphrase).label(
                    "focus_keyphrase"
                ),
                WebsiteBlogSlot.id.is_not(None).label("weekly_blog"),
            )
            .select_from(topic)
            .join(Website, Website.id == topic.website_id)
            .outerjoin(
                article, (article.topic_id == topic.id) & (article.website_id == topic.website_id)
            )
            .outerjoin(WebsiteBlogSlot, WebsiteBlogSlot.topic_id == topic.id)
            .where(
                topic.medium_id.is_(None) if scope == "website" else topic.medium_id.is_not(None)
            )
        )
        if medium_id is not None:
            stmt = stmt.where(topic.medium_id == medium_id)
        if pending_statuses is None:
            stmt = stmt.where(article.id.is_not(None))
        else:
            # A topic can need updates even if its previous article was published.
            # After topic approval, keep it visible until the article is ready.
            stmt = stmt.where(
                or_(
                    topic.status.in_(pending_statuses),
                    (topic.status == "approved")
                    & or_(article.id.is_(None), article.status.in_(pending_statuses)),
                )
            )
        total = self.db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        updated = func.coalesce(article.updated_at, topic.updated_at)
        rows = self.db.execute(
            stmt.order_by(updated.desc(), topic.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).mappings()
        return [dict(row) for row in rows], total

    def list_topics(
        self,
        website_id: int,
        *,
        status: str | None = None,
        starts_at: datetime | None = None,
        ends_at: datetime | None = None,
        limit: int = 200,
    ) -> list[EditorialTopic]:
        statement = select(EditorialTopic).where(EditorialTopic.website_id == website_id)
        if status:
            statement = statement.where(EditorialTopic.status == status)
        if starts_at:
            statement = statement.where(EditorialTopic.target_publish_at >= starts_at)
        if ends_at:
            statement = statement.where(EditorialTopic.target_publish_at <= ends_at)
        if starts_at or ends_at:
            statement = statement.order_by(
                EditorialTopic.target_publish_at, EditorialTopic.id.desc()
            )
        else:
            statement = statement.order_by(EditorialTopic.id.desc())
        statement = statement.limit(limit)
        return list(self.db.execute(statement).scalars().all())

    def get_topic(
        self, website_id: int, topic_id: int, *, for_update: bool = False
    ) -> EditorialTopic | None:
        statement = select(EditorialTopic).where(
            EditorialTopic.website_id == website_id,
            EditorialTopic.id == topic_id,
        )
        if for_update:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        return self.db.execute(statement).scalar_one_or_none()

    def get_topic_by_hash(self, website_id: int, topic_hash: str) -> EditorialTopic | None:
        statement = select(EditorialTopic).where(
            EditorialTopic.website_id == website_id,
            EditorialTopic.topic_hash == topic_hash,
        )
        return self.db.execute(statement).scalar_one_or_none()

    def create_topic(self, data: dict[str, Any]) -> EditorialTopic:
        row = EditorialTopic(**data)
        self.db.add(row)
        try:
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            if exc.orig and exc.orig.args[:1] == (1062,):
                raise ConflictError(
                    "An editorial topic already uses this focus keyphrase."
                ) from exc
            raise
        self.db.refresh(row)
        return row

    def update_topic(
        self, topic: EditorialTopic, data: dict[str, Any], *, commit: bool = True
    ) -> EditorialTopic:
        for key, value in data.items():
            setattr(topic, key, value)
        if not commit:
            return topic
        try:
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            if exc.orig and exc.orig.args[:1] == (1062,):
                raise ConflictError(
                    "An editorial topic already uses this focus keyphrase."
                ) from exc
            raise
        self.db.refresh(topic)
        return topic

    def delete_topic(
        self, topic: EditorialTopic, *, article: EditorialArticle | None = None
    ) -> None:
        if article is not None:
            self.db.delete(article)
            self.db.flush()
        self.db.delete(topic)
        self.db.commit()

    def get_article(
        self, website_id: int, article_id: int, *, for_update: bool = False
    ) -> EditorialArticle | None:
        statement = select(EditorialArticle).where(
            EditorialArticle.website_id == website_id,
            EditorialArticle.id == article_id,
        )
        if for_update:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        return self.db.execute(statement).scalar_one_or_none()

    def get_article_for_topic(self, website_id: int, topic_id: int) -> EditorialArticle | None:
        statement = select(EditorialArticle).where(
            EditorialArticle.website_id == website_id,
            EditorialArticle.topic_id == topic_id,
        )
        return self.db.execute(statement).scalar_one_or_none()

    def list_articles(self, website_id: int, *, limit: int = 100) -> list[EditorialArticle]:
        statement = (
            select(EditorialArticle)
            .where(EditorialArticle.website_id == website_id)
            .order_by(EditorialArticle.updated_at.desc(), EditorialArticle.id.desc())
            .limit(limit)
        )
        return list(self.db.execute(statement).scalars().all())

    def save_article(
        self,
        article: EditorialArticle | None,
        data: dict[str, Any],
        *,
        user_id: int | None,
        change_note: str | None = None,
        commit: bool = True,
    ) -> EditorialArticle:
        snapshot_fields = (
            "title",
            "slug",
            "focus_keyphrase",
            "secondary_keywords_json",
            "seo_title",
            "meta_description",
            "body_html",
            "body_markdown",
            "status",
            "featured_media_id",
        )
        if article is None:
            article = EditorialArticle(**data, created_by=user_id)
            self.db.add(article)
            self.db.flush()
            snapshot = {key: getattr(article, key) for key in snapshot_fields}
            self.db.add(
                EditorialArticleRevision(
                    article_id=article.id,
                    revision_number=1,
                    content_json=snapshot,
                    change_note=change_note or "Article created",
                    changed_by=user_id,
                )
            )
        else:
            before = {key: getattr(article, key) for key in snapshot_fields}
            for key, value in data.items():
                setattr(article, key, value)
            after = {key: getattr(article, key) for key in snapshot_fields}
            if before != after:
                current = self.db.execute(
                    select(func.max(EditorialArticleRevision.revision_number)).where(
                        EditorialArticleRevision.article_id == article.id
                    )
                ).scalar_one_or_none()
                self.db.add(
                    EditorialArticleRevision(
                        article_id=article.id,
                        revision_number=int(current or 0) + 1,
                        content_json=after,
                        change_note=change_note or "Article edited",
                        changed_by=user_id,
                    )
                )
        if commit:
            self.db.commit()
            self.db.refresh(article)
        return article

    def latest_article_revision_id(self, article_id: int) -> int | None:
        self.db.flush()
        return self.db.scalar(
            select(EditorialArticleRevision.id)
            .where(EditorialArticleRevision.article_id == article_id)
            .order_by(EditorialArticleRevision.revision_number.desc())
            .limit(1)
        )

    def website_blog_profile_id(self, website_id: int) -> int | None:
        settings = self.db.get(WebsiteBlogGenerationSettings, website_id)
        return settings.publishing_profile_id if settings else None

    def list_article_revisions(self, article_id: int) -> list[EditorialArticleRevision]:
        statement = (
            select(EditorialArticleRevision)
            .where(EditorialArticleRevision.article_id == article_id)
            .order_by(EditorialArticleRevision.revision_number.desc())
        )
        return list(self.db.execute(statement).scalars().all())

    def list_sources(self, article_id: int) -> list[EditorialArticleSource]:
        statement = (
            select(EditorialArticleSource)
            .where(EditorialArticleSource.article_id == article_id)
            .order_by(EditorialArticleSource.created_at.desc())
        )
        return list(self.db.execute(statement).scalars().all())

    def add_source(self, data: dict[str, Any]) -> EditorialArticleSource:
        row = EditorialArticleSource(**data)
        self.db.add(row)
        self.db.commit()
        self.db.refresh(row)
        return row

    def list_links(self, article_id: int) -> list[EditorialArticleLink]:
        statement = (
            select(EditorialArticleLink)
            .where(EditorialArticleLink.article_id == article_id)
            .order_by(EditorialArticleLink.created_at.desc())
        )
        return list(self.db.execute(statement).scalars().all())

    def save_link(self, data: dict[str, Any]) -> EditorialArticleLink:
        statement = select(EditorialArticleLink).where(
            EditorialArticleLink.article_id == data["article_id"],
            EditorialArticleLink.target_url == data["target_url"],
            EditorialArticleLink.anchor_text == data["anchor_text"],
        )
        row = self.db.execute(statement).scalar_one_or_none()
        if row is None:
            row = EditorialArticleLink(**data)
            self.db.add(row)
        else:
            for key, value in data.items():
                setattr(row, key, value)
        self.db.commit()
        self.db.refresh(row)
        return row

    def get_profile(self, website_id: int, profile_id: int) -> ArticlePublishingProfile | None:
        statement = select(ArticlePublishingProfile).where(
            self._profile_scope(website_id),
            ArticlePublishingProfile.id == profile_id,
        )
        return self.db.execute(statement).scalar_one_or_none()

    def get_profile_by_id(self, profile_id: int) -> ArticlePublishingProfile | None:
        return self.db.get(ArticlePublishingProfile, profile_id)

    def list_profiles(self, website_id: int) -> list[ArticlePublishingProfile]:
        statement = (
            select(ArticlePublishingProfile)
            .where(self._profile_scope(website_id))
            .order_by(ArticlePublishingProfile.platform, ArticlePublishingProfile.name)
        )
        return list(self.db.execute(statement).scalars().all())

    @staticmethod
    def _profile_scope(website_id: int) -> Any:
        global_medium = (
            select(Medium.id)
            .where(
                Medium.id == ArticlePublishingProfile.medium_id,
                Medium.is_archived.is_(False),
            )
            .exists()
            & select(Website.id)
            .where(Website.id == website_id, Website.status == "active")
            .exists()
        )
        return or_(
            (ArticlePublishingProfile.medium_id.is_(None))
            & (ArticlePublishingProfile.website_id == website_id),
            global_medium,
        )

    def get_profile_for_medium(self, medium_id: int) -> ArticlePublishingProfile | None:
        return self.db.scalar(
            select(ArticlePublishingProfile).where(ArticlePublishingProfile.medium_id == medium_id)
        )

    def profile_name_exists(
        self,
        website_id: int,
        platform: str,
        name: str,
        *,
        exclude_profile_id: int | None = None,
    ) -> bool:
        normalized = name.strip().lower()
        statement = select(ArticlePublishingProfile.id).where(
            ArticlePublishingProfile.website_id == website_id,
            ArticlePublishingProfile.platform == platform,
            func.lower(ArticlePublishingProfile.name) == normalized,
        )
        if exclude_profile_id is not None:
            statement = statement.where(ArticlePublishingProfile.id != exclude_profile_id)
        return self.db.scalar(statement.limit(1)) is not None

    def claim_telegraph_account_creation(self, profile_id: int) -> ArticlePublishingProfile:
        profile = self.db.get(
            ArticlePublishingProfile, profile_id, with_for_update=True, populate_existing=True
        )
        if (
            profile is None
            or profile.connection_status == "account_creation_pending"
            or (profile.encrypted_credentials and profile.connection_status != "error")
        ):
            raise ConflictError(
                "This Telegraph account already exists or its creation needs verification."
            )
        profile.connection_status = "account_creation_pending"
        self.db.commit()
        return profile

    def medium_sources(
        self,
        website_id: int,
        medium_id: int,
        source_id: int | None = None,
    ) -> list[ContentSource]:
        active_site = (
            select(Website.id)
            .where(Website.id == website_id, Website.status == "active")
            .exists()
        )
        unrestricted = ~select(ContentSourceMedium.source_id).where(
            ContentSourceMedium.source_id == ContentSource.id
        ).exists()
        assigned_to_medium = select(ContentSourceMedium.source_id).where(
            ContentSourceMedium.source_id == ContentSource.id,
            ContentSourceMedium.medium_id == medium_id,
        ).exists()
        stmt = (
            select(ContentSource)
            .where(
                active_site,
                source_for_website(website_id),
                ContentSource.is_active.is_(True),
                ContentSource.archived_at.is_(None),
                or_(unrestricted, assigned_to_medium),
            )
            .order_by(ContentSource.id)
        )
        if source_id is not None:
            stmt = stmt.where(ContentSource.id == source_id)
        return list(self.db.scalars(stmt))

    def available_source_items(
        self,
        source_ids: list[int],
        medium_id: int,
        since: datetime,
        *,
        publication_at: datetime | None = None,
        social_profile_id: int | None = None,
    ) -> list[ContentSourceItem]:
        used = (
            select(EditorialTopic.id)
            .where(
                EditorialTopic.source_item_id == ContentSourceItem.id,
                EditorialTopic.medium_id == medium_id,
            )
            .exists()
        )
        social_used = (
            select(SocialPost.id)
            .join(SocialProfile, SocialPost.social_profile_id == SocialProfile.id)
            .where(
                SocialProfile.medium_id == medium_id,
                SocialProfile.id == social_profile_id if social_profile_id else True,
                SocialPost.status != "archived",
                SocialPost.match_reference["source_item_id"].as_integer() == ContentSourceItem.id,
            )
            .exists()
        )
        manual_used = (
            select(MediumManualTask.id)
            .join(MediumReservation, MediumManualTask.reservation_id == MediumReservation.id)
            .where(
                MediumReservation.medium_id == medium_id,
                MediumReservation.status.in_(("planned", "reserved", "published")),
                MediumManualTask.match_reference["source_item_id"].as_integer()
                == ContentSourceItem.id,
            )
            .exists()
        )
        statement = (
            select(ContentSourceItem)
            .join(ContentSource, ContentSource.id == ContentSourceItem.source_id)
            .where(
                ContentSourceItem.source_id.in_(source_ids),
                ContentSourceItem.retrieved_at >= since,
                or_(
                    ContentSourceItem.published_at.is_(None),
                    ContentSourceItem.published_at >= since,
                ),
                ~used,
            )
        )
        if publication_at is None:
            # Unscheduled inspiration must never pick a fixture using the generation date.
            statement = statement.where(ContentSource.source_type != "sports_schedule")
        else:
            now = utc_now_naive()
            statement = (
                statement.outerjoin(
                    SportsScheduleItem,
                    (SportsScheduleItem.source_id == ContentSourceItem.source_id)
                    & (SportsScheduleItem.original_id == ContentSourceItem.original_id),
                )
                .where(
                    or_(
                        ContentSource.source_type != "sports_schedule",
                        (SportsScheduleItem.starts_at >= first_eligible_start(publication_at))
                        & (SportsScheduleItem.starts_at > now)
                        & SportsScheduleItem.status.in_(ELIGIBLE_STATUSES)
                        & (ContentSourceItem.retrieved_at >= now - MATCH_MAX_AGE)
                        & (ContentSourceItem.retrieved_at <= now)
                        & or_(
                            ContentSourceItem.retrieval_method == "manual",
                            ContentSource.last_success_at.is_(None),
                            ContentSourceItem.retrieved_at >= ContentSource.last_success_at,
                        )
                        & ~social_used
                        & ~manual_used,
                    )
                )
                .order_by(SportsScheduleItem.starts_at.is_(None), SportsScheduleItem.starts_at)
            )
        return list(
            self.db.scalars(
                statement.order_by(
                    ContentSourceItem.retrieved_at.desc(), ContentSourceItem.id.desc()
                )
                .limit(250)
            )
        )

    def get_source_item(self, item_id: int) -> ContentSourceItem | None:
        return self.db.get(ContentSourceItem, item_id)

    def destination_instructions(self, topic: EditorialTopic) -> dict[str, Any] | None:
        destination = self.db.execute(
            select(Medium, MediumPlatform)
            .join(MediumPlatform, MediumPlatform.id == Medium.platform_id)
            .where(
                Medium.id == topic.medium_id,
                Medium.is_active.is_(True),
                Medium.is_archived.is_(False),
                MediumPlatform.is_active.is_(True),
                MediumPlatform.category == "editorial",
                select(Website.id)
                .where(Website.id == topic.website_id, Website.status == "active")
                .exists(),
            )
        ).one_or_none()
        if destination is None:
            return None
        medium, platform = destination
        instructions: dict[str, Any] = {
            "medium_notes": medium.notes,
            "medium_ai_instructions": medium.ai_instructions or "",
            "platform": platform.key,
            "category": platform.category,
            "featured_image_enabled": bool(getattr(medium, "featured_image_enabled", True)),
        }
        if medium.article_min_words is not None and medium.article_max_words is not None:
            instructions["article_min_words"] = medium.article_min_words
            instructions["article_max_words"] = medium.article_max_words
        if topic.content_source_id is not None:
            sources = self.medium_sources(topic.website_id, medium.id, topic.content_source_id)
            if not sources:
                return None
            source = sources[0]
            per_platform = source.platform_instructions or {}
            instructions.update(
                {
                    "source_instructions": source.instructions or "",
                    "destination_instructions": per_platform.get(
                        platform.key, per_platform.get("editorial", "")
                    ),
                }
            )
        return instructions

    def match_reference_is_current(
        self, reference: dict[str, Any], website_id: int, medium_id: int, publication_at: datetime
    ) -> bool:
        item_id = reference.get("source_item_id")
        source_id = reference.get("source_id")
        if not item_id or not source_id:
            return False
        sources = self.medium_sources(website_id, medium_id, source_id)
        if not sources or sources[0].source_type != "sports_schedule":
            return False
        last_checked = sources[0].last_success_at
        item = self.db.get(ContentSourceItem, item_id, populate_existing=True)
        if (
            item is None or item.source_id != source_id
            or item.content_hash != reference.get("content_hash")
            or not fresh_match_record(item.retrieved_at)
            or (
                item.retrieval_method != "manual"
                and last_checked is not None
                and item.retrieved_at < last_checked
            )
        ):
            return False
        match = self.db.scalar(
            select(SportsScheduleItem).where(
                SportsScheduleItem.source_id == source_id,
                SportsScheduleItem.original_id == item.original_id,
            ).execution_options(populate_existing=True)
        )
        return match is not None and eligible_match(match, publication_at)

    def topic_reference_is_current(
        self, topic: EditorialTopic, *, publication_at: datetime | None = None
    ) -> bool:
        if topic.post_type == "backlink_post":
            return (
                self.db.scalar(
                    select(WebsiteContent.id)
                    .join(ContentApproval, ContentApproval.website_content_id == WebsiteContent.id)
                    .join(ContentKeyword, ContentKeyword.website_content_id == WebsiteContent.id)
                    .where(
                        WebsiteContent.id == topic.target_content_id,
                        WebsiteContent.website_id == topic.website_id,
                        WebsiteContent.url == topic.target_url,
                        WebsiteContent.is_excluded.is_(False),
                        ContentApproval.status == "approved",
                        ContentApproval.exclude_from_backlinks.is_(False),
                        ContentKeyword.approval_status == "approved",
                        ContentApproval.submitted_content_hash == WebsiteContent.content_hash,
                    )
                )
                is not None
            )
        if topic.post_type == "random_post":
            if topic.status == "awaiting_source_update":
                return False
            if topic.content_source_id is None and topic.source_item_id is None:
                return True
            if not topic.content_source_id or not topic.medium_id:
                return False
            sources = self.medium_sources(
                topic.website_id, topic.medium_id, topic.content_source_id
            )
            if not sources:
                return False
            if sources[0].source_type != "sports_schedule":
                if topic.source_item_id is None:
                    return True
                item = self.get_source_item(topic.source_item_id)
                return item is not None and item.source_id == topic.content_source_id
            when = publication_at or topic.target_publish_at
            return when is not None and self.match_reference_is_current(
                {
                    "source_id": topic.content_source_id,
                    "source_item_id": topic.source_item_id,
                    "content_hash": (topic.brief_json or {}).get("match_content_hash"),
                },
                topic.website_id,
                topic.medium_id,
                when,
            )
        return False

    def create_profile(self, data: dict[str, Any]) -> ArticlePublishingProfile:
        row = ArticlePublishingProfile(**data)
        # A CMS profile created in Website Blogs must remain scoped to that website.
        if row.medium_id is None and row.platform == "telegraph":
            medium = MediumRepository(self.db).create_for_legacy_profile(
                category="editorial",
                platform_key=row.platform,
                account_name=row.name,
                profile_url=row.destination_url,
                website_id=row.website_id,
            )
            row.medium_id = medium.id
        self.db.add(row)
        try:
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            orig_text = str(getattr(exc, "orig", exc)).lower()
            if "uq_article_publishing_profile_medium" in orig_text:
                raise ConflictError("This medium already has an editorial integration.") from exc
            if "uq_article_publishing_profile" in orig_text:
                raise ConflictError(
                    "An editorial integration with this name already exists on this platform. "
                    "Choose a different account name."
                ) from exc
            raise ConflictError(
                "Could not save the editorial integration due to a conflict."
            ) from exc
        self.db.refresh(row)
        return row

    def update_profile(
        self, profile: ArticlePublishingProfile, data: dict[str, Any]
    ) -> ArticlePublishingProfile:
        for key, value in data.items():
            setattr(profile, key, value)
        try:
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            orig_text = str(getattr(exc, "orig", exc)).lower()
            if "uq_article_publishing_profile" in orig_text:
                raise ConflictError(
                    "An editorial integration with this name already exists on this platform. "
                    "Choose a different account name."
                ) from exc
            raise ConflictError(
                "Could not update the editorial integration due to a conflict."
            ) from exc
        self.db.refresh(profile)
        return profile

    def create_publication_job(
        self, data: dict[str, Any], *, commit: bool = True
    ) -> ArticlePublicationJob:
        row = ArticlePublicationJob(**data)
        self.db.add(row)
        self._save_publication_row(row, commit=commit)
        return row

    def get_publication_job(
        self, job_id: int, *, for_update: bool = False
    ) -> ArticlePublicationJob | None:
        return self.db.get(
            ArticlePublicationJob, job_id, with_for_update=for_update,
            populate_existing=for_update,
        )

    def get_publication_job_by_idempotency_key(
        self, idempotency_key: str
    ) -> ArticlePublicationJob | None:
        statement = select(ArticlePublicationJob).where(
            ArticlePublicationJob.idempotency_key == idempotency_key
        )
        return self.db.execute(statement).scalar_one_or_none()

    def list_publication_jobs_for_article(
        self, article_id: int, *, limit: int = 20
    ) -> list[ArticlePublicationJob]:
        statement = (
            select(ArticlePublicationJob)
            .where(ArticlePublicationJob.article_id == article_id)
            .order_by(ArticlePublicationJob.id.desc())
            .limit(limit)
        )
        return list(self.db.execute(statement).scalars().all())

    def claim_publication_job(
        self, job_id: int, *, stale_before: datetime
    ) -> ArticlePublicationJob | None:
        now = utc_now_naive()
        statement = (
            select(ArticlePublicationJob)
            .where(
                ArticlePublicationJob.id == job_id,
                or_(
                    (
                        (ArticlePublicationJob.status == "queued")
                        & (ArticlePublicationJob.available_at <= now)
                    ),
                    (
                        (ArticlePublicationJob.status == "processing")
                        & (ArticlePublicationJob.started_at < stale_before)
                    ),
                ),
            )
            .with_for_update()
        )
        job = self.db.execute(statement).scalar_one_or_none()
        if job is None:
            self.db.rollback()
            return None
        recovered_stale_worker = job.status == "processing"
        result_json = dict(job.result_json or {})
        if recovered_stale_worker:
            result_json["recovered_stale_worker"] = True
        job.status = "processing"
        job.attempts += 1
        job.started_at = now
        job.result_json = result_json
        self.db.commit()
        self.db.refresh(job)
        return job

    def get_article_by_id(self, article_id: int) -> EditorialArticle | None:
        return self.db.get(EditorialArticle, article_id)

    def has_active_publication_job(self, article_id: int, profile_id: int) -> bool:
        statement = select(func.count(ArticlePublicationJob.id)).where(
            ArticlePublicationJob.article_id == article_id,
            ArticlePublicationJob.profile_id == profile_id,
            ArticlePublicationJob.status.in_(("queued", "processing", "verification_required")),
        )
        return int(self.db.execute(statement).scalar() or 0) > 0

    def list_publication_jobs(self, *, limit: int = 20) -> list[ArticlePublicationJob]:
        statement = (
            select(ArticlePublicationJob)
            .order_by(ArticlePublicationJob.created_at.desc())
            .limit(limit)
        )
        return list(self.db.execute(statement).scalars().all())

    def list_due_publication_jobs(
        self, *, limit: int = 10, platform: str | None = None,
        website_id: int | None = None, website_blog_id: int | None = None,
        stale_before: datetime | None = None,
    ) -> list[ArticlePublicationJob]:
        now = utc_now_naive()
        due = (
            (ArticlePublicationJob.status == "queued")
            & (ArticlePublicationJob.available_at <= now)
        )
        website_blog = website_publication_filter()
        statement = (
            select(ArticlePublicationJob)
            .join(
                ArticlePublishingProfile,
                ArticlePublishingProfile.id == ArticlePublicationJob.profile_id,
            )
            .order_by(ArticlePublicationJob.available_at.asc(), ArticlePublicationJob.id.asc())
            .limit(limit)
        )
        if website_id is not None:
            statement = statement.join(
                EditorialArticle, EditorialArticle.id == ArticlePublicationJob.article_id
            ).where(
                EditorialArticle.website_id == website_id,
                or_(
                    ArticlePublishingProfile.website_id == website_id,
                    ArticlePublishingProfile.medium_id.is_not(None),
                ),
            )
        if website_blog_id is None:
            statement = statement.where(
                due, ArticlePublishingProfile.enabled.is_(True),
                ~website_blog,
            )
        else:
            if stale_before is not None:
                due = or_(
                    due,
                    (ArticlePublicationJob.status == "processing")
                    & (ArticlePublicationJob.started_at < stale_before),
                )
            statement = statement.where(
                due, ArticlePublishingProfile.website_id == website_blog_id,
                website_blog,
            )
        if platform:
            statement = statement.where(ArticlePublishingProfile.platform == platform)
        return list(self.db.execute(statement).scalars().all())

    def get_topic_by_id(self, topic_id: int) -> EditorialTopic | None:
        return self.db.get(EditorialTopic, topic_id)

    def update_publication_job(
        self, job: ArticlePublicationJob, data: dict[str, Any], *, commit: bool = True
    ) -> ArticlePublicationJob:
        for key, value in data.items():
            setattr(job, key, value)
        self._save_publication_row(job, commit=commit)
        return job

    def create_publication_record(
        self, data: dict[str, Any], *, commit: bool = True
    ) -> ArticlePublicationRecord:
        row = ArticlePublicationRecord(**data)
        self.db.add(row)
        self._save_publication_row(row, commit=commit)
        return row

    def get_publication_record(self, record_id: int) -> ArticlePublicationRecord | None:
        return self.db.get(ArticlePublicationRecord, record_id)

    def get_publication_record_by_idempotency_key(
        self, idempotency_key: str
    ) -> ArticlePublicationRecord | None:
        return self.db.scalar(
            select(ArticlePublicationRecord).where(
                ArticlePublicationRecord.idempotency_key == idempotency_key
            )
        )

    def update_publication_record(
        self,
        record: ArticlePublicationRecord,
        data: dict[str, Any],
        *,
        commit: bool = True,
    ) -> ArticlePublicationRecord:
        for key, value in data.items():
            setattr(record, key, value)
        self._save_publication_row(record, commit=commit)
        return record

    def list_scheduled_publication_records(
        self, *, platform: str, due_before: datetime, limit: int = 100,
        website_id: int | None = None,
    ) -> list[ArticlePublicationRecord]:
        statement = (
            select(ArticlePublicationRecord)
            .where(
                ArticlePublicationRecord.platform == platform,
                ArticlePublicationRecord.status == "scheduled",
                ArticlePublicationRecord.scheduled_at <= due_before,
            )
            .order_by(ArticlePublicationRecord.scheduled_at.asc())
            .limit(limit)
        )
        if website_id is not None:
            statement = statement.join(
                EditorialArticle, EditorialArticle.id == ArticlePublicationRecord.article_id,
            ).join(
                ArticlePublishingProfile,
                ArticlePublishingProfile.id == ArticlePublicationRecord.profile_id,
            ).where(
                EditorialArticle.website_id == website_id,
                ArticlePublishingProfile.website_id == website_id,
            )
        return list(self.db.execute(statement).scalars().all())

    def _save_publication_row(
        self, row: ArticlePublicationJob | ArticlePublicationRecord, *, commit: bool
    ) -> None:
        if commit:
            self.db.commit()
            self.db.refresh(row)
        else:
            self.db.flush()

    def rollback_publication(self) -> None:
        self.db.rollback()

    def list_publication_records(self, article_id: int) -> list[ArticlePublicationRecord]:
        statement = (
            select(ArticlePublicationRecord)
            .where(ArticlePublicationRecord.article_id == article_id)
            .order_by(ArticlePublicationRecord.created_at.desc())
        )
        return list(self.db.execute(statement).scalars().all())
