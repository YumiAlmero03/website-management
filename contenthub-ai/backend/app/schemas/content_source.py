from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit, urlunsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

SourceType = Literal[
    "facebook",
    "instagram",
    "x",
    "threads",
    "telegram",
    "youtube",
    "sports_schedule",
    "website_page",
    "news_feed",
    "rss_feed",
    "manual_reference",
    "custom",
]
UsageMode = Literal[
    "share_original", "use_reference", "summarize", "extract_schedule", "generate_ideas"
]
SportsStatus = Literal[
    "scheduled", "rescheduled", "postponed", "cancelled", "completed", "live", "unknown"
]

UniqueIDList = Annotated[list[Annotated[int, Field(gt=0)]], Field(max_length=100)]
SourceName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Instructions = Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)]
PlatformKey = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]


def public_http_url(value: str) -> str:
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in {None, 80, 443}
            or any(character.isspace() or ord(character) < 32 for character in value)
            or "\\" in value
        ):
            raise ValueError
        hostname = parsed.hostname.lower()
        host = f"[{hostname}]" if ":" in hostname else hostname
        port = parsed.port
        default_port = 443 if parsed.scheme == "https" else 80
        netloc = f"{host}:{port}" if port and port != default_port else host
    except ValueError as exc:
        raise ValueError(
            "Provide an HTTP(S) URL without credentials using a standard port."
        ) from exc
    return urlunsplit((parsed.scheme, netloc, parsed.path or "/", parsed.query, ""))


SourceURL = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=2048),
    AfterValidator(public_http_url),
]


class SourceValues(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: SourceName
    source_type: SourceType
    source_url: SourceURL | None = None
    usage_modes: list[UsageMode] = Field(min_length=1, max_length=5)
    record_fetch_instructions: Instructions | None = None
    instructions: Instructions | None = None
    platform_instructions: dict[PlatformKey, Instructions] = Field(
        default_factory=dict, max_length=30
    )
    refresh_interval_minutes: int = Field(default=1440, ge=15, le=525_600)
    is_active: bool = True
    website_ids: UniqueIDList = Field(default_factory=list)
    medium_ids: UniqueIDList = Field(default_factory=list)

    @field_validator("usage_modes", "website_ids", "medium_ids")
    @classmethod
    def unique_values(cls, values: list) -> list:
        return list(dict.fromkeys(values))

    @model_validator(mode="after")
    def check_source_type(self) -> SourceValues:
        if self.source_type not in {"manual_reference", "custom"} and not self.source_url:
            raise ValueError("A source URL is required for the selected source type.")
        if self.source_type != "sports_schedule" and "extract_schedule" in self.usage_modes:
            raise ValueError("Schedule extraction requires a sports schedule source.")
        return self


class SourceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: SourceName | None = None
    source_type: SourceType | None = None
    source_url: SourceURL | None = None
    usage_modes: list[UsageMode] | None = Field(default=None, min_length=1, max_length=5)
    record_fetch_instructions: Instructions | None = None
    instructions: Instructions | None = None
    platform_instructions: dict[PlatformKey, Instructions] | None = Field(
        default=None, max_length=30
    )
    refresh_interval_minutes: int | None = Field(default=None, ge=15, le=525_600)
    is_active: bool | None = None
    website_ids: UniqueIDList | None = None
    medium_ids: UniqueIDList | None = None


class SourceResponse(SourceValues):
    id: int
    last_refresh_counts: dict[str, int] | None = None
    archived_at: datetime | None
    last_checked_at: datetime | None
    last_success_at: datetime | None
    retry_after_at: datetime | None = None
    retrieval_status: str
    retrieval_message: str | None
    created_at: datetime
    updated_at: datetime


class SourceRefreshRequest(BaseModel):
    website_id: int | None = Field(default=None, gt=0)


class ManualSourceItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_url: SourceURL
    original_id: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
        | None
    ) = None
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    extracted_text: Annotated[str, StringConstraints(strip_whitespace=True, max_length=12000)] = ""
    published_at: datetime | None = None

    @field_validator("published_at")
    @classmethod
    def publication_has_timezone(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.utcoffset() is None:
            raise ValueError("Specify an explicit timezone offset for the publication timestamp.")
        return value


class SourceItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    structured_data: dict[str, Any] | None = None

    id: int
    source_id: int
    source_url: str
    original_id: str | None
    title: str
    extracted_text: str
    published_at: datetime | None
    retrieved_at: datetime
    content_hash: str
    retrieval_method: str


class ManualSportsItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_url: SourceURL
    original_id: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)
    ]
    sport: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    league: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    team_a: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    team_b: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    starts_at: datetime | None = None
    source_timezone: str | None = Field(default=None, max_length=64)
    status: SportsStatus
    venue: Annotated[str, StringConstraints(strip_whitespace=True, max_length=255)] | None = None

    @model_validator(mode="after")
    def check_match(self) -> ManualSportsItem:
        if self.team_a.casefold() == self.team_b.casefold():
            raise ValueError("The two teams must be distinct.")
        if self.starts_at is not None and self.starts_at.utcoffset() is None:
            raise ValueError("Specify an explicit timezone offset for the match timestamp.")
        if self.source_timezone:
            try:
                timezone = ZoneInfo(self.source_timezone)
            except (ValueError, ZoneInfoNotFoundError) as exc:
                raise ValueError("Specify a valid IANA source timezone.") from exc
            if (
                self.starts_at
                and self.starts_at.astimezone(timezone).utcoffset() != self.starts_at.utcoffset()
            ):
                raise ValueError("The match timestamp offset must agree with the source timezone.")
        return self


class SportsItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    structured_data: dict[str, Any] | None = None

    id: int
    source_id: int
    source_url: str
    original_id: str
    sport: str
    league: str
    team_a: str
    team_b: str
    starts_at: datetime | None
    starts_at_manila: datetime | None = None
    source_timezone: str | None
    reported_date: str | None
    reported_time: str | None
    status: SportsStatus
    venue: str | None
    updated_at: datetime
