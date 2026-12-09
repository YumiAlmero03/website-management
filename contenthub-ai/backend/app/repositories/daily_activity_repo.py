from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, Select, and_, func, or_, select
from sqlalchemy.orm import Session, aliased

from app.models.ai_generation_log import AiGenerationLog
from app.models.ai_provider import AiProvider
from app.models.automation import AutomationEvent
from app.models.content_approval import ContentApproval
from app.models.content_keyword import ContentKeyword
from app.models.content_revision import ContentRevision
from app.models.indexing import IndexingHistory
from app.models.publishing import PublicationRecord
from app.models.social_post import SocialPost
from app.models.website import Website
from app.models.website_content import WebsiteContent
from app.models.website_scan_log import WebsiteScanLog


def get_daily_counts(
    db: Session, *, start: datetime, end: datetime,
    website_id: int | None = None, category_id: int | None = None,
) -> dict[str, int]:
    def scope(stmt: Select[Any], column: ColumnElement[int]) -> Select[Any]:
        if website_id is not None:
            stmt = stmt.where(column == website_id)
        if category_id is not None:
            sites = select(Website.id).where(Website.category_id == category_id)
            stmt = stmt.where(column.in_(sites))
        return stmt

    def today(column: ColumnElement[datetime]) -> ColumnElement[bool]:
        return (column >= start) & (column < end)

    site_content = WebsiteContent.website_id
    in_library = WebsiteContent.is_excluded.is_(False)
    prior_index = aliased(IndexingHistory)
    already_confirmed = select(prior_index.id).where(
        prior_index.website_content_id == IndexingHistory.website_content_id,
        prior_index.url == IndexingHistory.url,
        prior_index.outcome == "indexed",
        prior_index.created_at < start,
    ).exists()
    inspection = (
        select(func.count(func.distinct(IndexingHistory.website_content_id)))
        .join(WebsiteContent, WebsiteContent.id == IndexingHistory.website_content_id)
        .where(today(IndexingHistory.created_at), IndexingHistory.url == WebsiteContent.url)
        .where(in_library)
    )
    measured_gemini = (
        select(
            func.count(AiGenerationLog.id),
            func.coalesce(func.sum(AiGenerationLog.measured_input_tokens), 0),
            func.coalesce(func.sum(AiGenerationLog.measured_output_tokens), 0),
        )
        .outerjoin(AiProvider, AiProvider.id == AiGenerationLog.ai_provider_id)
        .where(
            or_(
                AiProvider.provider_type == "gemini",
                and_(
                    AiGenerationLog.ai_provider_id.is_(None),
                    AiGenerationLog.model_name.ilike("gemini%"),
                ),
            ),
            AiGenerationLog.cache_hit.is_(False),
        )
        .where(today(AiGenerationLog.created_at))
    )

    def count_events(*predicates: ColumnElement[bool]) -> Select[Any]:
        return scope(
            select(func.count(AutomationEvent.id)).where(
                today(AutomationEvent.created_at), *predicates
            ),
            AutomationEvent.website_id,
        )

    queries = {
        "websites_scanned": scope(
            select(func.count(func.distinct(WebsiteScanLog.website_id))).where(
                today(WebsiteScanLog.completed_at),
                WebsiteScanLog.status.in_(("completed", "partially_completed")),
            ),
            WebsiteScanLog.website_id,
        ),
        "new_content": scope(
            select(func.count(WebsiteContent.id)).where(
                in_library, today(WebsiteContent.first_discovered_at)
            ),
            site_content,
        ),
        "updated_content": scope(
            select(func.count(func.distinct(ContentRevision.content_id)))
            .join(WebsiteContent, WebsiteContent.id == ContentRevision.content_id)
            .where(
                in_library, ContentRevision.revision_number > 1, today(ContentRevision.created_at)
            ),
            site_content,
        ),
        "keywords_extracted": scope(
            select(func.count(ContentKeyword.id))
            .join(WebsiteContent, WebsiteContent.id == ContentKeyword.website_content_id)
            .where(in_library, today(ContentKeyword.keyword_generated_at)),
            ContentKeyword.website_id,
        ),
        "pending_content_approvals": scope(
            select(func.count(ContentApproval.id))
            .join(WebsiteContent, WebsiteContent.id == ContentApproval.website_content_id)
            .where(in_library, ContentApproval.status.in_(("pending_review", "needs_rereview"))),
            ContentApproval.website_id,
        ),
        "social_drafts_generated": scope(
            select(func.count(SocialPost.id)).where(
                SocialPost.ai_generation_job_id.is_not(None), today(SocialPost.generated_at)
            ),
            SocialPost.website_id,
        ),
        "pending_social_approvals": scope(
            select(func.count(SocialPost.id)).where(
                SocialPost.status.in_(("pending_review", "needs_review")),
            ),
            SocialPost.website_id,
        ),
        "published_posts": scope(
            select(func.count(PublicationRecord.id)).where(
                PublicationRecord.outcome.in_(("published", "manually_published")),
                today(PublicationRecord.published_at),
            ),
            PublicationRecord.website_id,
        ),
        "urls_inspected": scope(
            inspection.where(
                IndexingHistory.outcome.in_(("indexed", "ready", "not_indexed", "failed")),
                IndexingHistory.inspection_status.not_in(
                    ("inspection_error", "quota_exceeded", "unsupported_property")
                ),
            ),
            IndexingHistory.website_id,
        ),
        "newly_indexed_urls": scope(
            inspection.where(IndexingHistory.outcome == "indexed", ~already_confirmed),
            IndexingHistory.website_id,
        ),
        "backlinks_verified": scope(
            select(func.count(SocialPost.id)).where(
                SocialPost.backlink_status == "found", today(SocialPost.backlink_checked_at)
            ),
            SocialPost.website_id,
        ),
        "failed_tasks": count_events(AutomationEvent.status == "failed"),
        "deferred_tasks": count_events(AutomationEvent.status == "deferred"),
        "blocked_dependencies": count_events(AutomationEvent.status == "blocked"),
        "resource_guardian_events": count_events(AutomationEvent.error_code == "RESOURCE_GUARDIAN"),
    }
    counts = db.execute(
        select(*(query.scalar_subquery().label(key) for key, query in queries.items()))
    ).mappings().one()
    requests, input_tokens, output_tokens = db.execute(
        scope(measured_gemini, AiGenerationLog.website_id)
    ).one()
    return {
        **{key: int(value or 0) for key, value in counts.items()},
        "gemini_requests": int(requests),
        "gemini_input_tokens": int(input_tokens),
        "gemini_output_tokens": int(output_tokens),
    }
