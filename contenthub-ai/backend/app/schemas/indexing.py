from datetime import datetime

from pydantic import BaseModel, Field


class IndexingStatusResponse(BaseModel):
    state: str
    progress: int = 0
    total: int = 0
    processed: int = 0
    indexed: int = 0
    skipped: int = 0
    ready: int = 0
    failed: int = 0


class IndexingAccountTestResponse(BaseModel):
    connected: bool
    account_email: str
    property_url: str
    verified_at: datetime


class RecordIndexingRequest(BaseModel):
    content_id: int = Field(gt=0)
    requested_at: datetime | None = None


class RecordedIndexingRequest(BaseModel):
    content_id: int
    url: str
    requested_at: datetime


class GoogleSubmissionResponse(BaseModel):
    website_id: int
    status: str
    urls_targeted: int = 0
    urls_submitted: int = 0
    urls_failed: int = 0
    urls_skipped: int = 0
    sitemaps_submitted: int = 0
    sitemaps_failed: int = 0
    sitemap_urls: list[str] = Field(default_factory=list)
    permission_denied: bool = False
    quota_exceeded: bool = False
    message: str
    ran_at: datetime
