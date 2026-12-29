from __future__ import annotations

import hashlib
from types import SimpleNamespace

import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.models.backlink_indexing import BacklinkIndexingResult, BacklinkRecord
from app.models.base import Base
from app.models.notification import AdminNotification
from app.models.website import Website
from app.services.automation import REPLAY_SAFE
from app.services.automation_handlers import HANDLER_CATALOG
from app.services.automation_plan import DEFAULT_ORDER
from app.services.notification_service import NotificationService
from app.services.scanner.security import SafeHttpFetcher


def _sqlite_session():
    from sqlalchemy import Integer

    engine = create_engine("sqlite:///:memory:", future=True)
    for tbl in (
        Website.__table__,
        BacklinkRecord.__table__,
        BacklinkIndexingResult.__table__,
        AdminNotification.__table__,
    ):
        for col in tbl.columns:
            if col.primary_key:
                col.type = col.type.with_variant(Integer, "sqlite")
    Base.metadata.create_all(
        engine,
        tables=[
            Website.__table__,
            BacklinkRecord.__table__,
            BacklinkIndexingResult.__table__,
            AdminNotification.__table__,
        ],
    )
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)()


def test_backlink_live_check_is_registered_in_automation_engine() -> None:
    assert "backlink_live_check" in HANDLER_CATALOG
    assert "backlink_live_check" in REPLAY_SAFE
    assert "backlink_live_check" in DEFAULT_ORDER


def test_backlink_live_check_creates_deduplicates_and_auto_resolves_notifications() -> None:
    db = _sqlite_session()
    try:
        site = Website(
            name="Raze Casino",
            brand_name="Raze",
            domain="raze.example.com",
            status="active",
        )
        db.add(site)
        db.commit()
        db.refresh(site)

        def _add_backlink(ref_url: str, dest_url: str) -> BacklinkRecord:
            rec = BacklinkRecord(
                root_website_id=site.id,
                referring_url=ref_url,
                referring_url_hash=hashlib.sha256(ref_url.encode()).hexdigest(),
                referring_host="blog.example.org",
                destination_url=dest_url,
                platform_key="telegraph",
                medium_account_name="Raze Telegraph",
                source_kind="editorial",
            )
            db.add(rec)
            db.commit()
            db.refresh(rec)
            return rec

        bl_live = _add_backlink(
            "https://blog.example.org/live-post",
            "https://raze.example.com/slots",
        )
        bl_removed = _add_backlink(
            "https://blog.example.org/deleted-post",
            "https://raze.example.com/sports",
        )
        bl_stripped = _add_backlink(
            "https://blog.example.org/link-removed",
            "https://raze.example.com/promo",
        )

        # Round 1: one live, one 404 removed, one 200 without our link
        state = {"stripped_restored": False}

        def transport_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/robots.txt":
                return httpx.Response(200, text="User-agent: *\nAllow: /\n")
            if request.url.path == "/live-post":
                return httpx.Response(
                    200,
                    text=(
                        "<html><body><h1>Guide</h1>"
                        "<a href='https://raze.example.com/slots'>Top Slots</a>"
                        "</body></html>"
                    ),
                )
            if request.url.path == "/deleted-post":
                return httpx.Response(404, text="<html><body>Not Found</body></html>")
            if request.url.path == "/link-removed":
                if state["stripped_restored"]:
                    return httpx.Response(
                        200,
                        text=(
                            "<html><body>"
                            "<a href='https://raze.example.com/promo'>Promo</a>"
                            "</body></html>"
                        ),
                    )
                return httpx.Response(
                    200,
                    text="<html><body><p>Article without any link now.</p></body></html>",
                )
            return httpx.Response(404)

        settings = Settings(scanner_enable_playwright=False)
        fetcher = SafeHttpFetcher(
            settings=settings,
            transport=httpx.MockTransport(transport_handler),
            resolver=lambda _host, _port: ["93.184.216.34"],
        )
        svc = NotificationService(db=db, settings=settings, fetcher=fetcher)

        summary1 = svc.check_backlinks_for_website(site.id, sync_first=False)
        assert summary1.checked == 3
        assert summary1.verified == 1
        assert summary1.missing == 2
        assert summary1.removed == 1
        assert summary1.not_found == 1
        assert summary1.notifications_opened == 2
        assert summary1.notifications_resolved == 0

        listed = svc.list_notifications(status="open")
        assert listed.total == 2
        assert listed.stats.unread_count == 2
        assert listed.stats.removed_count == 1
        assert listed.stats.not_found_count == 1
        by_bl = {item.backlink_record_id: item for item in listed.items}
        assert by_bl[bl_removed.id].notification_type == "backlink_removed"
        assert by_bl[bl_removed.id].http_status == 404
        assert by_bl[bl_stripped.id].notification_type == "backlink_link_missing"
        assert bl_live.id not in by_bl

        # Round 2: running again deduplicates existing notifications (increments occurrences)
        summary2 = svc.check_backlinks_for_website(site.id, sync_first=False)
        assert summary2.notifications_opened == 0
        listed2 = svc.list_notifications(status="open")
        assert listed2.total == 2
        assert all(item.occurrences == 2 for item in listed2.items)

        # Round 3: mark read, then restore the stripped link and recheck it -> auto-resolves!
        removed_notif = by_bl[bl_removed.id]
        updated_read = svc.update_status(removed_notif.id, "read")
        assert updated_read.status == "read"
        assert svc.stats().unread_count == 1

        state["stripped_restored"] = True
        stripped_notif = by_bl[bl_stripped.id]
        recheck = svc.recheck_notification(stripped_notif.id)
        assert recheck.verified is True
        assert recheck.notification.status == "resolved"

        final_stats = svc.stats()
        assert final_stats.open_count == 1
        assert final_stats.resolved_count == 1
        assert final_stats.unread_count == 0
        assert isinstance(SimpleNamespace(ok=True), SimpleNamespace)
    finally:
        db.close()
