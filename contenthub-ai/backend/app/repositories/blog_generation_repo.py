from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from app.models.ai_generation_job import AiGenerationJob
from app.models.automation import AutomationJob
from app.models.blog_generation import (
    WebsiteBlogGenerationSettings,
    WebsiteBlogSlot,
    WebsiteBlogWeek,
)
from app.models.content_approval import ContentApproval
from app.models.content_keyword import ContentKeyword
from app.models.editorial import (
    ArticlePublicationJob,
    ArticlePublicationRecord,
    EditorialArticle,
    EditorialArticleRevision,
    EditorialPlan,
    EditorialTopic,
    KeywordOpportunity,
)
from app.models.website import Website
from app.models.website_content import WebsiteContent
from app.services.scanner.url_normalizer import hash_url, normalize_url


class SQLAlchemyBlogGenerationRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def website(self, website_id: int, *, lock: bool = False) -> Website | None:
        return self.db.get(Website, website_id, with_for_update=lock, populate_existing=lock)

    def settings(self, website_id: int) -> WebsiteBlogGenerationSettings | None:
        return self.db.get(WebsiteBlogGenerationSettings, website_id)

    def week(self, website_id: int, monday: date) -> WebsiteBlogWeek | None:
        return self.db.scalar(select(WebsiteBlogWeek).where(
            WebsiteBlogWeek.website_id == website_id,
            WebsiteBlogWeek.week_start == monday,
        ))

    def create_week(
        self, website_id: int, monday: date, start: datetime, end: datetime, user_id: int | None,
    ) -> WebsiteBlogWeek:
        plan = EditorialPlan(
            website_id=website_id, title=f"Website blogs · {monday.isoformat()}",
            plan_type="weekly", starts_at=start, ends_at=end, status="active", created_by=user_id,
        )
        self.db.add(plan)
        self.db.flush()
        week = WebsiteBlogWeek(
            website_id=website_id, week_start=monday, editorial_plan_id=plan.id,
        )
        self.db.add(week)
        self.db.flush()
        return week

    def slots(self, week_id: int) -> list[WebsiteBlogSlot]:
        return list(self.db.scalars(select(WebsiteBlogSlot).where(
            WebsiteBlogSlot.week_id == week_id,
        ).order_by(WebsiteBlogSlot.planned_at, WebsiteBlogSlot.id)))

    def slot(self, slot_id: int, *, lock: bool = False) -> WebsiteBlogSlot | None:
        return self.db.get(WebsiteBlogSlot, slot_id, with_for_update=lock, populate_existing=lock)

    def slot_for_article(
        self, website_id: int, article_id: int, *, lock: bool = False,
    ) -> WebsiteBlogSlot | None:
        statement = select(WebsiteBlogSlot).where(
            WebsiteBlogSlot.website_id == website_id,
            WebsiteBlogSlot.article_id == article_id,
        )
        if lock:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        return self.db.scalar(statement)

    def active_slots(self, website_id: int) -> list[WebsiteBlogSlot]:
        return list(self.db.scalars(select(WebsiteBlogSlot).where(
            WebsiteBlogSlot.website_id == website_id,
            WebsiteBlogSlot.active_slot_key.is_not(None),
        )))

    def active_blog_titles(self, website_id: int) -> list[str]:
        return list(self.db.scalars(
            select(func.coalesce(EditorialArticle.title, EditorialTopic.title))
            .select_from(WebsiteBlogSlot)
            .join(EditorialTopic, EditorialTopic.id == WebsiteBlogSlot.topic_id)
            .outerjoin(EditorialArticle, EditorialArticle.id == WebsiteBlogSlot.article_id)
            .where(
                WebsiteBlogSlot.website_id == website_id,
                WebsiteBlogSlot.active_keyword_hash.is_not(None),
            )
            .order_by(WebsiteBlogSlot.id.desc())
        ))

    def content_keywords(self, website_id: int) -> list[tuple]:
        rows = self.db.execute(
            select(
                WebsiteContent.content_type, WebsiteContent.title, WebsiteContent.keywords,
                WebsiteContent.h1_text, ContentKeyword.focus_keyphrase,
                ContentKeyword.secondary_keywords_json,
            )
            .outerjoin(ContentKeyword, (
                (ContentKeyword.website_content_id == WebsiteContent.id)
                & (ContentKeyword.approval_status == "approved")
            ))
            .outerjoin(ContentApproval, ContentApproval.website_content_id == WebsiteContent.id)
            .where(
                WebsiteContent.website_id == website_id,
                WebsiteContent.extraction_status == "extracted",
                WebsiteContent.is_excluded.is_(False),
                or_(
                    WebsiteContent.content_type == "blog_post",
                    ContentApproval.id.is_(None),
                    ContentApproval.status != "rejected",
                ),
            )
            .order_by(WebsiteContent.id.desc())
        ).all()
        return [tuple(row) for row in rows]

    def researched_keywords(self, website_id: int) -> list[KeywordOpportunity]:
        return list(self.db.scalars(select(KeywordOpportunity).where(
            KeywordOpportunity.website_id == website_id,
            KeywordOpportunity.status.in_(("suggested", "approved", "planned", "accepted")),
        ).order_by(KeywordOpportunity.score.desc(), KeywordOpportunity.id)))

    def existing_topics(self, website_id: int) -> list[tuple]:
        rows = self.db.execute(
            select(
                EditorialTopic.title, EditorialTopic.focus_keyphrase,
                EditorialTopic.search_intent, EditorialArticle.title,
                EditorialArticle.focus_keyphrase,
                case(
                    (or_(
                        EditorialTopic.status == "published",
                        EditorialArticle.status == "published",
                        EditorialTopic.medium_id.is_not(None),
                    ), None),
                    else_=EditorialTopic.target_publish_at,
                ),
            )
            .outerjoin(EditorialArticle, EditorialArticle.topic_id == EditorialTopic.id)
            .outerjoin(WebsiteBlogSlot, WebsiteBlogSlot.topic_id == EditorialTopic.id)
            .where(
                EditorialTopic.website_id == website_id,
                EditorialTopic.status.not_in(("archived", "rejected", "cancelled")),
                WebsiteBlogSlot.id.is_(None),
            )
            .order_by(EditorialTopic.id.desc())
        ).all()
        return [tuple(row) for row in rows]

    def article(self, article_id: int | None) -> EditorialArticle | None:
        return self.db.get(EditorialArticle, article_id) if article_id is not None else None

    def topic(self, topic_id: int) -> EditorialTopic | None:
        return self.db.get(EditorialTopic, topic_id)

    def ai_job(self, website_id: int, article_id: int) -> AiGenerationJob | None:
        return self.db.scalar(select(AiGenerationJob).where(
            AiGenerationJob.website_id == website_id,
            AiGenerationJob.job_type == "article_generation",
            AiGenerationJob.job_payload_json["article_id"].as_integer() == article_id,
        ).order_by(AiGenerationJob.id.desc()).limit(1))

    def inherit_pending_generation(
        self, job_id: int, website_id: int, run_id: int,
    ) -> AiGenerationJob | None:
        job = self.db.get(AiGenerationJob, job_id, with_for_update=True, populate_existing=True)
        if (
            job is None or job.website_id != website_id or job.job_type != "article_generation"
            or job.status not in {"queued", "deferred"}
        ):
            return None
        payload = dict(job.job_payload_json or {})
        previous_run_id = payload.get("automation_run_id")
        if previous_run_id is None or previous_run_id == run_id:
            return None
        if not self.generation_owner_is_finished(website_id, previous_run_id):
            return None
        job.job_payload_json = {**payload, "automation_run_id": run_id}
        return job

    def generation_owner_is_finished(self, website_id: int, run_id: int | None) -> bool:
        run = self.db.get(AutomationJob, run_id, populate_existing=True) if run_id else None
        return bool(
            run and run.website_id == website_id and run.kind == "website_blog_prepare"
            and run.status in {"blocked", "cancelled", "completed", "failed"}
        )

    def latest_preparation_shortage(self, website_id: int, monday: date) -> int | None:
        days = AutomationJob.result["week_start"].as_string()
        return self.db.scalar(select(AutomationJob.result["shortage_count"].as_integer()).where(
            AutomationJob.website_id == website_id,
            AutomationJob.kind == "website_blog_prepare",
            AutomationJob.status == "completed",
            AutomationJob.dry_run.is_(False),
            days == monday.isoformat(),
        ).order_by(AutomationJob.id.desc()).limit(1))

    def latest_preparation_summary(self, website_id: int, monday: date) -> dict | None:
        days = AutomationJob.result["week_start"].as_string()
        result = self.db.scalar(select(AutomationJob.result).where(
            AutomationJob.website_id == website_id,
            AutomationJob.kind == "website_blog_prepare",
            AutomationJob.status == "completed",
            AutomationJob.dry_run.is_(False),
            days == monday.isoformat(),
        ).order_by(AutomationJob.id.desc()).limit(1))
        return dict(result) if isinstance(result, dict) else None

    def publication_job(self, job_id: int | None) -> ArticlePublicationJob | None:
        return self.db.get(ArticlePublicationJob, job_id) if job_id is not None else None

    def publication(self, article_id: int) -> ArticlePublicationRecord | None:
        return self.db.scalar(select(ArticlePublicationRecord).where(
            ArticlePublicationRecord.article_id == article_id,
            ArticlePublicationRecord.status == "published",
            ArticlePublicationRecord.published_url.is_not(None),
        ).order_by(ArticlePublicationRecord.id.desc()).limit(1))

    def latest_revision_id(self, article_id: int) -> int | None:
        return self.db.scalar(select(EditorialArticleRevision.id).where(
            EditorialArticleRevision.article_id == article_id,
        ).order_by(EditorialArticleRevision.revision_number.desc()).limit(1))

    def content(self, website_id: int, url_hash: str) -> WebsiteContent | None:
        return self.db.scalar(select(WebsiteContent).where(
            WebsiteContent.website_id == website_id, WebsiteContent.url_hash == url_hash,
        ))

    def save_published_keyword(self, content: WebsiteContent, keyword: str, support: list[str],
                               normalized: str, now: datetime) -> None:
        row = self.db.scalar(select(ContentKeyword).where(
            ContentKeyword.website_content_id == content.id,
        ))
        if row is None:
            row = ContentKeyword(website_id=content.website_id, website_content_id=content.id)
            self.db.add(row)
        row.focus_keyphrase = keyword
        row.focus_keyphrase_norm = normalized
        row.secondary_keywords_json = support
        row.approval_status = "approved"
        row.approved_at = now
        row.is_admin_locked = True
        row.suggestion_source = "website_blog"
        row.keyword_generation_method = "approved_article"
        row.keyword_generation_status = "generated"
        approval = self.db.scalar(select(ContentApproval).where(
            ContentApproval.website_content_id == content.id,
        ))
        if approval is None:
            approval = ContentApproval(website_id=content.website_id, website_content_id=content.id)
            self.db.add(approval)
        approval.status = "approved"
        approval.classified_content_type = "blog_post"
        approval.approved_at = now
        approval.submitted_content_hash = content.content_hash

    def published_count(
        self, website_id: int, start: datetime, end: datetime, *, exclude_slot: int,
    ) -> int:
        managed = self.db.scalar(select(func.count(WebsiteBlogSlot.id)).where(
            WebsiteBlogSlot.website_id == website_id, WebsiteBlogSlot.id != exclude_slot,
            WebsiteBlogSlot.actual_published_at >= start, WebsiteBlogSlot.actual_published_at < end,
        )) or 0
        return managed + len(self.visible_publication_times(website_id, start, end))

    def visible_publication_times(
        self, website_id: int, start: datetime, end: datetime,
    ) -> list[datetime]:
        rows = self.db.execute(select(WebsiteContent.url_hash, WebsiteContent.published_at).where(
            WebsiteContent.website_id == website_id,
            WebsiteContent.content_type == "blog_post",
            WebsiteContent.is_excluded.is_(False),
            WebsiteContent.extraction_status == "extracted",
            WebsiteContent.published_at >= start, WebsiteContent.published_at < end,
        )).all()
        if not rows:
            return []
        urls = self.db.scalars(
            select(ArticlePublicationRecord.published_url)
            .join(
                WebsiteBlogSlot, WebsiteBlogSlot.article_id == ArticlePublicationRecord.article_id,
            )
            .where(
                WebsiteBlogSlot.website_id == website_id,
                WebsiteBlogSlot.actual_published_at.is_not(None),
                ArticlePublicationRecord.status == "published",
                ArticlePublicationRecord.published_url.is_not(None),
            )
        )
        managed_hashes = {hash_url(normalize_url(url)) for url in urls if url}
        return [published_at for url_hash, published_at in rows if url_hash not in managed_hashes]
