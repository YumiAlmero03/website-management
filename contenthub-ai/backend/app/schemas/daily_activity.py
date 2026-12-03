from datetime import date

from pydantic import BaseModel


class DailyActivityResponse(BaseModel):
    date: date
    timezone: str
    websites_scanned: int
    new_content: int
    updated_content: int
    keywords_extracted: int
    pending_content_approvals: int
    social_drafts_generated: int
    pending_social_approvals: int
    published_posts: int
    urls_inspected: int
    newly_indexed_urls: int
    backlinks_verified: int
    failed_tasks: int
    deferred_tasks: int
    blocked_dependencies: int
    gemini_requests: int
    gemini_input_tokens: int
    gemini_output_tokens: int
    resource_guardian_events: int
