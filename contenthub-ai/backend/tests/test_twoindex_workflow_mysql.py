from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError
from app.models.backlink_indexing import BacklinkIndexingJob
from app.models.user import User
from app.models.website import Website
from app.schemas.backlink_indexing import (
    BacklinkBankCreateRequest,
    RunBacklinkIndexingRequest,
    TwoIndexSettingsPayload,
)
from app.services.backlink_indexing.backlink_bank_sync import ensure_result_row
from app.services.backlink_indexing.service import BacklinkIndexingManagerService
from app.services.scanner.security import SafeHttpFetcher
from tests.test_backlink_indexing_mysql import _setup_mysql_session_factory

pytestmark = pytest.mark.mysql


def test_twoindex_submits_verified_backlinks_and_checkpoints_uncertain_receipts() -> None:
    cfg, _sessions, engine = _setup_mysql_session_factory()
    settings = cfg.model_copy(update={
        "two_index_enabled": True, "two_index_api_token": SecretStr("fixture-token"),
    })
    requests: list[tuple[str, str, dict]] = []
    remote: set[str] = set()

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer fixture-token"
        assert request.url.host == "2index.ninja"
        body = json.loads(request.content) if request.content else {}
        path = request.url.path
        requests.append((request.method, path, body))
        if path.endswith("/project/42"):
            return httpx.Response(200, json={"success": True, "project": {
                "id": 42, "type": "indexing", "links_type": "external", "status": "in progress",
            }})
        if path.endswith("/link/status"):
            url = body["link"]
            if url in remote:
                return httpx.Response(200, json={
                    "success": True, "link": {"id": 5, "url": url, "google": "In the queue"},
                })
            return httpx.Response(200, json={"success": False, "errors": ["URL not found"]})
        assert path.endswith("/link/add")
        assert (body["google"], body["bing"], body["yandex"]) == (1, 0, 0)
        assert len(body["links"]) == 1
        url = body["links"][0]
        if url.endswith("/uncertain"):
            return httpx.Response(503)
        remote.add(url)
        return httpx.Response(200, json={"success": True, "project_id": 42, "invalid_links": []})

    try:
        with (
            engine.connect() as connection,
            connection.begin() as transaction,
            Session(
                bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False,
            ) as db,
        ):
            tag = uuid4().hex[:8]
            user = User(
                email=f"{tag}@example.test", display_name="Test Admin", password_hash="unused",
            )
            site = Website(name="2index Fixture", domain=f"site-{tag}.example.test")
            db.add_all([user, site])
            db.flush()
            fetcher = SafeHttpFetcher(settings=settings, resolver=lambda *_: ["93.184.216.34"])
            service = BacklinkIndexingManagerService(
                db=db, settings=settings, fetcher=fetcher,
                twoindex_transport=httpx.MockTransport(respond),
                health_service=SimpleNamespace(
                    get_system_resources=lambda: SimpleNamespace(guardian_status="normal"),
                ),
                dispatcher=lambda _job_id: None,
            )
            configured = service.update_twoindex_settings(
                TwoIndexSettingsPayload(project_id=42), user_id=user.id, ip_address=None,
            )
            assert configured.ready
            assert "fixture-token" not in configured.model_dump_json()
            assert service.test_twoindex_settings().status == "verified"
            base_url = f"https://publisher-{tag}.test"
            ids = {}
            for label in ("accepted", "existing", "uncertain", "unverified"):
                item = service.create_website_backlink(
                    site.id, BacklinkBankCreateRequest(referring_url=f"{base_url}/{label}"),
                )
                ids[label] = item.id
                record, state = service.twoindex.repo.state(item.id)
                assert record is not None
                state = state or ensure_result_row(db, record)
                state.http_accessible = True
                state.is_indexable = True
                if label != "unverified":
                    record.backlink_verification_status = "verified"
            db.commit()
            remote.add(f"{base_url}/existing")

            disabled = BacklinkIndexingManagerService(
                db=db, settings=settings.model_copy(update={"two_index_enabled": False}),
                dispatcher=lambda _job_id: None, twoindex_transport=httpx.MockTransport(respond),
            )
            before = len(requests)
            assert disabled.get_integrations_overview().twoindex.ready is False
            payload = RunBacklinkIndexingRequest(website_id=site.id, mode="twoindex")
            with pytest.raises(ConflictError, match="disabled"):
                disabled.start_run(payload)
            with pytest.raises(ConflictError, match="disabled"):
                disabled.test_twoindex_settings()
            assert len(requests) == before

            started = service.start_run(payload, user_id=user.id)
            assert (started.mode, started.requested_count) == ("twoindex", 3)
            with pytest.raises(ConflictError, match="already active"):
                service.start_run(payload, user_id=user.id)
            done = service.execute_job(started.id)
            assert (done.status, done.processed_count, done.twoindex_accepted_count) == (
                "completed", 3, 1,
            )
            assert (done.skipped_count, done.failed_count) == (1, 1)
            assert service.get_backlink_detail(ids["accepted"]).item.twoindex_status == "accepted"
            assert (
                service.get_backlink_detail(ids["existing"]).item.twoindex_status
                == "already_submitted"
            )
            uncertain = service.get_backlink_detail(ids["uncertain"])
            assert uncertain.item.twoindex_status == "verification_required"
            assert uncertain.item.google_index_status == "not_checked"
            assert uncertain.history[0].provider == "twoindex"

            before = len(requests)
            assert service.start_run(payload, user_id=user.id).requested_count == 0
            assert len(requests) == before
            remote.add(f"{base_url}/uncertain")
            checked = service.check_twoindex_status(ids["uncertain"])
            assert checked.item.twoindex_status == "already_submitted"
            assert checked.item.twoindex_provider_status == "In the queue"
            assert checked.item.google_index_status == "not_checked"
            assert len(requests) == before + 1
            for _, path, data in requests:
                if path.endswith("/link/add"):
                    assert data["links"][0] in {f"{base_url}/accepted", f"{base_url}/uncertain"}
            assert db.get(BacklinkIndexingJob, started.id).twoindex_accepted_count == 1
            db.rollback()
            transaction.rollback()
    finally:
        engine.dispose()
