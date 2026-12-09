from __future__ import annotations

from datetime import timedelta

from sqlalchemy.orm import Session

from app.config import Settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.models.backlink_indexing import (
    BacklinkIndexingJob,
    BacklinkIndexingResult,
    BacklinkRecord,
    IndexingSubmissionHistory,
)
from app.models.base import utc_now_naive
from app.repositories.twoindex_repo import TwoIndexRepository
from app.schemas.backlink_indexing import TwoIndexSettingsResponse, TwoIndexTestResponse
from app.services.backlink_indexing.backlink_bank_sync import ensure_result_row
from app.services.backlink_indexing.twoindex import TwoIndexClient, TwoIndexResult
from app.services.scanner.exceptions import ScannerError
from app.services.scanner.security import DNSResolver, validate_outbound_url

_UNCONFIRMED = {"submitting", "verification_required"}
_SUCCESS = {"accepted", "already_submitted"}


class TwoIndexBacklinkWorkflow:
    def __init__(
        self, db: Session, settings: Settings, client: TwoIndexClient,
        *, resolver: DNSResolver | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.client = client
        self.repo = TwoIndexRepository(db)
        self.resolver = resolver

    def configuration(self, *, lock: bool = False) -> TwoIndexSettingsResponse:
        enabled = self.settings.two_index_enabled
        has_token = bool(self.settings.two_index_api_token.get_secret_value().strip())
        project_id = self.repo.project_id(lock=lock)
        return TwoIndexSettingsResponse(
            environment_enabled=enabled,
            token_configured=has_token,
            project_id=project_id,
            ready=bool(enabled and has_token and project_id),
        )

    def require_project(self, *, lock: bool = False) -> int:
        cfg = self.configuration(lock=lock)
        if not cfg.environment_enabled:
            raise ConflictError("2index is disabled. Set TWO_INDEX_ENABLED=true to enable it.")
        if not cfg.token_configured:
            raise ValidationAppError("Set TWO_INDEX_API_TOKEN in the server environment.")
        if cfg.project_id is None:
            raise ValidationAppError("Save an external project ID in Indexing Integrations.")
        return cfg.project_id

    def test_project(self) -> TwoIndexTestResponse:
        project_id = self.require_project()
        self.db.rollback()
        result = self.client.verify_project(project_id)
        return TwoIndexTestResponse(status=result.status, message=result.message)

    def lookup(self, backlink_id: int) -> None:
        project_id = self.require_project()
        pair = self.repo.state(backlink_id)
        if pair is None:
            raise NotFoundError(f"Backlink #{backlink_id} not found.")
        url = pair[0].referring_url
        self.db.rollback()
        if not self._is_public(url):
            raise ValidationAppError("2index requires a public HTTP or HTTPS backlink URL.")
        result = self.client.lookup(project_id, url)
        pair = self.repo.state(backlink_id, lock=True)
        if pair is None or pair[0].referring_url != url:
            raise ConflictError("This backlink changed during the 2index status check.")
        record, entry = pair
        persisted = entry or ensure_result_row(self.db, record)
        self._write_result(record, persisted, project_id, result, action="check_status")
        self.db.commit()

    def execute(
        self, job_id: int, attempt: int, *, skip_already_indexed: bool,
    ) -> BacklinkIndexingJob:
        job = self.repo.job(job_id)
        if job is None:
            raise NotFoundError(f"Backlink indexing job #{job_id} not found.")
        if not self._owns(job, attempt):
            self.db.rollback()
            return job
        try:
            project_id = self.require_project()
        except (ConflictError, ValidationAppError) as exc:
            return self._stop(job, str(exc))
        if (job.filters_json or {}).get("twoindex_project_id") != project_id:
            return self._stop(job, "The configured 2index project changed. Start a new run.")
        pending_ids = list(job.backlink_ids_json or [])[job.progress_count :]
        self.db.commit()
        project = self.client.verify_project(project_id)
        for backlink_id in pending_ids:
            job = self.repo.job(job_id)
            assert job is not None
            if not self._owns(job, attempt):
                self.db.rollback()
                return job
            if project.status != "verified":
                return self._stop(job, project.message, retry_after=project.retry_after_seconds)
            pair = self.repo.state(backlink_id, lock=True)
            if pair is None:
                self._advance(job, "skipped")
                continue
            record, entry = pair
            if entry is None:
                self._advance(job, "skipped")
                continue
            same_project = entry.twoindex_project_id == project_id
            status = entry.twoindex_status if same_project else None
            reconcile = status in _UNCONFIRMED
            url = record.referring_url
            if not reconcile and (
                status in _SUCCESS
                or record.backlink_verification_status != "verified"
                or not entry.http_accessible
                or not entry.is_indexable
                or (skip_already_indexed and record.google_index_status == "indexed")
            ):
                self._advance(job, "skipped")
                continue

            if not reconcile:
                entry.twoindex_project_id = project_id
                entry.twoindex_status = "submitting"
                entry.twoindex_provider_status = None
                entry.twoindex_retry_after_at = None
                entry.twoindex_submitted_at = None
                entry.twoindex_last_http_status = None
                entry.twoindex_last_response = None
            job.heartbeat_at = utc_now_naive()
            self.db.commit()

            if not self._is_public(url):
                result = TwoIndexResult("failed", "The backlink URL is not a public web address.")
            elif reconcile:
                result = self.client.lookup(project_id, url)
                if result.status != "already_submitted":
                    result = TwoIndexResult(
                        "verification_required",
                        "Could not confirm the earlier submission. Check the 2index project.",
                        result.http_status,
                        provider_status=result.provider_status,
                    )
            else:
                result = self.client.submit(project_id, url)

            job = self.repo.job(job_id)
            assert job is not None
            pair = self.repo.state(backlink_id, lock=True)
            if pair is None or pair[0].referring_url != url or pair[1] is None:
                if not self._owns(job, attempt):
                    self.db.rollback()
                    return job
                self._advance(job, "skipped")
                continue
            record, entry = pair
            if not self._owns(job, attempt):
                self.db.rollback()
                return job
            action = "reconcile_submission" if reconcile else "submit_url"
            self._write_result(record, entry, project_id, result, action=action, job_id=job.id)
            if result.status == "rate_limited":
                return self._stop(job, result.message, retry_after=result.retry_after_seconds or 60)
            self._advance(job, result.status)

        job = self.repo.job(job_id)
        assert job is not None
        if not self._owns(job, attempt):
            self.db.rollback()
            return job
        job.status = "completed"
        job.deferred_reason = None
        job.completed_at = utc_now_naive()
        self.db.commit()
        return job

    def _is_public(self, url: str) -> bool:
        try:
            validate_outbound_url(url, resolver=self.resolver)
        except (ScannerError, ValueError):
            return False
        return True

    @staticmethod
    def _owns(job: BacklinkIndexingJob, attempt: int) -> bool:
        return job.status == "processing" and job.attempt_count == attempt

    def _advance(self, job: BacklinkIndexingJob, status: str) -> None:
        job.progress_count += 1
        job.processed_count += 1
        job.heartbeat_at = utc_now_naive()
        if status == "accepted":
            job.twoindex_accepted_count += 1
        elif status in {"skipped", "already_submitted"}:
            job.skipped_count += 1
        else:
            job.failed_count += 1
        self.db.commit()

    def _stop(
        self, job: BacklinkIndexingJob, message: str, *, retry_after: int | None = None,
    ) -> BacklinkIndexingJob:
        now = utc_now_naive()
        if retry_after is not None:
            job.status = "deferred"
            job.deferred_reason = message
            job.available_at = now + timedelta(seconds=retry_after)
        else:
            job.status = "failed"
            job.error_message = message
            job.completed_at = now
        job.heartbeat_at = now
        self.db.commit()
        return job

    def _write_result(
        self,
        record: BacklinkRecord,
        entry: BacklinkIndexingResult,
        project_id: int,
        result: TwoIndexResult,
        *,
        action: str,
        job_id: int | None = None,
    ) -> None:
        now = utc_now_naive()
        same_project = entry.twoindex_project_id == project_id
        prior = entry.twoindex_status if same_project else None
        if not same_project:
            entry.twoindex_submitted_at = None
        entry.twoindex_project_id = project_id
        entry.twoindex_last_http_status = result.http_status
        entry.twoindex_last_response = result.message
        entry.twoindex_provider_status = result.provider_status
        if action == "check_status" and result.status not in _SUCCESS and prior in _SUCCESS:
            # A lookup error does not erase the saved receipt.
            entry.twoindex_status = prior
        elif action == "check_status" and result.status not in _SUCCESS and prior in _UNCONFIRMED:
            entry.twoindex_status = "verification_required"
        else:
            entry.twoindex_status = (
                "not_submitted" if result.status == "not_found" else result.status
            )
        if result.status == "accepted":
            entry.twoindex_submitted_at = now
        entry.twoindex_retry_after_at = (
            now + timedelta(seconds=result.retry_after_seconds)
            if result.retry_after_seconds is not None else None
        )
        self.db.add(IndexingSubmissionHistory(
            backlink_record_id=record.id,
            job_id=job_id,
            provider="twoindex",
            action=action,
            url=record.referring_url,
            host=record.referring_host,
            outcome=result.status,
            http_status=result.http_status,
            retry_after_seconds=result.retry_after_seconds,
            request_payload_json={"project_id": project_id},
            response_payload_json={
                "message": result.message,
                "provider_status": result.provider_status,
                "provider_link_id": result.provider_link_id,
            },
            error_message=result.message if result.status in _UNCONFIRMED | {"failed"} else None,
        ))
