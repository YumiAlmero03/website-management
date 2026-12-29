from __future__ import annotations

import html
import math
import re
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.core.social_identity import normalize_social_platform_key as _normalize_social_platform_key
from app.models.base import ensure_utc, utc_now_naive
from app.models.medium import (
    Medium,
    MediumManualTask,
    MediumPlatform,
    MediumReservation,
    WebsiteMediumAssignment,
)
from app.models.social_profile import SocialProfile
from app.repositories.editorial_repo import SQLAlchemyEditorialRepository
from app.repositories.medium_repo import MediumRepository
from app.schemas.medium import (
    POSTING_FREQUENCY_SUFFIXES,
    Counts,
    LegacyProfileLink,
    ManualTaskCreate,
    ManualTaskResponse,
    ManualTaskUpdate,
    MediumCreate,
    MediumPlatformCreate,
    MediumPlatformResponse,
    MediumPlatformUpdate,
    MediumPublishedItem,
    MediumPublishedList,
    MediumResponse,
    MediumUpdate,
    PostingFrequency,
    PostingLimits,
    PostingPeriods,
    PostingTargetsResponse,
    PostType,
    ReservationResponse,
    TelegraphMediumStatus,
    WebsiteAllocation,
    WordPressComMediumStatus,
)
from app.services.match_eligibility import MATCH_REVIEW_MESSAGE

MANILA = ZoneInfo("Asia/Manila")
POST_TYPES = frozenset({"backlink_post", "random_post"})
LIFECYCLE = {
    "planned": frozenset({"reserved", "published", "failed", "cancelled"}),
    "reserved": frozenset({"published", "failed", "cancelled"}),
}
_PLATFORM_KEYS = {"twitter": "x", "x_twitter": "x", "custom_social": "custom"}
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _strip_html_excerpt(raw: str | None, max_len: int = 220) -> str:
    cleaned = html.unescape(_HTML_TAG_RE.sub(" ", raw or ""))
    collapsed = " ".join(cleaned.split())
    if len(collapsed) <= max_len:
        return collapsed
    return collapsed[: max_len - 1].rstrip() + "…"


def _first_line_title(raw: str | None, fallback: str, max_len: int = 120) -> str:
    for line in (raw or "").splitlines():
        cleaned = " ".join(html.unescape(_HTML_TAG_RE.sub(" ", line)).split())
        if cleaned:
            if len(cleaned) <= max_len:
                return cleaned
            return cleaned[: max_len - 1].rstrip() + "…"
    return fallback


def _utc_naive(dt: datetime) -> datetime:
    return (dt.astimezone(UTC) if dt.tzinfo else dt).replace(tzinfo=None, microsecond=0)


def _midnight(day: date) -> datetime:
    return _utc_naive(datetime.combine(day, time.min, tzinfo=MANILA))


def _bounds(day: date) -> tuple[datetime, datetime, datetime, datetime, datetime, datetime]:
    first = day.replace(day=1)
    month_end = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    week_start = day - timedelta(days=day.weekday())
    return (
        _midnight(day),
        _midnight(day + timedelta(days=1)),
        _midnight(week_start),
        _midnight(week_start + timedelta(days=7)),
        _midnight(first),
        _midnight(month_end),
    )


def _reservation_window(
    bounds: tuple[datetime, datetime, datetime, datetime, datetime, datetime],
) -> tuple[datetime, datetime]:
    return min(bounds[2], bounds[4]), max(bounds[3], bounds[5])


def _url(value: object | None) -> str | None:
    if value is None:
        return None
    url = str(value)
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise ValidationAppError("Enter a valid HTTP(S) URL.") from exc
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
    ):
        raise ValidationAppError("Use an HTTP(S) URL without embedded credentials.")
    return url


def _account_limit_fields(post: str) -> dict[PostingFrequency, str]:
    return {
        frequency: f"{post}_posts_per_{suffix}"
        for frequency, suffix in POSTING_FREQUENCY_SUFFIXES.items()
    }


def _single_account_limit(
    limits: dict[PostingFrequency, int | None],
) -> tuple[int | None, PostingFrequency | None, bool]:
    configured = [
        (frequency, limit) for frequency, limit in limits.items() if limit is not None
    ]
    if len(configured) == 1:
        frequency, limit = configured[0]
        return limit, frequency, False
    return None, None, len(configured) > 1


def _synchronize_account_limits(changes: dict[str, Any], current: Medium | None = None) -> None:
    # Keep compatibility cap columns synchronized for reservations and existing clients.
    for post in ("backlink", "random"):
        count_key = f"{post}_post_count"
        frequency_key = f"{post}_post_frequency"
        fields = _account_limit_fields(post)
        if count_key in changes:
            for frequency, field in fields.items():
                changes[field] = changes[count_key] if changes[frequency_key] == frequency else None
            continue
        if any(field in changes for field in fields.values()):
            count, frequency, _needs_review = _single_account_limit({
                period: changes.get(field, getattr(current, field, None))
                for period, field in fields.items()
            })
            changes[count_key] = count
            changes[frequency_key] = frequency
        elif current is None:
            changes[count_key] = 0
            changes[frequency_key] = "daily"
            changes[fields["daily"]] = 0


def _account_limit_response(medium: Medium) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for post in ("backlink", "random"):
        fields = _account_limit_fields(post)
        count, frequency, needs_review = _single_account_limit({
            period: getattr(medium, field) for period, field in fields.items()
        })
        values[f"{post}_post_count"] = count
        values[f"{post}_post_frequency"] = frequency
        values[f"{post}_post_limits_need_review"] = needs_review
    return values


def _period_counts(
    rows: list[tuple[str, str, datetime, int]],
    caps: Medium | WebsiteMediumAssignment,
    post_type: str,
    bounds: tuple[datetime, datetime, datetime, datetime, datetime, datetime],
    website_id: int | None = None,
) -> PostingPeriods:
    day_start, day_end, week_start, week_end, month_start, month_end = bounds
    prefix = post_type.removesuffix("_post")

    def count(start: datetime, end: datetime, limit: int | None) -> Counts:
        totals = Counter(
            status
            for kind, status, instant, site in rows
            if kind == post_type
            and start <= instant < end
            and (website_id is None or site == website_id)
        )
        used = totals["planned"] + totals["reserved"] + totals["published"]
        return Counts(
            limit=limit,
            planned=totals["planned"],
            reserved=totals["reserved"],
            published=totals["published"],
            failed=totals["failed"],
            cancelled=totals["cancelled"],
            remaining=None if limit is None else max(0, limit - used),
        )

    return PostingPeriods(
        daily=count(day_start, day_end, getattr(caps, f"{prefix}_posts_per_day")),
        weekly=count(week_start, week_end, getattr(caps, f"{prefix}_posts_per_week")),
        monthly=count(month_start, month_end, getattr(caps, f"{prefix}_posts_per_month")),
    )


class MediumService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = MediumRepository(db)

    def _medium(self, medium_id: int, *, lock: bool = False) -> tuple[Medium, MediumPlatform]:
        medium = self.repo.medium(medium_id, lock=lock)
        if medium is None:
            raise NotFoundError("Medium account not found.")
        return medium, self._platform(medium.platform_id, lock=lock)

    def _platform(self, platform_id: int, *, lock: bool = False) -> MediumPlatform:
        platform = self.repo.platform(platform_id, lock=lock)
        if platform is None:
            raise NotFoundError("Medium platform not found.")
        return platform

    def _validate_sites(self, website_ids: set[int]) -> None:
        if self.repo.website_ids(website_ids) != website_ids:
            raise NotFoundError("One or more assigned websites do not exist.")

    def _validate_active_site(self, website_id: int) -> None:
        status = self.repo.website_status(website_id)
        if status is None:
            raise NotFoundError("Website not found.")
        if status != "active":
            raise ConflictError("Activate this website before using it with mediums.")

    @staticmethod
    def _telegraph_status(editorial: list[Any]) -> TelegraphMediumStatus:
        profile = next((item for item in editorial if item.platform == "telegraph"), None)
        if profile is None:
            return TelegraphMediumStatus()
        cfg = profile.settings_json or {}
        return TelegraphMediumStatus(
            configured=True,
            profile_id=profile.id,
            short_name=cfg.get("short_name"),
            author_name=cfg.get("author_name"),
            author_url=cfg.get("author_url"),
            has_credentials=bool(profile.encrypted_credentials),
            enabled=bool(profile.enabled),
            auto_publish_enabled=bool(getattr(profile, "auto_publish_enabled", False)),
            connection_status=profile.connection_status,
            last_verified_at=ensure_utc(profile.last_verified_at),
        )

    def _wordpress_com_status(self, editorial: list[Any]) -> WordPressComMediumStatus:
        profile = next((item for item in editorial if item.platform == "wordpress_com"), None)
        if profile is None:
            return WordPressComMediumStatus()
        cfg = profile.settings_json or {}
        latest_fn = getattr(self.repo, "latest_published_at_for_profile", None)
        latest = latest_fn(profile.id) if callable(latest_fn) else None
        credentials_unreadable = False
        credential_warning: str | None = None
        if profile.encrypted_credentials:
            try:
                from app.config import get_settings
                from app.core.exceptions import ConfigurationError, SecretDecryptionError
                from app.core.security import decrypt_secret
                from app.services.wordpress_com_service import WP_SECRET_DECRYPT_WARNING

                decrypt_secret(profile.encrypted_credentials, get_settings().app_encryption_key)
            except SecretDecryptionError:
                credentials_unreadable = True
                credential_warning = WP_SECRET_DECRYPT_WARNING
            except ConfigurationError:
                pass
        has_token = (
            False
            if credentials_unreadable
            else bool(
                cfg.get("has_access_token")
                if "has_access_token" in cfg
                else (profile.encrypted_credentials and profile.connection_status == "connected")
            )
        )
        return WordPressComMediumStatus(
            configured=True,
            connected=has_token and profile.connection_status == "connected",
            profile_id=profile.id,
            client_id=cfg.get("client_id") or None,
            has_client_secret=(
                False if credentials_unreadable else bool(cfg.get("has_client_secret", False))
            ),
            credentials_unreadable=credentials_unreadable,
            credential_warning=credential_warning,
            timezone=str(cfg.get("timezone") or "Asia/Manila"),
            site_id=profile.account_id,
            site_url=profile.destination_url,
            connection_status="error" if credentials_unreadable else profile.connection_status,
            granted_scopes=list(cfg.get("granted_scopes") or []),
            default_categories=list(cfg.get("default_categories") or []),
            default_tags=list(cfg.get("default_tags") or []),
            last_verified_at=ensure_utc(profile.last_verified_at),
            last_successful_publication=ensure_utc(latest),
        )

    def _response(
        self,
        medium: Medium,
        platform: MediumPlatform,
        *,
        active_site_ids: list[int] | None = None,
        published_count: int = 0,
    ) -> MediumResponse:
        assigned = self.repo.assignments(medium.id)
        site_ids = (
            active_site_ids if active_site_ids is not None else self.repo.active_website_ids()
        )
        social = (
            self.repo.social_profiles(medium.id)
            if platform.category in {"social", "manual"}
            else []
        )
        editorial = (
            self.repo.editorial_profiles(medium.id) if platform.category == "editorial" else []
        )
        telegraph = self._telegraph_status(editorial) if platform.key == "telegraph" else None
        wordpress_com = (
            self._wordpress_com_status(editorial) if platform.key == "wordpress_com" else None
        )
        return MediumResponse(
            id=medium.id,
            account_name=medium.account_name,
            category=platform.category,
            platform_id=platform.id,
            platform_key=platform.key,
            platform_name=platform.name,
            profile_url=medium.profile_url,
            notes=medium.notes,
            ai_instructions=medium.ai_instructions,
            article_min_words=medium.article_min_words,
            article_max_words=medium.article_max_words,
            featured_image_enabled=bool(getattr(medium, "featured_image_enabled", True)),
            is_active=medium.is_active,
            is_archived=medium.is_archived,
            assigned_website_ids=site_ids,
            website_allocations=[WebsiteAllocation.model_validate(item) for item in assigned],
            social_profiles=[
                LegacyProfileLink(
                    id=profile.id,
                    website_id=profile.website_id,
                    profile_name=profile.profile_name,
                    platform=native.platform_key,
                    is_active=profile.is_active,
                )
                for profile, native in social
            ],
            editorial_profiles=[
                LegacyProfileLink(
                    id=profile.id,
                    website_id=profile.website_id,
                    profile_name=profile.name,
                    platform=profile.platform,
                    is_active=profile.enabled,
                )
                for profile in editorial
            ],
            telegraph=telegraph,
            wordpress_com=wordpress_com,
            published_count=published_count,
            backlink_posts_per_day=medium.backlink_posts_per_day,
            backlink_posts_per_week=medium.backlink_posts_per_week,
            backlink_posts_per_month=medium.backlink_posts_per_month,
            random_posts_per_day=medium.random_posts_per_day,
            random_posts_per_week=medium.random_posts_per_week,
            random_posts_per_month=medium.random_posts_per_month,
            created_at=ensure_utc(medium.created_at),
            updated_at=ensure_utc(medium.updated_at),
            **_account_limit_response(medium),
        )

    def _assign(self, medium_id: int, website_id: int) -> None:
        if self.repo.assignment(medium_id, website_id, lock=True) is None:
            self.db.add(WebsiteMediumAssignment(medium_id=medium_id, website_id=website_id))

    def _replace_assignments(self, medium_id: int, website_ids: list[int]) -> None:
        requested = set(website_ids)
        self._validate_sites(requested)
        existing = {item.website_id: item for item in self.repo.assignments(medium_id, lock=True)}
        for site_id in existing.keys() - requested:
            self.db.delete(existing[site_id])
        for site_id in requested - existing.keys():
            self.db.add(WebsiteMediumAssignment(medium_id=medium_id, website_id=site_id))

    def list_platforms(self, category: str | None = None) -> list[MediumPlatformResponse]:
        return [
            MediumPlatformResponse.model_validate(platform)
            for platform in self.repo.platforms(category)
        ]

    def create_platform(self, data: MediumPlatformCreate) -> MediumPlatformResponse:
        if self.repo.platform_by_key(data.category, data.key):
            raise ConflictError("This platform key already exists in the category.")
        platform = MediumPlatform(**data.model_dump())
        self.db.add(platform)
        try:
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            raise ConflictError("This platform key already exists in the category.") from exc
        return MediumPlatformResponse.model_validate(platform)

    def update_platform(
        self,
        platform_id: int,
        data: MediumPlatformUpdate,
    ) -> MediumPlatformResponse:
        platform = self._platform(platform_id)
        for key, value in data.model_dump(exclude_none=True).items():
            setattr(platform, key, value)
        self.db.commit()
        return MediumPlatformResponse.model_validate(platform)

    def list_mediums(
        self,
        *,
        category: str | None = None,
        website_id: int | None = None,
        search: str | None = None,
        include_archived: bool = False,
        is_active: bool | None = None,
    ) -> list[MediumResponse]:
        active_site_ids = self.repo.active_website_ids()
        published_counts = Counter(item.medium_id for item in self._collect_published_items())
        return [
            self._response(
                medium,
                platform,
                active_site_ids=active_site_ids,
                published_count=published_counts.get(medium.id, 0),
            )
            for medium, platform in self.repo.mediums(
                category=category,
                website_id=website_id,
                search=search,
                include_archived=include_archived,
                is_active=is_active,
            )
        ]

    def get_medium(self, medium_id: int) -> MediumResponse:
        medium, platform = self._medium(medium_id)
        published_count = len(self._collect_published_items(medium_id=medium.id))
        return self._response(medium, platform, published_count=published_count)

    @staticmethod
    def _clean_ai_instructions(value: str | None) -> str | None:
        trimmed = (value or "").strip()
        return trimmed or None

    def create_medium(self, data: MediumCreate) -> MediumResponse:
        platform = self._platform(data.platform_id)
        if not platform.is_active:
            raise ConflictError("Enable the platform before adding an account.")
        if platform.category == "social":
            existing = self.repo.existing_social_medium(platform.id, lock=True)
            if existing is not None:
                raise ConflictError(
                    f"A shared {platform.name} medium already exists ('{existing.account_name}'). "
                    f"Use and edit that single {platform.name} medium for all websites."
                )
        if platform.category != "editorial" and data.article_min_words is not None:
            raise ValidationAppError("Article length is available for editorial Mediums only.")
        values = data.model_dump(
            exclude_unset=True,
            exclude={"assigned_website_ids", "profile_url", "ai_instructions"},
        )
        _synchronize_account_limits(values)
        medium = Medium(
            **values,
            profile_url=_url(data.profile_url),
            ai_instructions=self._clean_ai_instructions(data.ai_instructions),
        )
        self.db.add(medium)
        self.db.commit()
        return self._response(medium, platform)

    def update_medium(self, medium_id: int, data: MediumUpdate) -> MediumResponse:
        medium, platform = self._medium(medium_id, lock=True)
        changes = data.model_dump(exclude_unset=True)
        changes.pop("assigned_website_ids", None)
        platform_id = changes.pop("platform_id", None)
        if platform_id is not None and platform_id != platform.id:
            proposed = self._platform(platform_id)
            if proposed.category == "social":
                existing = self.repo.existing_social_medium(
                    proposed.id, exclude_id=medium.id, lock=True
                )
                if existing is not None:
                    raise ConflictError(
                        f"A shared {proposed.name} medium already exists "
                        f"('{existing.account_name}')."
                    )
            if (
                medium.is_archived
                or not proposed.is_active
                or self.repo.reservations(medium.id, None, 1)
                or self.repo.social_profiles(medium.id)
                or self.repo.editorial_profiles(medium.id)
            ):
                raise ConflictError("Choose a new account for a destination with existing history.")
            changes["platform_id"] = platform_id
            platform = proposed
        if platform.category != "editorial" and (
            changes.get("article_min_words", medium.article_min_words) is not None
        ):
            raise ValidationAppError("Article length is available for editorial Mediums only.")
        if changes.get("is_active") and (medium.is_archived or not platform.is_active):
            raise ConflictError("An archived account or disabled platform cannot be enabled.")
        for key in ("account_name", "notes", "is_active", "featured_image_enabled"):
            if key in changes and changes[key] is None:
                raise ValidationAppError(f"{key.replace('_', ' ').capitalize()} cannot be null.")
        if "profile_url" in changes:
            changes["profile_url"] = _url(data.profile_url)
        if "ai_instructions" in changes:
            changes["ai_instructions"] = self._clean_ai_instructions(data.ai_instructions)
        _synchronize_account_limits(changes, medium)
        for key, value in changes.items():
            setattr(medium, key, value)
        self.db.commit()
        return self._response(medium, platform)

    def archive_medium(self, medium_id: int) -> MediumResponse:
        medium, platform = self._medium(medium_id, lock=True)
        medium.is_archived = True
        medium.is_active = False
        self.db.commit()
        return self._response(medium, platform)

    def assign(self, medium_id: int, website_id: int) -> MediumResponse:
        medium, platform = self._medium(medium_id, lock=True)
        if medium.is_archived:
            raise ConflictError("An archived account cannot receive a new assignment.")
        self._validate_active_site(website_id)
        self._assign(medium_id, website_id)
        self.db.commit()
        return self._response(medium, platform)

    def unassign(self, medium_id: int, website_id: int) -> MediumResponse:
        medium, platform = self._medium(medium_id, lock=True)
        if assignment := self.repo.assignment(medium_id, website_id, lock=True):
            self.db.delete(assignment)
        self.db.commit()
        return self._response(medium, platform)

    def set_allocation(
        self,
        medium_id: int,
        website_id: int,
        limits: PostingLimits,
    ) -> MediumResponse:
        medium, platform = self._medium(medium_id, lock=True)
        self._validate_active_site(website_id)
        row = self.repo.assignment(medium_id, website_id, lock=True)
        if row is None:
            row = WebsiteMediumAssignment(medium_id=medium_id, website_id=website_id)
            self.db.add(row)
        for key, value in limits.model_dump().items():
            setattr(row, key, value)
        self.db.commit()
        return self._response(medium, platform)

    def link_social_profile(
        self,
        medium_id: int,
        website_id: int,
        profile_id: int | None,
    ) -> MediumResponse:
        medium, platform = self._medium(medium_id, lock=True)
        if platform.category not in {"social", "manual"}:
            raise ValidationAppError("Choose a Social or Manual medium for a social profile.")
        if medium.is_archived:
            raise ConflictError("An archived account cannot receive a new assignment.")
        self._validate_active_site(website_id)
        if profile_id is not None:
            record = self.repo.social_profile(profile_id, lock=True)
            if record is None or record[0].website_id != website_id:
                raise NotFoundError("Social profile not found on the selected website.")
            profile, native = record
            expected = _PLATFORM_KEYS.get(platform.key, platform.key)
            actual = _PLATFORM_KEYS.get(native.platform_key, native.platform_key)
            if expected != actual:
                raise ConflictError("The legacy profile belongs to a different platform.")
            if platform.category == "manual" and profile.publishing_method != "manual":
                raise ConflictError("An API profile cannot be linked to a Manual account.")
            profile.medium_id = medium.id
        self._assign(medium.id, website_id)
        self.db.commit()
        return self._response(medium, platform)

    def validate_assignment(
        self,
        medium_id: int,
        website_id: int,
        expected_category: str | None = None,
    ) -> Medium:
        medium, platform = self._medium(medium_id)
        if expected_category and platform.category != expected_category:
            raise ValidationAppError(f"Select a {expected_category.title()} medium.")
        if medium.is_archived or not medium.is_active or not platform.is_active:
            raise ConflictError("This medium account or its platform is disabled.")
        self._validate_active_site(website_id)
        return medium

    def posting_targets(
        self,
        medium_id: int,
        day: date | None = None,
        website_id: int | None = None,
    ) -> PostingTargetsResponse:
        medium, platform = self._medium(medium_id)
        target = day or datetime.now(MANILA).date()
        bounds = _bounds(target)
        win_start, win_end = _reservation_window(bounds)
        rows = self.repo.reservations_for_window(medium_id, win_start, win_end)
        allocation = self.repo.assignment(medium_id, website_id) if website_id is not None else None
        per_site_shared = platform.category == "social" and website_id is not None

        def periods(kind: str) -> PostingPeriods:
            shared = _period_counts(
                rows, medium, kind, bounds, website_id if per_site_shared else None
            )
            if website_id is None:
                return shared
            site_caps = allocation or WebsiteMediumAssignment(
                medium_id=medium_id,
                website_id=website_id,
            )
            local = _period_counts(rows, site_caps, kind, bounds, website_id)
            for own, account in (
                (local.daily, shared.daily),
                (local.weekly, shared.weekly),
                (local.monthly, shared.monthly),
            ):
                remaining = [r for r in (own.remaining, account.remaining) if r is not None]
                own.remaining = min(remaining) if remaining else None
            return local

        return PostingTargetsResponse(
            medium_id=medium_id,
            date=target,
            backlink_post=periods("backlink_post"),
            random_post=periods("random_post"),
        )

    def _ensure_quota_available(
        self,
        *,
        medium: Medium,
        platform_category: str = "",
        allocation: WebsiteMediumAssignment | None,
        website_id: int,
        post_type: str,
        day: date,
        rows: list[tuple[str, str, datetime, int]],
    ) -> None:
        bounds = _bounds(day)
        # Shared Social Mediums hold per-website settings across each website's own Page/account.
        medium_scope_site = website_id if platform_category == "social" else None
        targets: list[tuple[str, Medium | WebsiteMediumAssignment, int | None]] = [
            ("Medium", medium, medium_scope_site)
        ]
        if allocation is not None:
            targets.append(("Website allocation", allocation, website_id))
        for label, caps, site in targets:
            counts = _period_counts(rows, caps, post_type, bounds, site)
            for period_name, period in (
                ("daily", counts.daily),
                ("weekly", counts.weekly),
                ("monthly", counts.monthly),
            ):
                if period.remaining == 0:
                    raise ConflictError(
                        f"{label} {period_name} {post_type.replace('_', ' ')} limit reached.",
                        code="MEDIUM_POSTING_LIMIT",
                    )

    def resolve_social_medium(self, medium_id: int | None) -> Medium | None:
        if medium_id is None:
            return None
        return self.repo.medium(medium_id)

    def check_quota(
        self,
        medium_id: int,
        website_id: int,
        post_type: str,
        scheduled_at: datetime,
        *,
        exclude_key_prefix: str | None = None,
        exclude_reservation_id: int | None = None,
        social_profile_id: int | None = None,
    ) -> None:
        if post_type not in POST_TYPES:
            raise ValidationAppError("Choose a backlink or random posting type.")
        instant = _utc_naive(scheduled_at)
        medium, platform = self._medium(medium_id)
        if not medium.is_active or medium.is_archived or not platform.is_active:
            raise ConflictError("This medium account or its platform is disabled.")
        self._validate_active_site(website_id)
        allocation = self.repo.assignment(medium_id, website_id)
        day = instant.replace(tzinfo=UTC).astimezone(MANILA).date()
        bounds = _bounds(day)
        win_start, win_end = _reservation_window(bounds)
        rows = self.repo.reservations_for_window(
            medium_id, win_start, win_end,
            exclude_key_prefix=exclude_key_prefix,
            exclude_reservation_id=exclude_reservation_id,
            social_profile_id=social_profile_id if platform.category == "social" else None,
        )
        self._ensure_quota_available(
            medium=medium,
            platform_category=platform.category,
            allocation=allocation,
            website_id=website_id,
            post_type=post_type,
            day=day,
            rows=rows,
        )

    def cancel_reservations_for_prefix(
        self,
        medium_id: int,
        prefix: str,
        *,
        commit: bool = False,
    ) -> int:
        cancelled = 0
        for row in self.repo.active_reservations_by_key_prefix(medium_id, prefix):
            row.status = "cancelled"
            cancelled += 1
        if cancelled:
            self.db.flush()
            if commit:
                self.db.commit()
        return cancelled

    def transition_reservations_for_prefix(
        self,
        medium_id: int,
        prefix: str,
        status: str,
        *,
        published_url: str | None = None,
        published_at: datetime | None = None,
        commit: bool = False,
    ) -> int:
        changed = 0
        for row in self.repo.active_reservations_by_key_prefix(medium_id, prefix):
            if status in LIFECYCLE.get(row.status, ()):
                row.status = status
                if status == "published":
                    row.published_url = _url(published_url)
                    row.published_at = _utc_naive(published_at or utc_now_naive())
                changed += 1
        if changed:
            self.db.flush()
            if commit:
                self.db.commit()
        return changed

    def reserve(
        self,
        medium_id: int,
        website_id: int,
        post_type: str,
        scheduled_at: datetime,
        idempotency_key: str,
        *,
        planned: bool = False,
        commit: bool = False,
        allow_existing: bool = True,
        planned_slot_offset: int | None = None,
        social_profile_id: int | None = None,
        social_post_id: int | None = None,
    ) -> MediumReservation:
        if post_type not in POST_TYPES:
            raise ValidationAppError("Choose a backlink or random posting type.")
        instant = _utc_naive(scheduled_at)
        # Every producer takes this account lock before reading slots. The slot
        # read itself is current under MySQL REPEATABLE READ, even when the
        # caller's planner opened an earlier consistent-read snapshot.
        medium, platform = self._medium(medium_id, lock=True)
        existing = self.repo.reservation_by_key(medium_id, idempotency_key, lock=True)
        if (
            existing is not None
            and not allow_existing
            and existing.status == "cancelled"
            and idempotency_key.startswith(("weekly_social:", "weekly_manual:"))
            and self.repo.manual_task_by_reservation(existing.id) is None
        ):
            self.db.delete(existing)
            self.db.flush()
            existing = None
        if existing is not None:
            if not allow_existing:
                raise ConflictError(
                    "This posting slot is already reserved.", code="MEDIUM_POSTING_SLOT_EXISTS"
                )
            if (existing.website_id, existing.post_type, existing.scheduled_at) != (
                website_id,
                post_type,
                instant,
            ):
                raise ConflictError("This request key belongs to a different posting slot.")
            if commit:
                self.db.commit()
            return existing
        if not medium.is_active or medium.is_archived or not platform.is_active:
            raise ConflictError("This medium account or its platform is disabled.")
        self._validate_active_site(website_id)
        allocation = self.repo.assignment(medium_id, website_id, lock=True)

        day = instant.replace(tzinfo=UTC).astimezone(MANILA).date()
        bounds = _bounds(day)
        win_start, win_end = _reservation_window(bounds)
        rows = self.repo.reservations_for_window(
            medium_id, win_start, win_end, lock=True,
            social_profile_id=social_profile_id if platform.category == "social" else None,
        )
        if planned_slot_offset is not None:
            day_start, day_end = bounds[:2]
            used_today = [
                (status, booked_at)
                for kind, status, booked_at, site_id in rows
                if kind == post_type
                and status in {"planned", "reserved", "published"}
                and day_start <= booked_at < day_end
                and (platform.category != "social" or site_id == website_id)
            ]
            if len(used_today) > planned_slot_offset or any(
                booked_at == instant and status in {"planned", "reserved"}
                for status, booked_at in used_today
            ):
                raise ConflictError(
                    "This posting slot is already reserved.", code="MEDIUM_POSTING_SLOT_EXISTS"
                )
        self._ensure_quota_available(
            medium=medium,
            platform_category=platform.category,
            allocation=allocation,
            website_id=website_id,
            post_type=post_type,
            day=day,
            rows=rows,
        )

        row = MediumReservation(
            medium_id=medium_id,
            website_id=website_id,
            post_type=post_type,
            scheduled_at=instant,
            status="planned" if planned else "reserved",
            idempotency_key=idempotency_key,
            social_profile_id=social_profile_id,
            social_post_id=social_post_id,
        )
        self.db.add(row)
        self.db.flush()
        if commit:
            self.db.commit()
        return row

    @staticmethod
    def reservation_response(row: MediumReservation) -> ReservationResponse:
        return ReservationResponse(
            id=row.id,
            medium_id=row.medium_id,
            website_id=row.website_id,
            post_type=row.post_type,
            scheduled_at=ensure_utc(row.scheduled_at),
            status=row.status,
            published_at=ensure_utc(row.published_at),
            published_url=row.published_url,
        )

    def list_reservations(
        self,
        medium_id: int,
        website_id: int | None = None,
        limit: int = 100,
    ) -> list[ReservationResponse]:
        self._medium(medium_id)
        return [
            self.reservation_response(row)
            for row in self.repo.reservations(medium_id, website_id, limit)
        ]

    def validate_reservation_for_publication(
        self,
        medium_id: int,
        reservation_id: int,
        website_id: int,
        *,
        publish_at: datetime | None = None,
        require_due: bool = True,
    ) -> MediumReservation:
        medium, platform = self._medium(medium_id, lock=True)
        self._validate_active_site(website_id)
        allocation = self.repo.assignment(medium_id, website_id, lock=True)
        if medium.is_archived or not medium.is_active or not platform.is_active:
            raise ConflictError("Enable this medium account and its platform before publication.")
        row = self.repo.reservation(medium_id, reservation_id, lock=True)
        if row is None or row.website_id != website_id:
            raise NotFoundError("Posting reservation not found for this website.")
        if row.status not in ("planned", "reserved"):
            raise ConflictError("This posting slot is no longer available.")
        now = _utc_naive(publish_at or utc_now_naive())
        due_day = row.scheduled_at.replace(tzinfo=UTC).astimezone(MANILA).date()
        if require_due and row.scheduled_at > now:
            raise ConflictError(
                "Publication cannot run before its reserved schedule time.",
                code="MEDIUM_SLOT_NOT_DUE",
            )
        bounds = _bounds(due_day)
        win_start, win_end = _reservation_window(bounds)
        social = platform.category == "social"
        rows = self.repo.reservations_for_window(
            medium_id, win_start, win_end, lock=True,
            social_profile_id=row.social_profile_id if social else None,
        )
        targets: list[tuple[Medium | WebsiteMediumAssignment, int | None]] = [
            (medium, website_id if social else None)
        ]
        if allocation is not None:
            targets.append((allocation, website_id))
        for caps, site in targets:
            counts = _period_counts(rows, caps, row.post_type, bounds, site)
            for period in (counts.daily, counts.weekly, counts.monthly):
                if (
                    period.limit is not None
                    and period.planned + period.reserved + period.published > period.limit
                ):
                    raise ConflictError(
                        "Current posting limits do not cover this reservation.",
                        code="MEDIUM_POSTING_LIMIT",
                    )
        return row

    def transition_reservation(
        self,
        medium_id: int,
        reservation_id: int,
        status: str,
        *,
        published_url: str | None = None,
        published_at: datetime | None = None,
        commit: bool = False,
    ) -> MediumReservation:
        self._medium(medium_id, lock=True)
        row = self.repo.reservation(medium_id, reservation_id, lock=True)
        if row is None:
            raise NotFoundError("Posting reservation not found.")
        if status == row.status:
            if published_url and published_url != row.published_url:
                raise ConflictError("A different publication URL has already been recorded.")
            if commit:
                self.db.commit()
            return row
        if status not in LIFECYCLE.get(row.status, ()):
            raise ConflictError(f"Cannot change a {row.status} reservation to {status}.")
        row.status = status
        if status == "published":
            row.published_url = _url(published_url)
            row.published_at = _utc_naive(published_at or utc_now_naive())
        self.db.flush()
        if commit:
            self.db.commit()
        return row

    def release_reservation(self, medium_id: int, reservation_id: int) -> None:
        """Delete an unpublished editorial reservation so the slot and key can be replanned."""
        self._medium(medium_id, lock=True)
        row = self.repo.reservation(medium_id, reservation_id, lock=True)
        if row is None:
            return
        if row.status == "published":
            raise ConflictError("Cannot remove a topic with a published medium record.")
        if self.repo.manual_task_by_reservation(row.id) is not None:
            self.transition_reservation(medium_id, row.id, "cancelled")
            return
        self.db.delete(row)
        self.db.flush()

    def reassign_reservation_medium(
        self,
        *,
        old_medium_id: int | None,
        reservation_id: int | None,
        new_medium_id: int,
        website_id: int,
        topic_id: int,
        post_type: str | None = None,
        scheduled_at: datetime | None = None,
    ) -> MediumReservation:
        """Move an unpublished editorial topic reservation to another active Editorial medium."""
        self.validate_assignment(new_medium_id, website_id, expected_category="editorial")
        old_row: MediumReservation | None = None
        if old_medium_id is not None and reservation_id is not None:
            old_row = self.repo.reservation(old_medium_id, reservation_id, lock=True)
            if old_row is not None and old_row.status == "published":
                raise ConflictError("Cannot change the medium of an already published topic.")
        effective_post_type = (
            (old_row.post_type if old_row is not None else None)
            or post_type
            or "backlink_post"
        )
        now = utc_now_naive()
        effective_scheduled_at = (
            _utc_naive(scheduled_at)
            if scheduled_at is not None
            else (old_row.scheduled_at if old_row is not None else now)
        )
        key = f"topic-reassign:{topic_id}:m{new_medium_id}:{uuid4().hex[:8]}"
        try:
            new_row = self.reserve(
                new_medium_id,
                website_id,
                effective_post_type,
                effective_scheduled_at,
                key,
                planned=False,
                commit=False,
                allow_existing=False,
            )
        except ConflictError as exc:
            if (
                effective_scheduled_at < now
                and exc.code in {"MEDIUM_POSTING_LIMIT", "MEDIUM_POSTING_SLOT_EXISTS"}
            ):
                new_row = self.reserve(
                    new_medium_id,
                    website_id,
                    effective_post_type,
                    now,
                    f"topic-reassign:{topic_id}:m{new_medium_id}:{uuid4().hex[:8]}",
                    planned=False,
                    commit=False,
                    allow_existing=False,
                )
            else:
                raise
        if old_medium_id is not None and reservation_id is not None and old_row is not None:
            self.release_reservation(old_medium_id, reservation_id)
        return new_row

    def reschedule_reservation(
        self,
        medium_id: int,
        reservation_id: int,
        scheduled_at: datetime,
        *,
        commit: bool = False,
    ) -> MediumReservation:
        """Move an unpublished reservation to another date/time while respecting limits."""
        instant = _utc_naive(scheduled_at)
        medium, platform = self._medium(medium_id, lock=True)
        row = self.repo.reservation(medium_id, reservation_id, lock=True)
        if row is None:
            raise NotFoundError("Posting reservation not found.")
        if row.status not in {"planned", "reserved"}:
            raise ConflictError(f"Cannot reschedule a {row.status} posting slot.")
        if row.scheduled_at == instant:
            return row
        if not medium.is_active or medium.is_archived or not platform.is_active:
            raise ConflictError("This medium account or its platform is disabled.")
        self._validate_active_site(row.website_id)
        allocation = self.repo.assignment(medium_id, row.website_id, lock=True)

        day = instant.replace(tzinfo=UTC).astimezone(MANILA).date()
        bounds = _bounds(day)
        win_start, win_end = _reservation_window(bounds)
        rows = self.repo.reservations_for_window(
            medium_id,
            win_start,
            win_end,
            lock=True,
            exclude_reservation_id=row.id,
            social_profile_id=row.social_profile_id if platform.category == "social" else None,
        )
        self._ensure_quota_available(
            medium=medium,
            platform_category=platform.category,
            allocation=allocation,
            website_id=row.website_id,
            post_type=row.post_type,
            day=day,
            rows=rows,
        )
        row.scheduled_at = instant
        self.db.flush()
        if commit:
            self.db.commit()
        return row

    @staticmethod
    def _manual_response(
        task: MediumManualTask,
        row: MediumReservation,
        medium: Medium,
    ) -> ManualTaskResponse:
        status = (
            "completed"
            if row.status == "published"
            else "cancelled"
            if row.status in {"cancelled", "failed"}
            else "awaiting_source_update"
            if task.match_reference and not task.match_reference.get("source_item_id")
            else "pending"
        )
        return ManualTaskResponse(
            id=task.id,
            reservation_id=task.reservation_id,
            medium_id=medium.id,
            account_name=medium.account_name,
            profile_url=medium.profile_url,
            website_id=row.website_id,
            post_type=row.post_type,
            scheduled_at=ensure_utc(row.scheduled_at),
            status=status,
            caption=task.caption,
            target_url=task.target_url,
            media_urls=task.media_urls,
            instructions=task.instructions,
            published_url=row.published_url,
            completed_at=ensure_utc(task.completed_at),
        )

    def list_manual_tasks(
        self,
        *,
        medium_id: int | None = None,
        website_id: int | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[ManualTaskResponse]:
        return [
            self._manual_response(task, reservation, medium)
            for task, reservation, medium in self.repo.manual_tasks(
                medium_id=medium_id,
                website_id=website_id,
                status=status,
                limit=limit,
            )
        ]

    def create_manual_task(
        self,
        medium_id: int,
        data: ManualTaskCreate,
        *,
        planned: bool = False,
        allow_existing: bool = True,
        planned_slot_offset: int | None = None,
        match_reference: dict[str, Any] | None = None,
    ) -> ManualTaskResponse:
        medium, platform = self._medium(medium_id, lock=True)
        if platform.category != "manual":
            raise ValidationAppError("Choose a Manual medium for a manual posting task.")
        caption = data.caption.strip()
        if not caption:
            raise ValidationAppError("Enter the prepared content for this task.")
        target = _url(data.target_url)
        if data.post_type == "backlink_post" and (
            not target or not self.repo.approval_matches(data.website_id, target)
        ):
            raise ValidationAppError(
                "Select a target URL with currently approved content and keywords."
            )
        media = [url for item in data.media_urls if (url := _url(item)) is not None]
        values = {
            "caption": caption,
            "match_reference": match_reference,
            "target_url": target,
            "media_urls": media,
            "instructions": data.instructions,
        }
        row = self.reserve(
            medium.id,
            data.website_id,
            data.post_type,
            data.scheduled_at,
            data.idempotency_key,
            planned=planned,
            allow_existing=allow_existing,
            planned_slot_offset=planned_slot_offset,
        )
        task = self.repo.manual_task_by_reservation(row.id)
        if task:
            if any(getattr(task, name) != value for name, value in values.items()):
                raise ConflictError("This request key belongs to a different manual task.")
        else:
            if row.status not in LIFECYCLE:
                raise ConflictError("The posting slot is no longer available.")
            task = MediumManualTask(reservation_id=row.id, **values)
            self.db.add(task)
            self.db.flush()
        self.db.commit()
        return self._manual_response(task, row, medium)

    def update_manual_task(self, task_id: int, data: ManualTaskUpdate) -> ManualTaskResponse:
        record = self.repo.manual_task(task_id)
        if record is None:
            raise NotFoundError("Manual posting task not found.")
        _original, row = record
        medium, _ = self._medium(row.medium_id, lock=True)
        current = self.repo.reservation(medium.id, row.id, lock=True)
        task = self.repo.manual_task_by_reservation(row.id)
        if current is None or task is None:
            raise NotFoundError("Manual posting task not found.")
        if current.status not in LIFECYCLE:
            raise ConflictError("Only a pending manual task can be edited.")
        fields = data.model_fields_set
        if "caption" in fields:
            if not (caption := (data.caption or "").strip()):
                raise ValidationAppError("Enter the prepared content for this task.")
            task.caption = caption
        if "instructions" in fields:
            task.instructions = data.instructions or ""
        if "media_urls" in fields:
            task.media_urls = [url for item in data.media_urls or [] if (url := _url(item))]
        if "target_url" in fields:
            url = _url(data.target_url)
            if current.post_type == "backlink_post" and (
                not url or not self.repo.approval_matches(current.website_id, url)
            ):
                raise ValidationAppError(
                    "Select a target with current approved content and keywords."
                )
            task.target_url = url
        self.db.commit()
        return self._manual_response(task, current, medium)

    def finish_manual_task(
        self,
        task_id: int,
        *,
        completed: bool,
        published_url: object | None = None,
    ) -> ManualTaskResponse:
        record = self.repo.manual_task(task_id)
        if record is None:
            raise NotFoundError("Manual posting task not found.")
        _original, row = record
        medium, platform = self._medium(row.medium_id, lock=True)
        current = self.repo.reservation(medium.id, row.id, lock=True)
        task = self.repo.manual_task_by_reservation(row.id)
        if current is None or task is None:
            raise NotFoundError("Manual posting task not found.")
        url = _url(published_url)
        if (
            completed and current.status in LIFECYCLE and task.match_reference
            and not SQLAlchemyEditorialRepository(self.db).match_reference_is_current(
                task.match_reference, current.website_id, medium.id,
                max(current.scheduled_at, utc_now_naive()),
            )
        ):
            raise ConflictError(MATCH_REVIEW_MESSAGE)
        if (
            completed
            and current.post_type == "backlink_post"
            and platform.key != "email"
            and not (url or current.published_url)
        ):
            raise ValidationAppError("Enter the actual published URL for this backlink post.")
        row = self.transition_reservation(
            medium.id,
            current.id,
            "published" if completed else "cancelled",
            published_url=url,
        )
        if completed:
            task.completed_at = task.completed_at or row.published_at
        self.db.commit()
        return self._manual_response(task, row, medium)

    def _collect_published_items(
        self,
        *,
        medium_id: int | None = None,
    ) -> list[MediumPublishedItem]:
        medium_pairs = self.repo.all_mediums_with_platforms()
        medium_map: dict[int, tuple[Medium, MediumPlatform]] = {
            med.id: (med, plat) for med, plat in medium_pairs
        }
        website_names = self.repo.website_names()

        def resolve_social_medium(
            profile: SocialProfile | None,
            platform_key: str,
        ) -> tuple[Medium, MediumPlatform] | None:
            if profile is None:
                return None
            if profile.medium_id is not None and profile.medium_id in medium_map:
                return medium_map[profile.medium_id]
            norm_key = _normalize_social_platform_key(platform_key)
            prof_name = profile.profile_name.strip().lower()
            prof_url = (profile.profile_url or "").strip().rstrip("/").lower()
            for med, plat in medium_pairs:
                if plat.category != "social" or plat.key != norm_key:
                    continue
                med_url = (med.profile_url or "").strip().rstrip("/").lower()
                if med.account_name.strip().lower() == prof_name or (
                    prof_url and med_url and med_url == prof_url
                ):
                    return med, plat
            return None

        items: list[MediumPublishedItem] = []

        # 1. Published editorial articles (WordPress, Blogger, Telegraph, etc.)
        seen_article_ids: set[int] = set()
        seen_article_mediums: set[tuple[int, int]] = set()
        for pub, article, topic, profile in self.repo.published_article_records():
            seen_article_ids.add(article.id)
            mid = pub.medium_id or (profile.medium_id if profile else None) or topic.medium_id
            if mid is None or mid not in medium_map:
                continue
            if medium_id is not None and mid != medium_id:
                continue
            if (article.id, mid) in seen_article_mediums:
                continue
            seen_article_mediums.add((article.id, mid))
            med, mplat = medium_map[mid]
            post_type: PostType = (
                "random_post" if topic.post_type == "random_post" else "backlink_post"
            )
            is_random = post_type == "random_post"
            title = (article.title or topic.title or f"Article #{article.id}").strip()
            excerpt = (
                _strip_html_excerpt(article.body_html)
                or _strip_html_excerpt(article.meta_description)
                or _strip_html_excerpt(article.body_markdown)
            )
            items.append(
                MediumPublishedItem(
                    id=f"article-pub:{pub.id}",
                    source_kind="article",
                    medium_id=med.id,
                    medium_name=med.account_name,
                    medium_category=mplat.category,
                    platform_key=mplat.key,
                    platform_name=mplat.name,
                    website_id=None if is_random else article.website_id,
                    website_name=(
                        None
                        if is_random
                        else website_names.get(article.website_id, f"Website #{article.website_id}")
                    ),
                    post_type=post_type,
                    title=title,
                    excerpt=excerpt,
                    published_url=pub.published_url,
                    target_url=None if is_random else ((topic.target_url or "").strip() or None),
                    status="published",
                    api_verified=bool(pub.api_verified),
                    administrator_reported=bool(pub.administrator_reported),
                    published_at=ensure_utc(pub.published_at or pub.created_at),
                    article_id=article.id,
                    editor_path=f"/articles?id={article.id}&website_id={article.website_id}",
                )
            )

        for article, topic, reservation in self.repo.published_articles_without_records(
            seen_article_ids
        ):
            mid = (reservation.medium_id if reservation else None) or topic.medium_id
            if mid is None or mid not in medium_map:
                continue
            if medium_id is not None and mid != medium_id:
                continue
            med, mplat = medium_map[mid]
            post_type = "random_post" if topic.post_type == "random_post" else "backlink_post"
            is_random = post_type == "random_post"
            title = (article.title or topic.title or f"Article #{article.id}").strip()
            excerpt = (
                _strip_html_excerpt(article.body_html)
                or _strip_html_excerpt(article.meta_description)
                or _strip_html_excerpt(article.body_markdown)
            )
            items.append(
                MediumPublishedItem(
                    id=f"article:{article.id}",
                    source_kind="article",
                    medium_id=med.id,
                    medium_name=med.account_name,
                    medium_category=mplat.category,
                    platform_key=mplat.key,
                    platform_name=mplat.name,
                    website_id=None if is_random else article.website_id,
                    website_name=(
                        None
                        if is_random
                        else website_names.get(article.website_id, f"Website #{article.website_id}")
                    ),
                    post_type=post_type,
                    title=title,
                    excerpt=excerpt,
                    published_url=reservation.published_url if reservation else None,
                    target_url=None if is_random else ((topic.target_url or "").strip() or None),
                    status="published",
                    api_verified=False,
                    administrator_reported=True,
                    published_at=ensure_utc(
                        (reservation.published_at if reservation else None) or article.updated_at
                    ),
                    article_id=article.id,
                    editor_path=f"/articles?id={article.id}&website_id={article.website_id}",
                )
            )

        # 2. Published social posts (Facebook, X / Twitter, etc.)
        latest_record_by_post: dict[int, Any] = {}
        orphan_records: list[tuple[Any, SocialProfile | None]] = []
        for rec, profile in self.repo.published_social_records():
            if rec.social_post_id is None:
                orphan_records.append((rec, profile))
            elif rec.social_post_id not in latest_record_by_post:
                latest_record_by_post[rec.social_post_id] = rec

        for post, profile, platform in self.repo.published_social_posts():
            resolved = resolve_social_medium(profile, platform.platform_key)
            if resolved is None:
                continue
            med, mplat = resolved
            if medium_id is not None and med.id != medium_id:
                continue
            pub_rec = latest_record_by_post.get(post.id)
            dest_url = (
                post.target_url_with_utm
                or post.source_url
                or (pub_rec.source_url if pub_rec else None)
                or ""
            ).strip() or None
            is_random = (post.website_content_id is None) and (dest_url is None)
            post_type = "random_post" if is_random else "backlink_post"
            title = (post.title or "").strip() or _first_line_title(
                post.caption or post.assembled_content, f"Social post #{post.id}"
            )
            excerpt = _strip_html_excerpt(post.assembled_content or post.caption)
            pub_url = (
                pub_rec.published_url if pub_rec and pub_rec.published_url else None
            ) or post.published_url
            is_manual = (post.publishing_status == "manually_published") or (
                pub_rec is not None
                and (
                    pub_rec.outcome == "manually_published"
                    or pub_rec.publishing_method == "manual"
                    or pub_rec.verification_status == "self_reported"
                )
            )
            api_verified = (not is_manual) and (
                post.verification_status in {"verified", "api_verified"}
                or (
                    pub_rec is not None
                    and pub_rec.outcome == "published"
                    and pub_rec.publishing_method == "api"
                )
            )
            pub_at = (
                (pub_rec.published_at if pub_rec else None)
                or post.published_at
                or post.updated_at
            )
            items.append(
                MediumPublishedItem(
                    id=f"social:{post.id}",
                    source_kind="social_post",
                    medium_id=med.id,
                    medium_name=med.account_name,
                    medium_category=mplat.category,
                    platform_key=mplat.key,
                    platform_name=mplat.name,
                    website_id=None if is_random else post.website_id,
                    website_name=(
                        None
                        if is_random
                        else website_names.get(post.website_id, f"Website #{post.website_id}")
                    ),
                    post_type=post_type,
                    title=title,
                    excerpt=excerpt,
                    published_url=pub_url,
                    target_url=None if is_random else dest_url,
                    status="published",
                    api_verified=api_verified,
                    administrator_reported=is_manual,
                    published_at=ensure_utc(pub_at),
                    social_post_id=post.id,
                    editor_path=f"/social-media?post_id={post.id}",
                )
            )

        for rec, profile in orphan_records:
            resolved = resolve_social_medium(profile, rec.platform_key)
            if resolved is None:
                continue
            med, mplat = resolved
            if medium_id is not None and med.id != medium_id:
                continue
            dest_url = (rec.source_url or "").strip() or None
            is_random = (rec.website_content_id is None) and (dest_url is None)
            post_type = "random_post" if is_random else "backlink_post"
            title = (rec.source_title_snapshot or "").strip() or _first_line_title(
                rec.caption_snapshot, f"Published post #{rec.id}"
            )
            excerpt = _strip_html_excerpt(rec.caption_snapshot)
            is_manual = (
                rec.outcome == "manually_published"
                or rec.publishing_method == "manual"
                or rec.verification_status == "self_reported"
            )
            api_verified = (not is_manual) and (
                rec.outcome == "published" and rec.publishing_method == "api"
            )
            items.append(
                MediumPublishedItem(
                    id=f"pub-record:{rec.id}",
                    source_kind="social_post",
                    medium_id=med.id,
                    medium_name=med.account_name,
                    medium_category=mplat.category,
                    platform_key=mplat.key,
                    platform_name=mplat.name,
                    website_id=None if is_random else rec.website_id,
                    website_name=(
                        None
                        if is_random
                        else (website_names.get(rec.website_id) or rec.website_name_snapshot)
                    ),
                    post_type=post_type,
                    title=title,
                    excerpt=excerpt,
                    published_url=rec.published_url,
                    target_url=None if is_random else dest_url,
                    status="published",
                    api_verified=api_verified,
                    administrator_reported=is_manual,
                    published_at=ensure_utc(rec.published_at or rec.created_at),
                    editor_path="/social-media",
                )
            )

        # 3. Completed manual posting tasks
        for task, reservation, med, mplat in self.repo.completed_manual_tasks():
            if medium_id is not None and med.id != medium_id:
                continue
            post_type = (
                "random_post" if reservation.post_type == "random_post" else "backlink_post"
            )
            is_random = post_type == "random_post"
            title = _first_line_title(task.caption, f"Manual post #{task.id}")
            excerpt = _strip_html_excerpt(task.caption)
            items.append(
                MediumPublishedItem(
                    id=f"manual:{task.id}",
                    source_kind="manual_task",
                    medium_id=med.id,
                    medium_name=med.account_name,
                    medium_category=mplat.category,
                    platform_key=mplat.key,
                    platform_name=mplat.name,
                    website_id=None if is_random else reservation.website_id,
                    website_name=(
                        None
                        if is_random
                        else website_names.get(
                            reservation.website_id, f"Website #{reservation.website_id}"
                        )
                    ),
                    post_type=post_type,
                    title=title,
                    excerpt=excerpt,
                    published_url=reservation.published_url,
                    target_url=None if is_random else ((task.target_url or "").strip() or None),
                    status="published",
                    api_verified=False,
                    administrator_reported=True,
                    published_at=ensure_utc(
                        reservation.published_at or task.completed_at or reservation.scheduled_at
                    ),
                    manual_task_id=task.id,
                )
            )

        epoch = datetime.min.replace(tzinfo=UTC)
        items.sort(key=lambda item: (item.published_at or epoch, item.id), reverse=True)
        return items

    def list_published(
        self,
        *,
        medium_id: int | None = None,
        ensure_medium_exists: bool = False,
        category: str | None = None,
        source_kind: str | None = None,
        website_id: int | None = None,
        post_type: str | None = None,
        search: str | None = None,
        page: int = 1,
        page_size: int = 25,
    ) -> MediumPublishedList:
        if ensure_medium_exists and medium_id is not None:
            self._medium(medium_id)
        items = self._collect_published_items(medium_id=medium_id)
        if category is not None:
            items = [item for item in items if item.medium_category == category]
        if source_kind is not None:
            items = [item for item in items if item.source_kind == source_kind]
        if website_id is not None:
            items = [item for item in items if item.website_id == website_id]
        if post_type is not None:
            items = [item for item in items if item.post_type == post_type]
        if search:
            needle = search.strip().lower()
            if needle:
                items = [
                    item
                    for item in items
                    if needle in item.title.lower()
                    or needle in item.excerpt.lower()
                    or needle in item.medium_name.lower()
                    or needle in item.platform_name.lower()
                    or needle in (item.website_name or "random").lower()
                    or needle in (item.published_url or "").lower()
                    or needle in (item.target_url or "").lower()
                ]
        total = len(items)
        total_pages = math.ceil(total / page_size) if total > 0 else 0
        start = (page - 1) * page_size
        page_items = items[start : start + page_size]
        return MediumPublishedList(
            items=page_items,
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
        )
