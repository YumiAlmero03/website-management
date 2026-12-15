from __future__ import annotations

import hashlib
import ipaddress
import re
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.models.backlink_indexing import (
    BacklinkIndexingResult,
    BacklinkRecord,
    IndexingSubmissionHistory,
)
from app.models.base import utc_now_naive
from app.models.editorial import (
    ArticlePublicationRecord,
    ArticlePublishingProfile,
    EditorialArticle,
    EditorialArticleLink,
    EditorialTopic,
)
from app.models.medium import Medium, MediumManualTask, MediumPlatform, MediumReservation
from app.models.platform import Platform
from app.models.publishing import PublicationRecord
from app.models.social_post import SocialPost
from app.models.social_profile import SocialProfile
from app.models.website import Website
from app.services.backlink_indexing.technical_inspector import normalize_public_url
from app.services.publishers.backlinks import publication_permalink

VALID_TIERS = {"unclassified", "tier_1", "tier_2", "tier_3"}

DUPLICATE_MANUAL_PLATFORM_MESSAGE = (
    "This website already has a backlink registered for this platform. "
    "Please update the existing backlink instead."
)

_HOST_PLATFORM_HINTS: tuple[tuple[str, str], ...] = (
    ("linktr.ee", "linktree"),
    ("linktree.com", "linktree"),
    ("magly.co", "magly"),
    ("magly.com", "magly"),
    ("magly.io", "magly"),
    ("magly.me", "magly"),
    ("magly.app", "magly"),
    ("magly.ph", "magly"),
    ("magly.link", "magly"),
    ("magly.site", "magly"),
    ("telegra.ph", "telegraph"),
    ("facebook.com", "facebook"),
    ("x.com", "twitter"),
    ("twitter.com", "twitter"),
    ("reddit.com", "reddit"),
    ("quora.com", "quora"),
    ("medium.com", "medium"),
    ("linkedin.com", "linkedin"),
    ("pinterest.com", "pinterest"),
    ("wordpress.com", "wordpress_com"),
    ("blogspot.com", "blogger"),
    ("threads.net", "threads"),
    ("tumblr.com", "tumblr"),
    ("substack.com", "substack"),
)

_MANUAL_HOST_PLATFORM_KEYS: tuple[tuple[str, str], ...] = (
    ("linktr.ee", "linktree"),
    ("linktree.com", "linktree"),
    ("magly.co", "magly"),
    ("magly.com", "magly"),
    ("magly.io", "magly"),
    ("magly.me", "magly"),
    ("magly.app", "magly"),
    ("magly.ph", "magly"),
    ("magly.link", "magly"),
    ("magly.site", "magly"),
)

_NON_MANUAL_PLATFORM_HOSTS: tuple[str, ...] = (
    "telegra.ph",
    "wordpress.com",
    "blogspot.com",
    "blogger.com",
    "hashnode.dev",
    "facebook.com",
    "x.com",
    "twitter.com",
    "instagram.com",
    "youtube.com",
    "youtu.be",
    "t.me",
    "telegram.me",
    "threads.net",
    "linkedin.com",
    "pinterest.com",
)

_GENERIC_MANUAL_PLATFORM_KEYS = frozenset({"custom", "other", "manual", "email", "unclassified"})


def _strip_www(hostname: str) -> str:
    host = (hostname or "").strip().lower().rstrip(".")
    return host[4:] if host.startswith("www.") else host


def url_sha256(normalized_url: str) -> str:
    return hashlib.sha256(normalized_url.encode("utf-8")).hexdigest()


def _normalize_tier(raw: Any, *, default: str = "tier_1") -> str:
    if raw is None or not str(raw).strip():
        return default
    val = str(raw).strip().lower().replace("-", "_").replace(" ", "_")
    return val if val in VALID_TIERS else default


def infer_platform_key_from_host(hostname: str) -> str:
    host = _strip_www(hostname)
    for suffix, platform_key in _HOST_PLATFORM_HINTS:
        if host == suffix or host.endswith(f".{suffix}"):
            return platform_key
    labels = [part for part in host.split(".") if part]
    if len(labels) >= 2 and labels[-2] == "magly":
        return "magly"
    return "unclassified"


def resolve_manual_platform_for_url(db: Session, hostname: str) -> MediumPlatform | None:
    """Resolve a URL hostname to a registered Manual platform when deterministically matched."""
    bare_host = _strip_www(hostname)
    if not bare_host:
        return None
    for non_manual in _NON_MANUAL_PLATFORM_HOSTS:
        if bare_host == non_manual or bare_host.endswith(f".{non_manual}"):
            return None

    manual_platforms = list(
        db.scalars(
            select(MediumPlatform)
            .where(MediumPlatform.category == "manual")
            .order_by(MediumPlatform.id.asc())
        )
    )
    if not manual_platforms:
        return None

    by_id = {plat.id: plat for plat in manual_platforms}
    by_key = {plat.key.strip().lower(): plat for plat in manual_platforms}

    # 1. Known built-in Manual hosts (Linktree, Magly, etc.)
    for suffix, plat_key in _MANUAL_HOST_PLATFORM_KEYS:
        if (bare_host == suffix or bare_host.endswith(f".{suffix}")) and plat_key in by_key:
            return by_key[plat_key]
    labels = [part for part in bare_host.split(".") if part]
    if len(labels) >= 2 and labels[-2] == "magly" and "magly" in by_key:
        return by_key["magly"]

    # 2. Match against profile_url hosts configured on non-archived Manual mediums
    manual_mediums = list(
        db.scalars(
            select(Medium)
            .where(
                Medium.platform_id.in_(list(by_id.keys())),
                Medium.is_archived.is_(False),
                Medium.profile_url.is_not(None),
            )
            .order_by(Medium.id.asc())
        )
    )
    for medium in manual_mediums:
        prof_host = _strip_www(urlparse((medium.profile_url or "").strip()).hostname or "")
        if prof_host and (bare_host == prof_host or bare_host.endswith(f".{prof_host}")):
            return by_id.get(medium.platform_id)

    # 3. Match custom Manual platform key/name against non-TLD host labels or compact host
    non_tld_labels = {re.sub(r"[^a-z0-9]", "", part) for part in labels[:-1]}
    compact_host = re.sub(r"[^a-z0-9]", "", bare_host)
    for plat in manual_platforms:
        key_lower = plat.key.strip().lower()
        if key_lower in _GENERIC_MANUAL_PLATFORM_KEYS:
            continue
        compact_key = re.sub(r"[^a-z0-9]", "", key_lower)
        compact_name = re.sub(r"[^a-z0-9]", "", plat.name.strip().lower())
        if len(compact_key) >= 4 and (
            compact_key in non_tld_labels or compact_key == compact_host
        ):
            return plat
        if len(compact_name) >= 4 and (
            compact_name in non_tld_labels or compact_name == compact_host
        ):
            return plat

    return None


def validate_manual_backlink_url(raw_url: str) -> tuple[str, str]:
    """Validate and normalize a public HTTP(S) backlink URL without live DNS lookups."""
    stripped = (raw_url or "").strip()
    if not stripped or any(ch.isspace() for ch in stripped) or len(stripped) > 2048:
        raise ValidationAppError("Referring URL must be a valid public http/https URL.")
    parsed_raw = urlparse(stripped)
    try:
        _ = parsed_raw.port
    except ValueError as exc:
        raise ValidationAppError("Referring URL contains an invalid port.") from exc
    norm_ref = normalize_public_url(stripped)
    if not norm_ref:
        raise ValidationAppError("Referring URL must be a valid public http/https URL.")
    parsed = urlparse(norm_ref)
    ref_host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not ref_host:
        raise ValidationAppError("Referring URL hostname is invalid.")
    if ref_host in {"localhost", "localhost.localdomain"} or ref_host.endswith(
        (".localhost", ".local", ".internal")
    ):
        raise ValidationAppError("Referring URL must use a public hostname.")
    try:
        ip = ipaddress.ip_address(ref_host)
    except ValueError:
        if "." not in ref_host or ref_host.startswith(".") or ".." in ref_host:
            raise ValidationAppError(
                "Referring URL must include a valid public domain name."
            ) from None
    else:
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            raise ValidationAppError("Referring URL cannot target a private or loopback address.")
    return norm_ref, ref_host


def _append_history(
    existing: list[dict[str, Any]], entry: dict[str, Any]
) -> list[dict[str, Any]]:
    history = list(existing or [])
    marker = (entry.get("source_kind"), entry.get("record_id"), entry.get("url"))
    for row in history:
        if (row.get("source_kind"), row.get("record_id"), row.get("url")) == marker:
            return history
    history.append(entry)
    return history[-25:]


def ensure_result_row(db: Session, backlink: BacklinkRecord) -> BacklinkIndexingResult:
    result = db.scalar(
        select(BacklinkIndexingResult).where(
            BacklinkIndexingResult.backlink_record_id == backlink.id
        )
    )
    if result is not None:
        return result
    result = BacklinkIndexingResult(
        backlink_record_id=backlink.id,
        referring_url=backlink.referring_url,
        referring_url_hash=backlink.referring_url_hash,
        google_index_status=backlink.google_index_status,
        google_request_status=backlink.google_request_status,
        indexnow_status=backlink.indexnow_status,
        backlink_verification_status=backlink.backlink_verification_status,
        http_status=backlink.http_status,
        http_accessible=backlink.http_accessible,
        last_checked_at=backlink.last_checked_at,
        last_submitted_at=backlink.last_submitted_at,
        next_scheduled_check_at=backlink.next_scheduled_check_at,
    )
    db.add(result)
    db.flush()
    return result


def sync_backlink_bank_from_publications(
    db: Session, *, website_id: int | None = None
) -> dict[str, int]:
    """Synchronize Backlink Bank cleanly across editorial articles, social posts & manual tasks."""
    created = 0
    updated = 0

    mediums_by_id = {m.id: m for m in db.scalars(select(Medium))}
    medium_plats = {p.id: p for p in db.scalars(select(MediumPlatform))}

    def upsert_record(
        *,
        root_website_id: int,
        referring_url: str,
        destination_url: str | None,
        target_content_id: int | None,
        anchor_text: str | None,
        link_rel: str | None,
        platform_key: str,
        medium_id: int | None,
        medium_account_name: str | None,
        backlink_tier: str,
        parent_backlink_id: int | None,
        source_kind: str,
        published_at: Any,
        history_entry: dict[str, Any],
        manual_platform_id: int | None = None,
        article_publication_record_id: int | None = None,
        publication_record_id: int | None = None,
        social_post_id: int | None = None,
        medium_reservation_id: int | None = None,
        existing_backlink_status: str | None = None,
        existing_backlink_checked_at: Any = None,
    ) -> None:
        nonlocal created, updated
        norm_ref = normalize_public_url(referring_url)
        if not norm_ref:
            return
        ref_hash = url_sha256(norm_ref)
        ref_host = (urlparse(norm_ref).hostname or "").strip().lower().rstrip(".")
        if not ref_host:
            return
        norm_dest = normalize_public_url(destination_url) if destination_url else None

        existing = db.scalar(
            select(BacklinkRecord).where(
                BacklinkRecord.root_website_id == root_website_id,
                BacklinkRecord.referring_url_hash == ref_hash,
            )
        )
        if existing is None:
            mapped_verif = "not_checked"
            if existing_backlink_status == "found":
                mapped_verif = "verified"
            elif existing_backlink_status == "missing":
                mapped_verif = "not_found"
            elif existing_backlink_status == "check_failed":
                mapped_verif = "verification_failed"

            slot_value = manual_platform_id
            duplicate_flag = False
            if manual_platform_id is not None:
                same_platform_rows = list(
                    db.scalars(
                        select(BacklinkRecord).where(
                            BacklinkRecord.root_website_id == root_website_id,
                            BacklinkRecord.manual_platform_id == manual_platform_id,
                        )
                    )
                )
                if same_platform_rows:
                    slot_value = None
                    duplicate_flag = True
                    for dup_row in same_platform_rows:
                        dup_row.duplicate_review_required = True

            row = BacklinkRecord(
                root_website_id=root_website_id,
                backlink_tier=_normalize_tier(backlink_tier),
                medium_id=medium_id,
                manual_platform_id=manual_platform_id,
                manual_platform_slot=slot_value,
                duplicate_review_required=duplicate_flag,
                parent_backlink_id=parent_backlink_id,
                referring_url=norm_ref,
                referring_url_hash=ref_hash,
                referring_host=ref_host,
                destination_url=norm_dest,
                target_content_id=target_content_id,
                anchor_text=(anchor_text or "")[:255] or None,
                link_rel=(link_rel or "")[:100] or None,
                platform_key=platform_key[:64],
                medium_account_name=(medium_account_name or "")[:160] or None,
                source_kind=source_kind,
                article_publication_record_id=article_publication_record_id,
                publication_record_id=publication_record_id,
                social_post_id=social_post_id,
                medium_reservation_id=medium_reservation_id,
                published_at=published_at,
                publication_history_json=[history_entry],
                backlink_verification_status=mapped_verif,
                last_checked_at=existing_backlink_checked_at,
            )
            db.add(row)
            db.flush()
            ensure_result_row(db, row)
            created += 1
        else:
            changed = False
            if norm_dest and not existing.destination_url:
                existing.destination_url = norm_dest
                changed = True
            if target_content_id and not existing.target_content_id:
                existing.target_content_id = target_content_id
                changed = True
            if anchor_text and not existing.anchor_text:
                existing.anchor_text = anchor_text[:255]
                changed = True
            if medium_id and not existing.medium_id:
                existing.medium_id = medium_id
                changed = True
            if medium_account_name and not existing.medium_account_name:
                existing.medium_account_name = medium_account_name[:160]
                changed = True
            if parent_backlink_id and not existing.parent_backlink_id:
                existing.parent_backlink_id = parent_backlink_id
                changed = True
            if article_publication_record_id and not existing.article_publication_record_id:
                existing.article_publication_record_id = article_publication_record_id
                changed = True
            if publication_record_id and not existing.publication_record_id:
                existing.publication_record_id = publication_record_id
                changed = True
            if social_post_id and not existing.social_post_id:
                existing.social_post_id = social_post_id
                changed = True
            if medium_reservation_id and not existing.medium_reservation_id:
                existing.medium_reservation_id = medium_reservation_id
                changed = True
            if published_at and not existing.published_at:
                existing.published_at = published_at
                changed = True
            next_hist = _append_history(existing.publication_history_json, history_entry)
            if next_hist != existing.publication_history_json:
                existing.publication_history_json = next_hist
                changed = True
            ensure_result_row(db, existing)
            if changed:
                updated += 1

    # 1. Editorial article publications (WordPress, WordPress.com, Blogger, Telegraph, etc.)
    art_stmt = (
        select(ArticlePublicationRecord, EditorialArticle, EditorialTopic, ArticlePublishingProfile)
        .join(EditorialArticle, EditorialArticle.id == ArticlePublicationRecord.article_id)
        .join(EditorialTopic, EditorialTopic.id == EditorialArticle.topic_id)
        .outerjoin(
            ArticlePublishingProfile,
            ArticlePublishingProfile.id == ArticlePublicationRecord.profile_id,
        )
        .where(
            ArticlePublicationRecord.status == "published",
            ArticlePublicationRecord.published_url.is_not(None),
        )
        .order_by(ArticlePublicationRecord.id.asc())
    )
    if website_id is not None:
        art_stmt = art_stmt.where(EditorialArticle.website_id == website_id)
    for pub, article, topic, profile in db.execute(art_stmt).all():
        links = list(
            db.scalars(
                select(EditorialArticleLink)
                .where(EditorialArticleLink.article_id == article.id)
                .order_by(EditorialArticleLink.id.asc())
            )
        )
        external_link = next(
            (lnk for lnk in links if lnk.target_url and lnk.target_url.startswith("http")),
            None,
        )
        dest_url = (
            (topic.target_url or "").strip()
            or (external_link.target_url if external_link else "")
        )
        is_backlink = topic.post_type == "backlink_post" or bool(dest_url)
        if not is_backlink or not pub.published_url:
            continue
        mid = pub.medium_id or (profile.medium_id if profile else None) or topic.medium_id
        med = mediums_by_id.get(mid) if mid else None
        plat_key = (
            (medium_plats[med.platform_id].key if med and med.platform_id in medium_plats else None)
            or pub.platform
            or "custom"
        )
        brief = topic.brief_json if isinstance(topic.brief_json, dict) else {}
        parent_id_raw = brief.get("parent_backlink_id")
        parent_id = int(parent_id_raw) if isinstance(parent_id_raw, int) else None
        if parent_id is not None and db.get(BacklinkRecord, parent_id) is None:
            parent_id = None
        upsert_record(
            root_website_id=article.website_id,
            referring_url=pub.published_url,
            destination_url=dest_url or None,
            target_content_id=(
                topic.target_content_id
                or (external_link.target_website_content_id if external_link else None)
            ),
            anchor_text=(
                (external_link.anchor_text if external_link else None)
                or topic.focus_keyphrase
                or article.focus_keyphrase
            ),
            link_rel=external_link.rel_attribute if external_link else None,
            platform_key=plat_key,
            medium_id=mid,
            medium_account_name=med.account_name if med else (profile.name if profile else None),
            backlink_tier=_normalize_tier(brief.get("backlink_tier")),
            parent_backlink_id=parent_id,
            source_kind="article_publication",
            published_at=pub.published_at or pub.created_at,
            history_entry={
                "source_kind": "article_publication",
                "record_id": pub.id,
                "url": pub.published_url,
                "platform": plat_key,
                "published_at": (pub.published_at or pub.created_at).isoformat(),
            },
            article_publication_record_id=pub.id,
        )

    # 2. Social posts + publication records (Facebook, X/Twitter, etc.)
    soc_stmt = (
        select(SocialPost, SocialProfile, Platform.platform_key, PublicationRecord)
        .join(SocialProfile, SocialProfile.id == SocialPost.social_profile_id)
        .join(Platform, Platform.id == SocialPost.platform_id)
        .outerjoin(PublicationRecord, PublicationRecord.social_post_id == SocialPost.id)
        .where(
            SocialPost.publishing_status.in_(("published", "manually_published")),
            SocialPost.published_url.is_not(None),
        )
        .order_by(SocialPost.id.asc())
    )
    if website_id is not None:
        soc_stmt = soc_stmt.where(SocialPost.website_id == website_id)
    for post, profile, platform_key, pub_rec in db.execute(soc_stmt).all():
        dest_url = (post.target_url_with_utm or post.source_url or "").strip()
        if not dest_url:
            continue
        raw_url = (
            pub_rec.published_url if pub_rec and pub_rec.published_url else post.published_url
        )
        permalink = publication_permalink(raw_url, profile, platform_key)
        if not permalink:
            continue
        # Match social medium account when named identically or sharing profile URL
        matched_med = next(
            (
                m
                for m in mediums_by_id.values()
                if m.platform_id in medium_plats
                and medium_plats[m.platform_id].key == platform_key
                and (
                    m.account_name.strip().lower() == profile.profile_name.strip().lower()
                    or (
                        m.profile_url
                        and profile.profile_url
                        and m.profile_url.strip().rstrip("/").lower()
                        == profile.profile_url.strip().rstrip("/").lower()
                    )
                )
            ),
            None,
        )
        pub_at = (
            (pub_rec.published_at if pub_rec else None)
            or post.published_at
            or post.updated_at
        )
        upsert_record(
            root_website_id=post.website_id,
            referring_url=permalink,
            destination_url=dest_url,
            target_content_id=post.website_content_id,
            anchor_text=(post.title or "")[:255] or None,
            link_rel=None,
            platform_key=platform_key,
            medium_id=matched_med.id if matched_med else None,
            medium_account_name=(
                matched_med.account_name if matched_med else profile.profile_name
            ),
            backlink_tier="tier_1",
            parent_backlink_id=None,
            source_kind="social_publication",
            published_at=pub_at,
            history_entry={
                "source_kind": "social_publication",
                "record_id": pub_rec.id if pub_rec else post.id,
                "url": permalink,
                "platform": platform_key,
                "published_at": pub_at.isoformat() if pub_at else None,
            },
            publication_record_id=pub_rec.id if pub_rec else None,
            social_post_id=post.id,
            existing_backlink_status=post.backlink_status,
            existing_backlink_checked_at=post.backlink_checked_at,
        )

    # 3. Medium manual backlink reservations
    man_stmt = (
        select(MediumReservation, MediumManualTask, Medium, MediumPlatform)
        .join(Medium, Medium.id == MediumReservation.medium_id)
        .join(MediumPlatform, MediumPlatform.id == Medium.platform_id)
        .outerjoin(MediumManualTask, MediumManualTask.reservation_id == MediumReservation.id)
        .where(
            MediumReservation.status == "published",
            MediumReservation.post_type == "backlink_post",
            MediumReservation.published_url.is_not(None),
        )
        .order_by(MediumReservation.id.asc())
    )
    if website_id is not None:
        man_stmt = man_stmt.where(MediumReservation.website_id == website_id)
    for res, task, medium, mplat in db.execute(man_stmt).all():
        if not res.published_url:
            continue
        pub_at = res.published_at or res.scheduled_at
        upsert_record(
            root_website_id=res.website_id,
            referring_url=res.published_url,
            destination_url=task.target_url if task else None,
            target_content_id=None,
            anchor_text=None,
            link_rel=None,
            platform_key=mplat.key,
            medium_id=medium.id,
            medium_account_name=medium.account_name,
            backlink_tier="tier_1",
            parent_backlink_id=None,
            source_kind="medium_manual",
            published_at=pub_at,
            history_entry={
                "source_kind": "medium_manual",
                "record_id": res.id,
                "url": res.published_url,
                "platform": mplat.key,
                "published_at": pub_at.isoformat() if pub_at else None,
            },
            manual_platform_id=mplat.id if mplat.category == "manual" else None,
            medium_reservation_id=res.id,
        )

    db.commit()
    return {"created": created, "updated": updated}


def create_or_update_manual_backlink(
    db: Session,
    *,
    website_id: int,
    referring_url: str,
    destination_url: str | None = None,
    target_content_id: int | None = None,
    anchor_text: str | None = None,
    backlink_tier: str | None = None,
    medium_id: int | None = None,
    parent_backlink_id: int | None = None,
    platform_key: str | None = None,
    published_at: Any = None,
    require_manual_medium: bool = False,
) -> BacklinkRecord:
    site = db.get(Website, website_id)
    if site is None:
        raise NotFoundError(f"Website #{website_id} not found.")
    norm_ref, ref_host = validate_manual_backlink_url(referring_url)
    tier = _normalize_tier(backlink_tier, default="unclassified")

    med = db.get(Medium, medium_id) if medium_id else None
    if medium_id is not None and med is None:
        raise NotFoundError(f"Medium #{medium_id} not found.")
    mplat = db.get(MediumPlatform, med.platform_id) if med else None
    if require_manual_medium:
        if med is None or mplat is None:
            raise NotFoundError(f"Medium #{medium_id} not found.")
        if med.is_archived:
            raise ConflictError("Archived mediums cannot register new backlinks.")
        if mplat.category != "manual":
            raise ValidationAppError(
                "Only Manual mediums support direct manual backlink registration."
            )

    parent = db.get(BacklinkRecord, parent_backlink_id) if parent_backlink_id else None
    if parent_backlink_id is not None and parent is None:
        raise NotFoundError(f"Parent backlink #{parent_backlink_id} not found.")
    if parent is not None and parent.root_website_id != website_id:
        raise ValidationAppError("Parent backlink must belong to the same root target website.")

    resolved_manual_platform: MediumPlatform | None = None
    if mplat is not None and mplat.category == "manual":
        resolved_manual_platform = mplat
    elif med is None:
        resolved_manual_platform = resolve_manual_platform_for_url(db, ref_host)

    # Enforce one backlink per (website, Manual platform) across all Manual accounts/URLs.
    if resolved_manual_platform is not None:
        existing_for_platform = db.scalar(
            select(BacklinkRecord).where(
                BacklinkRecord.root_website_id == website_id,
                BacklinkRecord.manual_platform_id == resolved_manual_platform.id,
            )
        )
        if existing_for_platform is not None:
            raise ConflictError(DUPLICATE_MANUAL_PLATFORM_MESSAGE)

    norm_dest = normalize_public_url(destination_url) if destination_url else None
    ref_hash = url_sha256(norm_ref)
    existing = db.scalar(
        select(BacklinkRecord).where(
            BacklinkRecord.root_website_id == website_id,
            BacklinkRecord.referring_url_hash == ref_hash,
        )
    )
    if existing is not None:
        raise ConflictError("This backlink URL is already registered for the selected website.")

    resolved_platform = (
        (platform_key or "").strip().lower()
        or (mplat.key if mplat else "")
        or (resolved_manual_platform.key if resolved_manual_platform else "")
        or infer_platform_key_from_host(ref_host)
    )
    now = utc_now_naive()
    entry = {
        "source_kind": "manual",
        "record_id": ref_hash[:12],
        "url": norm_ref,
        "platform": resolved_platform,
        "registered_at": now.isoformat(),
        "published_at": published_at.isoformat() if published_at else None,
    }

    manual_platform_id = resolved_manual_platform.id if resolved_manual_platform else None
    record = BacklinkRecord(
        root_website_id=website_id,
        backlink_tier=tier,
        medium_id=med.id if med else None,
        manual_platform_id=manual_platform_id,
        manual_platform_slot=manual_platform_id,
        duplicate_review_required=False,
        parent_backlink_id=parent_backlink_id,
        referring_url=norm_ref,
        referring_url_hash=ref_hash,
        referring_host=ref_host,
        destination_url=norm_dest,
        target_content_id=target_content_id,
        anchor_text=anchor_text.strip()[:255] if anchor_text else None,
        platform_key=resolved_platform[:64],
        medium_account_name=med.account_name if med else None,
        source_kind="manual",
        published_at=published_at,
        publication_history_json=[entry],
        backlink_verification_status="not_checked",
        google_index_status="not_checked",
        google_request_status="not_requested",
        indexnow_status="not_configured",
        last_checked_at=None,
        next_scheduled_check_at=None,
    )
    try:
        db.add(record)
        db.flush()
        ensure_result_row(db, record)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        orig_text = str(getattr(exc, "orig", exc))
        if manual_platform_id is not None and (
            "uq_backlink_record_site_manual_slot" in orig_text
            or db.scalar(
                select(BacklinkRecord.id).where(
                    BacklinkRecord.root_website_id == website_id,
                    BacklinkRecord.manual_platform_id == manual_platform_id,
                )
            )
            is not None
        ):
            raise ConflictError(DUPLICATE_MANUAL_PLATFORM_MESSAGE) from exc
        raise ConflictError(
            "This backlink URL is already registered for the selected website."
        ) from exc
    db.refresh(record)
    return record


def _reset_result_for_url_change(
    result: BacklinkIndexingResult, *, referring_url: str, referring_url_hash: str
) -> None:
    result.referring_url = referring_url
    result.referring_url_hash = referring_url_hash
    result.google_index_status = "not_checked"
    result.google_request_status = "not_requested"
    result.indexnow_status = "not_configured"
    result.backlink_verification_status = "not_checked"
    result.http_status = None
    result.final_url = None
    result.redirect_chain_json = []
    result.http_accessible = None
    result.login_required = False
    result.robots_txt_allowed = None
    result.meta_robots = None
    result.x_robots_tag = None
    result.html_canonical_url = None
    result.is_indexable = None
    result.non_indexable_reason = None
    result.backlink_found = None
    result.found_destination_url = None
    result.found_anchor_text = None
    result.found_link_rel = None
    result.fetch_method = None
    result.content_fingerprint = None
    result.google_property_config_id = None
    result.google_property_url = None
    result.gsc_verdict = None
    result.gsc_coverage_state = None
    result.gsc_indexing_state = None
    result.gsc_robots_txt_state = None
    result.gsc_page_fetch_state = None
    result.gsc_google_canonical = None
    result.gsc_user_canonical = None
    result.gsc_last_crawl_time = None
    result.gsc_inspection_result_url = None
    result.gsc_inspected_at = None
    result.gsc_raw_json = None
    result.google_requested_at = None
    result.google_request_note = None
    result.gsc_search_console_url = None
    result.indexnow_config_id = None
    result.indexnow_last_submitted_hash = None
    result.indexnow_last_http_status = None
    result.indexnow_last_response = None
    result.indexnow_retry_after_at = None
    result.twoindex_status = None
    result.twoindex_project_id = None
    result.twoindex_provider_status = None
    result.twoindex_last_http_status = None
    result.twoindex_last_response = None
    result.twoindex_retry_after_at = None
    result.twoindex_submitted_at = None
    result.last_checked_at = None
    result.last_submitted_at = None
    result.next_scheduled_check_at = None
    result.monitoring_started_at = None
    result.monitoring_expires_at = None
    result.check_count = 0
    result.consecutive_failures = 0
    result.last_error = None


def update_manual_backlink_url(
    db: Session,
    *,
    backlink_id: int,
    referring_url: str,
) -> BacklinkRecord:
    """Replace the URL on an existing Manual backlink in place, resetting check statuses."""
    record = db.get(BacklinkRecord, backlink_id)
    if record is None:
        raise NotFoundError(f"Backlink #{backlink_id} not found.")
    if record.manual_platform_id is None and record.source_kind not in {"manual", "medium_manual"}:
        raise ValidationAppError("Only manual backlinks can have their URL updated here.")

    norm_ref, ref_host = validate_manual_backlink_url(referring_url)
    ref_hash = url_sha256(norm_ref)
    if ref_hash == record.referring_url_hash and norm_ref == record.referring_url:
        return record

    detected_manual_platform = resolve_manual_platform_for_url(db, ref_host)
    target_manual_platform_id = record.manual_platform_id
    if target_manual_platform_id is None and detected_manual_platform is not None:
        target_manual_platform_id = detected_manual_platform.id
    elif (
        target_manual_platform_id is not None
        and detected_manual_platform is not None
        and detected_manual_platform.id != target_manual_platform_id
    ):
        other_for_detected = db.scalar(
            select(BacklinkRecord.id).where(
                BacklinkRecord.root_website_id == record.root_website_id,
                BacklinkRecord.manual_platform_id == detected_manual_platform.id,
                BacklinkRecord.id != record.id,
            )
        )
        if other_for_detected is not None:
            raise ConflictError(DUPLICATE_MANUAL_PLATFORM_MESSAGE)

    if target_manual_platform_id is not None and record.manual_platform_id is None:
        other_for_platform = db.scalar(
            select(BacklinkRecord.id).where(
                BacklinkRecord.root_website_id == record.root_website_id,
                BacklinkRecord.manual_platform_id == target_manual_platform_id,
                BacklinkRecord.id != record.id,
            )
        )
        if other_for_platform is not None:
            raise ConflictError(DUPLICATE_MANUAL_PLATFORM_MESSAGE)

    other_same_url = db.scalar(
        select(BacklinkRecord.id).where(
            BacklinkRecord.root_website_id == record.root_website_id,
            BacklinkRecord.referring_url_hash == ref_hash,
            BacklinkRecord.id != record.id,
        )
    )
    if other_same_url is not None:
        raise ConflictError("This backlink URL is already registered for the selected website.")

    previous_url = record.referring_url
    now = utc_now_naive()
    record.referring_url = norm_ref
    record.referring_url_hash = ref_hash
    record.referring_host = ref_host
    if record.manual_platform_id is None and detected_manual_platform is not None:
        record.manual_platform_id = detected_manual_platform.id
        record.manual_platform_slot = detected_manual_platform.id
        record.platform_key = detected_manual_platform.key[:64]
    elif record.manual_platform_id is None and record.medium_id is None:
        record.platform_key = infer_platform_key_from_host(ref_host)[:64]

    # Reset verification & indexing statuses while preserving existing history
    record.backlink_verification_status = "not_checked"
    record.http_status = None
    record.http_accessible = None
    record.google_index_status = "not_checked"
    record.google_request_status = "not_requested"
    record.indexnow_status = "not_configured"
    record.last_checked_at = None
    record.last_submitted_at = None
    record.next_scheduled_check_at = None
    record.destination_url = None
    record.anchor_text = None
    record.link_rel = None

    update_entry = {
        "source_kind": "manual_url_update",
        "record_id": f"{record.id}:{ref_hash[:8]}:{int(now.timestamp())}",
        "previous_url": previous_url,
        "url": norm_ref,
        "platform": record.platform_key,
        "updated_at": now.isoformat(),
    }
    record.publication_history_json = _append_history(record.publication_history_json, update_entry)

    result = ensure_result_row(db, record)
    _reset_result_for_url_change(result, referring_url=norm_ref, referring_url_hash=ref_hash)
    db.add(
        IndexingSubmissionHistory(
            job_id=None,
            backlink_record_id=record.id,
            provider="manual",
            action="url_updated",
            url=norm_ref,
            host=ref_host,
            outcome="status_reset",
            request_payload_json={"previous_url": previous_url, "new_url": norm_ref},
            response_payload_json={"statuses_reset": True},
        )
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        orig_text = str(getattr(exc, "orig", exc))
        if "uq_backlink_record_site_manual_slot" in orig_text:
            raise ConflictError(DUPLICATE_MANUAL_PLATFORM_MESSAGE) from exc
        raise ConflictError(
            "This backlink URL is already registered for the selected website."
        ) from exc
    db.refresh(record)
    return record
