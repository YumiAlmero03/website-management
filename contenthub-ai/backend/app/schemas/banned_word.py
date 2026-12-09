from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.base import ensure_utc
from app.schemas.common import PaginationMeta


class BannedWordCreateRequest(BaseModel):
    phrase: str = Field(min_length=1, max_length=4096)
    enabled: bool = True


class BannedWordUpdateRequest(BaseModel):
    phrase: str | None = Field(default=None, min_length=1, max_length=4096)
    enabled: bool | None = None

    @model_validator(mode="after")
    def require_change(self) -> BannedWordUpdateRequest:
        fields = self.model_fields_set
        if not fields:
            raise ValueError("Provide a word or phrase or change its enabled status.")
        if any(getattr(self, field) is None for field in fields):
            raise ValueError("A changed field requires a value.")
        return self


class BannedWordImportRequest(BaseModel):
    text: str = Field(min_length=1, max_length=250_000)


class BannedWordImportResponse(BaseModel):
    added: int
    skipped: int


class BannedWordResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    phrase: str
    enabled: bool
    created_at: datetime
    updated_at: datetime

    @field_validator("created_at", "updated_at")
    @classmethod
    def serialize_as_utc(cls, value: datetime) -> datetime | None:
        return ensure_utc(value)


class BannedWordListResponse(BaseModel):
    items: list[BannedWordResponse]
    meta: PaginationMeta
