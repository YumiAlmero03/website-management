from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.models.content_approval import ContentApproval
from app.models.content_keyword import ContentKeyword
from app.models.website_content import WebsiteContent
from app.models.website_discovery_source import WebsiteDiscoverySource

BLOG_LINK_TYPES = ("homepage", "page", "game_page", "blog_post")


@dataclass(frozen=True)
class BlogLinkRecord:
    content_id: int
    url: str
    canonical_url: str
    content_type: str
    title: str
    summary: str | None
    keywords: list[str] | None
    approved_primary: str | None
    approved_keywords: list[str] | None
    approved_anchors: list[str] | None


class BlogLinkRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def candidates(self, website_id: int) -> Iterator[BlogLinkRecord]:
        content = WebsiteContent
        keyword = ContentKeyword
        approval = ContentApproval
        query = (
            select(
                content.id,
                content.url,
                content.canonical_url,
                content.content_type,
                content.title,
                func.left(
                    func.coalesce(
                        func.nullif(content.meta_description, ""), content.optimized_context
                    ),
                    700,
                ),
                content.keywords,
                keyword.focus_keyphrase,
                keyword.secondary_keywords_json,
                keyword.anchor_text_variations_json,
            )
            .outerjoin(
                keyword,
                and_(
                    keyword.website_content_id == content.id,
                    keyword.website_id == website_id,
                    keyword.approval_status == "approved",
                ),
            )
            .outerjoin(approval, approval.website_content_id == content.id)
            .where(
                content.website_id == website_id,
                content.content_type.in_(BLOG_LINK_TYPES),
                content.is_excluded.is_(False),
                content.extraction_status == "extracted",
                content.status.not_in(("archived", "excluded", "failed", "removed", "rejected")),
                or_(content.http_status.is_(None), content.http_status.between(200, 299)),
                or_(approval.id.is_(None), approval.status != "rejected"),
                ~select(ContentKeyword.id)
                .where(
                    ContentKeyword.website_content_id == content.id,
                    ContentKeyword.approval_status == "rejected",
                )
                .correlate(content)
                .exists(),
            )
            .order_by(content.id)
        )
        for row in self.db.execute(query).tuples():
            yield BlogLinkRecord(*row)

    def has_homepage_record(self, website_id: int) -> bool:
        return (
            self.db.scalar(
                select(WebsiteContent.id)
                .where(
                    WebsiteContent.website_id == website_id,
                    WebsiteContent.content_type == "homepage",
                )
                .limit(1)
            )
            is not None
        )

    def verified_homepage_url(self, website_id: int) -> str | None:
        source = WebsiteDiscoverySource
        return self.db.scalar(
            select(source.endpoint_url)
            .where(
                source.website_id == website_id,
                source.source_type == "homepage",
                source.is_enabled.is_(True),
                source.last_status_code.between(200, 299),
                source.last_error.is_(None),
            )
            .order_by(source.last_success_at.desc(), source.id.desc())
            .limit(1)
        )
