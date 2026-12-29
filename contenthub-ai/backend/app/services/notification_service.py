from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.core.exceptions import NotFoundError, ValidationAppError
from app.models.backlink_indexing import BacklinkIndexingResult, BacklinkRecord
from app.models.base import ensure_utc, utc_now, utc_now_naive
from app.models.notification import AdminNotification
from app.models.website import Website
from app.schemas.notification import (
    AdminNotificationListResponse,
    AdminNotificationResponse,
    BacklinkLiveCheckWebsiteSummary,
    NotificationRecheckResponse,
    NotificationSeverity,
    NotificationStatsResponse,
    NotificationStatus,
    NotificationStatusFilter,
    RunBacklinkLiveCheckResponse,
)
from app.services.backlink_indexing.backlink_bank_sync import (
    sync_backlink_bank_from_publications,
)
from app.services.backlink_indexing.technical_inspector import (
    TechnicalInspectionResult,
    _comparable_destination,
    inspect_backlink_url,
)
from app.services.scanner.security import SafeHttpFetcher

MISSING_BACKLINK_STATUSES = frozenset(
    {"removed", "not_found", "inaccessible", "verification_failed"}
)


def _dedupe_key_for_backlink(backlink_record_id: int) -> str:
    return f"backlink_missing:{backlink_record_id}"


def _classify_missing_backlink(
    record: BacklinkRecord,
    result: TechnicalInspectionResult,
) -> tuple[str, NotificationSeverity, str, str]:
    """Return (notification_type, severity, title, message) for a missing/broken backlink."""
    status = result.backlink_verification_status
    host = record.referring_host or "referring page"
    http_label = f"HTTP {result.http_status}" if result.http_status else "no HTTP response"
    target = record.destination_url or "(target website)"

    if status == "removed":
        title = f"Backlink page removed ({http_label}) — {host}"
        reason = result.non_indexable_reason or f"Referring page returned {http_label}."
        message = (
            f"The backlink page {record.referring_url} no longer exists ({reason}). "
            f"Expected link target: {target}."
        )
        return "backlink_removed", "error", title[:255], message

    if status == "not_found":
        title = f"Backlink link not found on page — {host}"
        message = (
            f"The referring page {record.referring_url} loaded ({http_label}), "
            f"but the link to {target} is no longer present on the page."
        )
        return "backlink_link_missing", "error", title[:255], message

    if status == "inaccessible":
        reason = (
            result.non_indexable_reason
            or result.error_message
            or f"Page could not be accessed ({http_label})."
        )
        title = f"Backlink page inaccessible ({http_label}) — {host}"
        message = (
            f"Could not access {record.referring_url}: {reason} "
            f"Expected link target: {target}."
        )
        return "backlink_inaccessible", "warning", title[:255], message

    reason = (
        result.error_message
        or result.non_indexable_reason
        or "Verification failed for this backlink URL."
    )
    title = f"Backlink check failed — {host}"
    message = f"Could not verify {record.referring_url}: {reason}"
    return "backlink_check_failed", "warning", title[:255], message


class NotificationService:
    def __init__(
        self,
        *,
        db: Session,
        settings: Settings,
        fetcher: SafeHttpFetcher | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self._injected_fetcher = fetcher

    def _website_names(self) -> dict[int, str]:
        rows = self.db.execute(select(Website.id, Website.name)).all()
        return {int(site_id): str(name) for site_id, name in rows}

    def _serialize(
        self, row: AdminNotification, website_names: dict[int, str]
    ) -> AdminNotificationResponse:
        now = utc_now()
        return AdminNotificationResponse(
            id=row.id,
            category=row.category,
            notification_type=row.notification_type,
            severity=row.severity,  # type: ignore[arg-type]
            status=row.status,  # type: ignore[arg-type]
            dedupe_key=row.dedupe_key,
            website_id=row.website_id,
            website_name=website_names.get(row.website_id) if row.website_id else None,
            backlink_record_id=row.backlink_record_id,
            title=row.title,
            message=row.message,
            referring_url=row.referring_url,
            destination_url=row.destination_url,
            http_status=row.http_status,
            verification_status=row.verification_status,
            action_url=row.action_url,
            metadata_json=dict(row.metadata_json or {}),
            occurrences=int(row.occurrences or 1),
            first_detected_at=ensure_utc(row.first_detected_at) or now,
            last_detected_at=ensure_utc(row.last_detected_at) or now,
            read_at=ensure_utc(row.read_at),
            resolved_at=ensure_utc(row.resolved_at),
            created_at=ensure_utc(row.created_at) or now,
            updated_at=ensure_utc(row.updated_at) or now,
        )

    def stats(
        self,
        *,
        website_id: int | None = None,
        category: str | None = None,
    ) -> NotificationStatsResponse:
        stmt = select(
            AdminNotification.status,
            AdminNotification.severity,
            AdminNotification.verification_status,
        )
        if website_id is not None:
            stmt = stmt.where(AdminNotification.website_id == website_id)
        if category:
            stmt = stmt.where(AdminNotification.category == category)
        rows = self.db.execute(stmt).all()
        unread = 0
        open_count = 0
        error_count = 0
        warning_count = 0
        removed_count = 0
        not_found_count = 0
        inaccessible_count = 0
        resolved_count = 0
        for status_val, severity_val, verif_val in rows:
            if status_val == "resolved":
                resolved_count += 1
                continue
            open_count += 1
            if status_val == "unread":
                unread += 1
            if severity_val == "error":
                error_count += 1
            elif severity_val == "warning":
                warning_count += 1
            if verif_val == "removed":
                removed_count += 1
            elif verif_val == "not_found":
                not_found_count += 1
            elif verif_val in {"inaccessible", "verification_failed"}:
                inaccessible_count += 1
        return NotificationStatsResponse(
            unread_count=unread,
            open_count=open_count,
            error_count=error_count,
            warning_count=warning_count,
            removed_count=removed_count,
            not_found_count=not_found_count,
            inaccessible_count=inaccessible_count,
            resolved_count=resolved_count,
        )

    def list_notifications(
        self,
        *,
        status: NotificationStatusFilter = "open",
        severity: NotificationSeverity | None = None,
        category: str | None = None,
        website_id: int | None = None,
        search: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> AdminNotificationListResponse:
        stmt = select(AdminNotification)
        if status == "open":
            stmt = stmt.where(AdminNotification.status.in_(("unread", "read")))
        elif status != "all":
            stmt = stmt.where(AdminNotification.status == status)
        if severity is not None:
            stmt = stmt.where(AdminNotification.severity == severity)
        if category:
            stmt = stmt.where(AdminNotification.category == category)
        if website_id is not None:
            stmt = stmt.where(AdminNotification.website_id == website_id)
        if search and search.strip():
            like = f"%{search.strip().lower()}%"
            stmt = stmt.where(
                or_(
                    func.lower(AdminNotification.title).like(like),
                    func.lower(AdminNotification.message).like(like),
                    func.lower(func.coalesce(AdminNotification.referring_url, "")).like(like),
                    func.lower(func.coalesce(AdminNotification.destination_url, "")).like(like),
                )
            )
        total = int(
            self.db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        )
        rows = list(
            self.db.scalars(
                stmt.order_by(
                    AdminNotification.last_detected_at.desc(),
                    AdminNotification.id.desc(),
                )
                .offset(offset)
                .limit(limit)
            ).all()
        )
        website_names = self._website_names()
        return AdminNotificationListResponse(
            items=[self._serialize(row, website_names) for row in rows],
            total=total,
            stats=self.stats(website_id=website_id, category=category),
        )

    def update_status(
        self, notification_id: int, new_status: NotificationStatus
    ) -> AdminNotificationResponse:
        row = self.db.get(AdminNotification, notification_id)
        if row is None:
            raise NotFoundError(f"Notification #{notification_id} not found.")
        now = utc_now_naive()
        row.status = new_status
        if new_status == "read":
            row.read_at = row.read_at or now
            row.resolved_at = None
        elif new_status == "unread":
            row.read_at = None
            row.resolved_at = None
        elif new_status == "resolved":
            row.read_at = row.read_at or now
            row.resolved_at = now
        self.db.commit()
        self.db.refresh(row)
        return self._serialize(row, self._website_names())

    def mark_all_read(
        self, *, website_id: int | None = None, category: str | None = None
    ) -> int:
        stmt = select(AdminNotification).where(AdminNotification.status == "unread")
        if website_id is not None:
            stmt = stmt.where(AdminNotification.website_id == website_id)
        if category:
            stmt = stmt.where(AdminNotification.category == category)
        rows = list(self.db.scalars(stmt).all())
        now = utc_now_naive()
        for row in rows:
            row.status = "read"
            row.read_at = now
        self.db.commit()
        return len(rows)

    def delete_notification(self, notification_id: int) -> None:
        row = self.db.get(AdminNotification, notification_id)
        if row is None:
            raise NotFoundError(f"Notification #{notification_id} not found.")
        self.db.delete(row)
        self.db.commit()

    def upsert_missing_backlink_notification(
        self,
        record: BacklinkRecord,
        result: TechnicalInspectionResult,
        *,
        checked_at: datetime | None = None,
    ) -> tuple[AdminNotification, bool]:
        """Create or update an open notification for a missing/broken backlink.

        Returns (notification_row, created_new_or_reopened).
        """
        now = checked_at or utc_now_naive()
        dedupe_key = _dedupe_key_for_backlink(record.id)
        notif_type, severity, title, message = _classify_missing_backlink(record, result)
        metadata: dict[str, Any] = {
            "platform_key": record.platform_key,
            "medium_account_name": record.medium_account_name,
            "backlink_tier": record.backlink_tier,
            "anchor_text": record.anchor_text,
            "final_url": result.final_url,
            "fetch_method": result.fetch_method,
            "login_required": bool(result.login_required),
            "non_indexable_reason": result.non_indexable_reason,
            "error_message": result.error_message,
        }
        action_url = f"/backlink-indexing?website_id={record.root_website_id}"

        existing = self.db.scalar(
            select(AdminNotification)
            .where(
                AdminNotification.dedupe_key == dedupe_key,
                AdminNotification.status.in_(("unread", "read")),
            )
            .order_by(AdminNotification.id.desc())
            .limit(1)
        )
        if existing is not None:
            existing.notification_type = notif_type
            existing.severity = severity
            existing.title = title
            existing.message = message
            existing.referring_url = (record.referring_url or "")[:2048] or None
            existing.destination_url = (record.destination_url or "")[:2048] or None
            existing.http_status = result.http_status
            existing.verification_status = result.backlink_verification_status
            existing.action_url = action_url
            existing.metadata_json = {**(existing.metadata_json or {}), **metadata}
            existing.occurrences = int(existing.occurrences or 1) + 1
            existing.last_detected_at = now
            self.db.flush()
            return existing, False

        row = AdminNotification(
            category="backlink_monitor",
            notification_type=notif_type,
            severity=severity,
            status="unread",
            dedupe_key=dedupe_key,
            website_id=record.root_website_id,
            backlink_record_id=record.id,
            title=title,
            message=message,
            referring_url=(record.referring_url or "")[:2048] or None,
            destination_url=(record.destination_url or "")[:2048] or None,
            http_status=result.http_status,
            verification_status=result.backlink_verification_status,
            action_url=action_url,
            metadata_json=metadata,
            occurrences=1,
            first_detected_at=now,
            last_detected_at=now,
        )
        self.db.add(row)
        self.db.flush()
        return row, True

    def resolve_backlink_notification(
        self,
        backlink_record_id: int,
        *,
        checked_at: datetime | None = None,
        note: str = "Backlink verified live on latest check.",
    ) -> int:
        now = checked_at or utc_now_naive()
        dedupe_key = _dedupe_key_for_backlink(backlink_record_id)
        rows = list(
            self.db.scalars(
                select(AdminNotification).where(
                    AdminNotification.dedupe_key == dedupe_key,
                    AdminNotification.status.in_(("unread", "read")),
                )
            ).all()
        )
        for row in rows:
            row.status = "resolved"
            row.read_at = row.read_at or now
            row.resolved_at = now
            row.metadata_json = {**(row.metadata_json or {}), "resolution_note": note}
        if rows:
            self.db.flush()
        return len(rows)

    def _apply_inspection_result(
        self,
        record: BacklinkRecord,
        result: TechnicalInspectionResult,
        *,
        checked_at: datetime,
    ) -> tuple[bool, int]:
        """Update BacklinkRecord + BacklinkIndexingResult + notifications.

        Returns (opened_new_notification, resolved_notification_count).
        """
        record.http_status = result.http_status
        record.http_accessible = result.http_accessible
        record.backlink_verification_status = result.backlink_verification_status
        record.last_checked_at = checked_at
        if result.found_anchor_text and not record.anchor_text:
            record.anchor_text = result.found_anchor_text[:255]
        if result.found_link_rel:
            record.link_rel = result.found_link_rel[:100]
        if result.found_destination_url and not record.destination_url:
            record.destination_url = result.found_destination_url

        idx_res = self.db.scalar(
            select(BacklinkIndexingResult).where(
                BacklinkIndexingResult.backlink_record_id == record.id
            )
        )
        if idx_res is None:
            idx_res = BacklinkIndexingResult(
                backlink_record_id=record.id,
                referring_url=record.referring_url,
                referring_url_hash=record.referring_url_hash,
                google_index_status=record.google_index_status,
                google_request_status=record.google_request_status,
                indexnow_status=record.indexnow_status,
            )
            self.db.add(idx_res)
        idx_res.backlink_verification_status = result.backlink_verification_status
        idx_res.http_status = result.http_status
        idx_res.final_url = result.final_url
        idx_res.redirect_chain_json = list(result.redirect_chain or [])
        idx_res.http_accessible = result.http_accessible
        idx_res.login_required = bool(result.login_required)
        idx_res.robots_txt_allowed = result.robots_txt_allowed
        idx_res.meta_robots = result.meta_robots
        idx_res.x_robots_tag = result.x_robots_tag
        idx_res.html_canonical_url = result.html_canonical_url
        idx_res.is_indexable = result.is_indexable
        idx_res.non_indexable_reason = (result.non_indexable_reason or "")[:255] or None
        idx_res.backlink_found = result.backlink_found
        idx_res.found_destination_url = result.found_destination_url
        idx_res.found_anchor_text = result.found_anchor_text
        idx_res.found_link_rel = result.found_link_rel
        idx_res.fetch_method = result.fetch_method
        idx_res.content_fingerprint = result.content_fingerprint
        idx_res.last_checked_at = checked_at
        idx_res.check_count = int(idx_res.check_count or 0) + 1

        if result.backlink_verification_status == "verified":
            idx_res.consecutive_failures = 0
            idx_res.last_error = None
            resolved = self.resolve_backlink_notification(record.id, checked_at=checked_at)
            return False, resolved

        idx_res.consecutive_failures = int(idx_res.consecutive_failures or 0) + 1
        idx_res.last_error = result.error_message or result.non_indexable_reason
        if result.backlink_verification_status in MISSING_BACKLINK_STATUSES:
            _, created = self.upsert_missing_backlink_notification(
                record, result, checked_at=checked_at
            )
            return created, 0
        return False, 0

    def _known_targets_by_site(
        self, website_id: int
    ) -> list[tuple[int, str, str]]:
        return [
            (int(row[0]), str(row[1]), str(row[2]))
            for row in self.db.execute(
                select(
                    BacklinkRecord.id,
                    BacklinkRecord.referring_url,
                    BacklinkRecord.backlink_tier,
                ).where(BacklinkRecord.root_website_id == website_id)
            ).all()
        ]

    @staticmethod
    def _build_known_targets(
        record_id: int, all_site_rows: list[tuple[int, str, str]]
    ) -> dict[str, tuple[int, str]]:
        targets: dict[str, tuple[int, str]] = {}
        for other_id, other_url, other_tier in all_site_rows:
            if other_id == record_id:
                continue
            exact_u, base_u = _comparable_destination(other_url)
            if exact_u and exact_u not in targets:
                targets[exact_u] = (other_id, other_tier)
            if base_u and base_u not in targets:
                targets[base_u] = (other_id, other_tier)
        return targets

    def check_backlinks_for_website(
        self,
        website_id: int,
        *,
        sync_first: bool = True,
        max_records: int = 200,
    ) -> BacklinkLiveCheckWebsiteSummary:
        site = self.db.get(Website, website_id)
        if site is None:
            raise NotFoundError(f"Website #{website_id} not found.")

        if sync_first:
            sync_backlink_bank_from_publications(self.db, website_id=website_id)

        records = list(
            self.db.scalars(
                select(BacklinkRecord)
                .where(BacklinkRecord.root_website_id == website_id)
                .order_by(
                    BacklinkRecord.last_checked_at.is_not(None),
                    BacklinkRecord.last_checked_at.asc(),
                    BacklinkRecord.id.asc(),
                )
                .limit(max(1, min(500, max_records)))
            ).all()
        )
        if not records:
            return BacklinkLiveCheckWebsiteSummary(
                website_id=site.id,
                website_name=site.name,
            )

        all_site_rows = self._known_targets_by_site(website_id)
        site_domain = (site.domain or "").strip().lower()
        specs = [
            (
                rec.id,
                rec.referring_url,
                rec.destination_url,
                rec.platform_key,
                self._build_known_targets(rec.id, all_site_rows),
            )
            for rec in records
        ]

        # Release open DB transaction during external HTTP checks to avoid MySQL idle timeouts.
        self.db.rollback()

        results_by_id: dict[int, TechnicalInspectionResult] = {}
        if self._injected_fetcher is not None:
            for rec_id, ref_url, dest_url, plat_key, known in specs:
                results_by_id[rec_id] = inspect_backlink_url(
                    url=ref_url,
                    destination_url=dest_url,
                    settings=self.settings,
                    fetcher=self._injected_fetcher,
                    platform_key=plat_key,
                    root_website_domain=site_domain,
                    known_backlink_targets=known,
                )
        else:
            def _inspect_one(
                item: tuple[int, str, str | None, str, dict[str, tuple[int, str]]],
            ) -> tuple[int, TechnicalInspectionResult]:
                rec_id, ref_url, dest_url, plat_key, known = item
                local_fetcher = SafeHttpFetcher(settings=self.settings)
                try:
                    return (
                        rec_id,
                        inspect_backlink_url(
                            url=ref_url,
                            destination_url=dest_url,
                            settings=self.settings,
                            fetcher=local_fetcher,
                            platform_key=plat_key,
                            root_website_domain=site_domain,
                            known_backlink_targets=known,
                        ),
                    )
                finally:
                    local_fetcher.close()

            workers = min(3, len(specs))
            if workers > 1:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    for rec_id, res in pool.map(_inspect_one, specs):
                        results_by_id[rec_id] = res
            else:
                rec_id, res = _inspect_one(specs[0])
                results_by_id[rec_id] = res

        checked_at = utc_now_naive()
        summary = BacklinkLiveCheckWebsiteSummary(
            website_id=site.id,
            website_name=site.name,
        )
        for rec_id, _, _, _, _ in specs:
            rec = self.db.get(BacklinkRecord, rec_id)
            res = results_by_id.get(rec_id)
            if rec is None or res is None:
                continue
            opened, resolved = self._apply_inspection_result(
                rec, res, checked_at=checked_at
            )
            summary.checked += 1
            status = res.backlink_verification_status
            if status == "verified":
                summary.verified += 1
            elif status in MISSING_BACKLINK_STATUSES:
                summary.missing += 1
                if status == "removed":
                    summary.removed += 1
                elif status == "not_found":
                    summary.not_found += 1
                else:
                    summary.inaccessible += 1
            if opened:
                summary.notifications_opened += 1
            summary.notifications_resolved += resolved

        self.db.commit()
        return summary

    def run_backlink_check(
        self,
        *,
        website_id: int | None = None,
        sync_first: bool = True,
        max_records_per_site: int = 100,
    ) -> RunBacklinkLiveCheckResponse:
        if website_id is not None:
            site = self.db.get(Website, website_id)
            if site is None:
                raise NotFoundError(f"Website #{website_id} not found.")
            site_ids = [site.id]
        else:
            site_ids = list(
                self.db.scalars(
                    select(Website.id)
                    .where(Website.status == "active")
                    .order_by(Website.id.asc())
                ).all()
            )

        site_summaries: list[BacklinkLiveCheckWebsiteSummary] = []
        for sid in site_ids:
            site_summaries.append(
                self.check_backlinks_for_website(
                    sid,
                    sync_first=sync_first,
                    max_records=max_records_per_site,
                )
            )

        total_checked = sum(s.checked for s in site_summaries)
        total_verified = sum(s.verified for s in site_summaries)
        total_missing = sum(s.missing for s in site_summaries)
        opened = sum(s.notifications_opened for s in site_summaries)
        resolved = sum(s.notifications_resolved for s in site_summaries)
        suffix = (
            f" ({opened} new alert(s), {resolved} auto-resolved)."
            if (opened or resolved)
            else "."
        )
        summary_text = (
            f"Checked {total_checked} backlink(s) across {len(site_summaries)} website(s): "
            f"{total_verified} live, {total_missing} missing/broken{suffix}"
        )
        return RunBacklinkLiveCheckResponse(
            websites_checked=len(site_summaries),
            total_checked=total_checked,
            total_verified=total_verified,
            total_missing=total_missing,
            notifications_opened=opened,
            notifications_resolved=resolved,
            websites=site_summaries,
            summary=summary_text,
        )

    def recheck_notification(self, notification_id: int) -> NotificationRecheckResponse:
        row = self.db.get(AdminNotification, notification_id)
        if row is None:
            raise NotFoundError(f"Notification #{notification_id} not found.")
        if row.backlink_record_id is None:
            raise ValidationAppError("This notification is not linked to a backlink record.")
        record = self.db.get(BacklinkRecord, row.backlink_record_id)
        if record is None:
            raise NotFoundError("The linked backlink record no longer exists.")

        site = self.db.get(Website, record.root_website_id)
        site_domain = (site.domain or "").strip().lower() if site else None
        known = self._build_known_targets(
            record.id, self._known_targets_by_site(record.root_website_id)
        )
        ref_url = record.referring_url
        dest_url = record.destination_url
        plat_key = record.platform_key
        rec_id = record.id

        self.db.rollback()
        if self._injected_fetcher is not None:
            res = inspect_backlink_url(
                url=ref_url,
                destination_url=dest_url,
                settings=self.settings,
                fetcher=self._injected_fetcher,
                platform_key=plat_key,
                root_website_domain=site_domain,
                known_backlink_targets=known,
            )
        else:
            local_fetcher = SafeHttpFetcher(settings=self.settings)
            try:
                res = inspect_backlink_url(
                    url=ref_url,
                    destination_url=dest_url,
                    settings=self.settings,
                    fetcher=local_fetcher,
                    platform_key=plat_key,
                    root_website_domain=site_domain,
                    known_backlink_targets=known,
                )
            finally:
                local_fetcher.close()

        checked_at = utc_now_naive()
        record = self.db.get(BacklinkRecord, rec_id)
        if record is None:
            raise NotFoundError("The linked backlink record no longer exists.")
        self._apply_inspection_result(record, res, checked_at=checked_at)
        self.db.commit()

        refreshed = self.db.get(AdminNotification, notification_id)
        assert refreshed is not None
        verified = res.backlink_verification_status == "verified"
        msg = (
            "Backlink is live and verified — notification automatically resolved."
            if verified
            else (
                res.non_indexable_reason
                or res.error_message
                or f"Backlink still {res.backlink_verification_status.replace('_', ' ')}."
            )
        )
        return NotificationRecheckResponse(
            notification=self._serialize(refreshed, self._website_names()),
            verified=verified,
            verification_status=res.backlink_verification_status,
            http_status=res.http_status,
            message=msg,
        )
