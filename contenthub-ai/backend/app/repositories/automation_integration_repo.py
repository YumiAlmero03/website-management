from __future__ import annotations

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.models.ai_generation_job import AiGenerationJob
from app.models.content_approval import ContentApproval
from app.models.content_keyword import ContentKeyword
from app.models.social_post import SocialPost
from app.models.website_content import WebsiteContent
from app.models.website_scan_log import WebsiteScanLog
from app.schemas.keyword_approval import APPROVAL_ELIGIBLE_CONTENT_TYPES


class AutomationIntegrationRepository:
    """Candidate selection for existing domain workers."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def scan_for_run(self, website_id: int, trigger_type: str) -> WebsiteScanLog | None:
        return self.db.scalar(
            select(WebsiteScanLog)
            .where(
                WebsiteScanLog.website_id == website_id,
                WebsiteScanLog.trigger_type == trigger_type,
            )
            .order_by(WebsiteScanLog.id.desc())
            .limit(1)
        )

    def keyword_candidates(self, website_id: int, limit: int) -> list[WebsiteContent]:
        stmt = (
            select(WebsiteContent)
            .outerjoin(ContentKeyword, ContentKeyword.website_content_id == WebsiteContent.id)
            .outerjoin(ContentApproval, ContentApproval.website_content_id == WebsiteContent.id)
            .where(
                WebsiteContent.website_id == website_id,
                WebsiteContent.extraction_status == "extracted",
                WebsiteContent.is_excluded.is_(False),
                WebsiteContent.content_type.in_(APPROVAL_ELIGIBLE_CONTENT_TYPES),
                ContentKeyword.id.is_(None),
                or_(ContentApproval.id.is_(None), ContentApproval.status != "rejected"),
            )
            .order_by(WebsiteContent.id)
            .limit(limit)
        )
        return list(self.db.scalars(stmt))

    def approval_candidates(self, website_id: int, limit: int) -> list[WebsiteContent]:
        stmt = (
            select(WebsiteContent)
            .outerjoin(ContentApproval, ContentApproval.website_content_id == WebsiteContent.id)
            .where(
                WebsiteContent.website_id == website_id,
                WebsiteContent.extraction_status == "extracted",
                WebsiteContent.is_excluded.is_(False),
                WebsiteContent.content_type.in_(APPROVAL_ELIGIBLE_CONTENT_TYPES),
                or_(
                    ContentApproval.id.is_(None),
                    ContentApproval.status == "awaiting_extraction",
                    and_(
                        ContentApproval.submitted_content_hash.is_not(None),
                        ContentApproval.submitted_content_hash != WebsiteContent.content_hash,
                    ),
                    ContentApproval.classified_content_type != WebsiteContent.content_type,
                ),
            )
            .order_by(WebsiteContent.id)
            .limit(limit)
        )
        return list(self.db.scalars(stmt))

    def lock_review(self, content_id: int) -> ContentApproval | None:
        return self.db.scalar(
            select(ContentApproval)
            .where(ContentApproval.website_content_id == content_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    def lock_keyword(self, content_id: int) -> ContentKeyword | None:
        return self.db.scalar(
            select(ContentKeyword)
            .where(ContentKeyword.website_content_id == content_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    def social_candidate(
        self, website_id: int, profile_ids: list[int], *, require_published_at: bool
    ) -> WebsiteContent | None:
        from app.models.backlink_indexing import BacklinkRecord
        from app.models.platform import Platform
        from app.models.social_profile import SocialProfile

        existing_job = (
            select(AiGenerationJob.id)
            .where(
                AiGenerationJob.website_content_id == WebsiteContent.id,
                AiGenerationJob.job_type == "social_generation",
                AiGenerationJob.trigger_type == "auto_scan",
            )
            .exists()
        )
        profile_platforms = list(
            self.db.scalars(
                select(SocialProfile.platform_id).where(SocialProfile.id.in_(profile_ids))
            )
        )
        platform_keys = list(
            self.db.scalars(
                select(Platform.platform_key).where(Platform.id.in_(profile_platforms))
            )
        )
        profile_has_draft = (
            select(SocialPost.id)
            .where(
                SocialPost.website_content_id == WebsiteContent.id,
                or_(
                    SocialPost.social_profile_id.in_(profile_ids),
                    SocialPost.platform_id.in_(profile_platforms),
                ),
                SocialPost.status.notin_(("archived", "rejected")),
            )
            .exists()
        )
        platform_has_backlink = (
            select(BacklinkRecord.id)
            .where(
                BacklinkRecord.root_website_id == website_id,
                BacklinkRecord.target_content_id == WebsiteContent.id,
                BacklinkRecord.platform_key.in_(platform_keys),
            )
            .exists()
        )
        stmt = (
            select(WebsiteContent)
            .join(ContentApproval, ContentApproval.website_content_id == WebsiteContent.id)
            .join(ContentKeyword, ContentKeyword.website_content_id == WebsiteContent.id)
            .where(
                WebsiteContent.website_id == website_id,
                WebsiteContent.is_excluded.is_(False),
                WebsiteContent.is_historical_baseline.is_(False),
                WebsiteContent.extraction_status == "extracted",
                WebsiteContent.content_type == "blog_post",
                ContentApproval.status == "approved",
                ContentApproval.exclude_from_backlinks.is_(False),
                ContentApproval.submitted_content_hash == WebsiteContent.content_hash,
                ContentKeyword.approval_status == "approved",
                ~existing_job,
                ~profile_has_draft,
                ~platform_has_backlink,
            )
            .order_by(WebsiteContent.id)
            .limit(1)
        )
        if require_published_at:
            stmt = stmt.where(WebsiteContent.published_at.is_not(None))
        return self.db.scalar(stmt)

    def social_job_for_run(self, website_id: int, run_id: int) -> AiGenerationJob | None:
        return self.db.scalar(
            select(AiGenerationJob)
            .where(
                AiGenerationJob.website_id == website_id,
                AiGenerationJob.job_type == "social_generation",
                AiGenerationJob.trigger_type == "auto_scan",
                AiGenerationJob.job_payload_json["automation_run_id"].as_integer() == run_id,
            )
            .limit(1)
        )
