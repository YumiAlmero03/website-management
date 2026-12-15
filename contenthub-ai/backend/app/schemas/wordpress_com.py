from __future__ import annotations

from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator, model_validator


class WordPressOAuthStartRequest(BaseModel):
    website_id: int = Field(gt=0)
    request_global_scope: bool = False


class WordPressOAuthCompleteRequest(BaseModel):
    state: str = Field(min_length=1, max_length=256)
    code: str | None = Field(default=None, max_length=4096)
    error: str | None = Field(default=None, max_length=128)


class WordPressAppSettingsRequest(BaseModel):
    client_id: str | None = Field(default=None, max_length=200)
    client_secret: str | None = Field(default=None, max_length=4096)
    timezone: str | None = Field(default=None, max_length=64)

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return "Asia/Manila"
        try:
            ZoneInfo(cleaned)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Invalid IANA timezone: '{cleaned}'.") from exc
        return cleaned


class WordPressDefaultsRequest(BaseModel):
    categories: list[int] = Field(default_factory=list, max_length=100)
    tags: list[int] = Field(default_factory=list, max_length=100)


class WordPressRescheduleRequest(BaseModel):
    scheduled_at: datetime

    @model_validator(mode="after")
    def require_timezone(self) -> WordPressRescheduleRequest:
        if self.scheduled_at.utcoffset() is None:
            raise ValueError("Scheduled publication time must include a timezone.")
        return self


class WordPressPostUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=500)
    content: str | None = Field(default=None, max_length=500_000)
    excerpt: str | None = Field(default=None, max_length=500)
    slug: str | None = Field(default=None, max_length=255)
    categories: list[int] | None = Field(default=None, max_length=100)
    tags: list[int] | None = Field(default=None, max_length=100)
    featured_media: int | None = Field(default=None, ge=0)
    status: Literal["draft", "publish", "future"] | None = None
