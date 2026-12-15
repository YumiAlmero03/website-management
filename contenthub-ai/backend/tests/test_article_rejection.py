from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app.core.dependencies import get_editorial_service, require_admin, require_csrf
from app.core.exceptions import AppError, ConflictError
from app.routers import editorial as editorial_router
from app.services.editorial.editorial_service import EditorialService


def test_reject_editorial_article_deletes_article_and_topic_and_blocks_published() -> None:
    deleted: list[tuple[Any, Any]] = []
    released_reservations: list[tuple[int, int]] = []

    draft_topic = SimpleNamespace(
        id=21,
        website_id=7,
        status="approved",
        medium_id=3,
        reservation_id=88,
        brief_json={},
    )
    draft_article = SimpleNamespace(
        id=11,
        website_id=7,
        topic_id=21,
        title="Draft to Reject",
        status="draft",
    )
    queued_job = SimpleNamespace(id=50, article_id=11, status="queued", completed_at=None)

    pub_topic = SimpleNamespace(
        id=22,
        website_id=7,
        status="published",
        medium_id=None,
        reservation_id=None,
        brief_json={},
    )
    pub_article = SimpleNamespace(
        id=12,
        website_id=7,
        topic_id=22,
        title="Already Published",
        status="published",
    )

    articles = {11: draft_article, 12: pub_article}
    topics = {21: draft_topic, 22: pub_topic}

    class _Repo:
        def get_article(self, _wid: int, aid: int, **_kw: Any) -> Any:
            return articles.get(aid)

        def get_topic(self, _wid: int, tid: int, **_kw: Any) -> Any:
            return topics.get(tid)

        def list_publication_records(self, _aid: int) -> list[Any]:
            return []

        def list_publication_jobs_for_article(self, aid: int) -> list[Any]:
            return [queued_job] if aid == 11 else []

        def delete_topic(self, topic: Any, *, article: Any = None) -> None:
            deleted.append((topic.id, article.id if article else None))
            topics.pop(topic.id, None)
            if article is not None:
                articles.pop(article.id, None)

    service = EditorialService(
        settings=SimpleNamespace(app_timezone="Asia/Manila"),  # type: ignore[arg-type]
        website_repo=SimpleNamespace(),  # type: ignore[arg-type]
        content_repo=SimpleNamespace(),  # type: ignore[arg-type]
        keyword_repo=SimpleNamespace(),  # type: ignore[arg-type]
        editorial_repo=_Repo(),  # type: ignore[arg-type]
        fetcher=SimpleNamespace(),  # type: ignore[arg-type]
        medium_service=SimpleNamespace(
            release_reservation=lambda mid, rid: released_reservations.append((mid, rid))
        ),  # type: ignore[arg-type]
    )

    app = FastAPI()

    @app.exception_handler(AppError)
    async def _handle_err(_req: Any, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "code": exc.code},
        )

    app.include_router(editorial_router.router, prefix="/api/v1")
    admin = SimpleNamespace(user=SimpleNamespace(id=1))
    app.dependency_overrides[require_admin] = lambda: admin
    app.dependency_overrides[require_csrf] = lambda: admin
    app.dependency_overrides[get_editorial_service] = lambda: service

    client = TestClient(app)

    # Published article cannot be rejected/deleted
    pub_resp = client.post("/api/v1/editorial/websites/7/articles/12/reject")
    assert pub_resp.status_code == 409
    assert 12 in articles

    # Draft article is permanently removed along with its topic, queued job cancelled,
    # and medium reservation released
    resp = client.post("/api/v1/editorial/websites/7/articles/11/reject")
    assert resp.status_code == 204
    assert deleted == [(21, 11)]
    assert 11 not in articles
    assert 21 not in topics
    assert queued_job.status == "cancelled"
    assert released_reservations == [(3, 88)]

    # Rejecting again returns 404 because it was completely removed
    again = client.post("/api/v1/editorial/websites/7/articles/11/reject")
    assert again.status_code == 404


def test_reject_editorial_article_blocks_active_processing_publication_job() -> None:
    topic = SimpleNamespace(
        id=31, website_id=7, status="approved", medium_id=None, reservation_id=None, brief_json={}
    )
    article = SimpleNamespace(id=15, website_id=7, topic_id=31, title="Publishing", status="draft")
    processing_job = SimpleNamespace(id=60, article_id=15, status="processing", completed_at=None)

    service = EditorialService(
        settings=SimpleNamespace(app_timezone="Asia/Manila"),  # type: ignore[arg-type]
        website_repo=SimpleNamespace(),  # type: ignore[arg-type]
        content_repo=SimpleNamespace(),  # type: ignore[arg-type]
        keyword_repo=SimpleNamespace(),  # type: ignore[arg-type]
        editorial_repo=SimpleNamespace(
            get_article=lambda _w, _a, **_k: article,
            get_topic=lambda _w, _t, **_k: topic,
            list_publication_records=lambda _a: [],
            list_publication_jobs_for_article=lambda _a: [processing_job],
        ),  # type: ignore[arg-type]
        fetcher=SimpleNamespace(),  # type: ignore[arg-type]
    )

    with pytest.raises(ConflictError, match="publication jobs"):
        service.reject_article(7, 15, user_id=1)


def test_website_blog_reject_allows_deleting_already_archived_cancelled_article() -> None:
    from app.services.editorial.website_blog_publication import WebsiteBlogPublication

    deleted: list[Any] = []
    committed = []

    archived_article = SimpleNamespace(id=2, website_id=1, topic_id=11, status="archived")
    cancelled_slot = SimpleNamespace(
        id=1,
        website_id=1,
        topic_id=11,
        article_id=2,
        keyword="betting rules",
        active_keyword_hash=None,
        actual_published_at=None,
        publication_job_id=None,
        approved_revision_id=None,
        error_message=None,
    )
    rejected_topic = SimpleNamespace(id=11, website_id=1, status="rejected", brief_json={})

    fake_db = SimpleNamespace(
        delete=lambda obj: deleted.append(obj),
        flush=lambda: None,
        commit=lambda: committed.append(True),
    )
    fake_editorial = SimpleNamespace(
        editorial_repo=SimpleNamespace(
            db=fake_db,
            get_article=lambda _w, _a, **_k: archived_article,
            list_publication_records=lambda _a: [],
        )
    )
    pub = WebsiteBlogPublication(fake_editorial)  # type: ignore[arg-type]
    pub.repo = SimpleNamespace(  # type: ignore[assignment]
        db=fake_db,
        website=lambda _w, **_k: SimpleNamespace(id=1, planned_keyword_bank=[]),
        slot_for_article=lambda _w, _a, **_k: cancelled_slot,
        ai_job=lambda _w, _a: None,
        topic=lambda _t: rejected_topic,
    )

    # Cancel (soft) still refuses an already-cancelled website blog
    with pytest.raises(ConflictError, match="already been published or cancelled"):
        pub.cancel(1, 2, user_id=1, reject=False)

    # Reject (permanent delete) cleanly removes slot, article, and topic
    pub.cancel(1, 2, user_id=1, reject=True)
    assert deleted == [cancelled_slot, archived_article, rejected_topic]
    assert committed == [True]

    # Published website blog remains protected even with reject=True
    published_article = SimpleNamespace(id=3, website_id=1, topic_id=12, status="published")
    pub.editorial.editorial_repo.get_article = lambda _w, _a, **_k: published_article
    with pytest.raises(ConflictError, match="already been published"):
        pub.cancel(1, 3, user_id=1, reject=True)
