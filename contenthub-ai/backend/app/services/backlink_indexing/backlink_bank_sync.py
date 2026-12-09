from __future__ import annotations

import hashlib
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError, ValidationAppError
from app.models.backlink_indexing import BacklinkIndexingResult, BacklinkRecord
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

VALID_TIERS = {"tier_1", "tier_2", "tier_3"}


def url_sha256(normalized_url: str) -> str:
    return hashlib.sha256(normalized_url.encode("utf-8")).hexdigest()


def _normalize_tier(raw: Any) -> str:
    val = str(raw or "tier_1").strip().lower().replace("-", "_").replace(" ", "_")
    return val if val in VALID_TIERS else "tier_1"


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

            row = BacklinkRecord(
                root_website_id=root_website_id,
                backlink_tier=_normalize_tier(backlink_tier),
                medium_id=medium_id,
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
    backlink_tier: str = "tier_1",
    medium_id: int | None = None,
    parent_backlink_id: int | None = None,
    platform_key: str | None = None,
    published_at: Any = None,
) -> BacklinkRecord:
    site = db.get(Website, website_id)
    if site is None:
        raise NotFoundError(f"Website #{website_id} not found.")
    norm_ref = normalize_public_url(referring_url)
    if not norm_ref:
        raise ValidationAppError("Referring URL must be a valid http/https URL.")
    ref_host = (urlparse(norm_ref).hostname or "").strip().lower().rstrip(".")
    if not ref_host:
        raise ValidationAppError("Referring URL hostname is invalid.")
    tier = _normalize_tier(backlink_tier)

    med = db.get(Medium, medium_id) if medium_id else None
    if medium_id is not None and med is None:
        raise NotFoundError(f"Medium #{medium_id} not found.")
    mplat = db.get(MediumPlatform, med.platform_id) if med else None

    parent = db.get(BacklinkRecord, parent_backlink_id) if parent_backlink_id else None
    if parent_backlink_id is not None and parent is None:
        raise NotFoundError(f"Parent backlink #{parent_backlink_id} not found.")
    if parent is not None and parent.root_website_id != website_id:
        raise ValidationAppError("Parent backlink must belong to the same root target website.")

    norm_dest = normalize_public_url(destination_url) if destination_url else None
    ref_hash = url_sha256(norm_ref)
    existing = db.scalar(
        select(BacklinkRecord).where(
            BacklinkRecord.root_website_id == website_id,
            BacklinkRecord.referring_url_hash == ref_hash,
        )
    )
    resolved_platform = (
        (platform_key or "").strip().lower()
        or (mplat.key if mplat else "")
        or "custom"
    )
    now = utc_now_naive()
    entry = {
        "source_kind": "manual",
        "record_id": ref_hash[:12],
        "url": norm_ref,
        "platform": resolved_platform,
        "published_at": (published_at or now).isoformat(),
    }
    if existing is not None:
        if parent is not None and parent.id == existing.id:
            raise ValidationAppError("A backlink cannot reference itself as its parent.")
        existing.backlink_tier = tier
        if norm_dest is not None:
            existing.destination_url = norm_dest
        if target_content_id is not None:
            existing.target_content_id = target_content_id
        if anchor_text is not None:
            existing.anchor_text = anchor_text.strip()[:255] or None
        if med is not None:
            existing.medium_id = med.id
            existing.medium_account_name = med.account_name
        if parent_backlink_id is not None:
            existing.parent_backlink_id = parent_backlink_id
        existing.platform_key = resolved_platform[:64]
        existing.publication_history_json = _append_history(
            existing.publication_history_json, entry
        )
        db.commit()
        ensure_result_row(db, existing)
        db.commit()
        return existing

    record = BacklinkRecord(
        root_website_id=website_id,
        backlink_tier=tier,
        medium_id=med.id if med else None,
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
        published_at=published_at or now,
        publication_history_json=[entry],
    )
    db.add(record)
    db.flush()
    ensure_result_row(db, record)
    db.commit()
    db.refresh(record)
    return record
