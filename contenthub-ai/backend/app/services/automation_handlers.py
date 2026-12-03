from __future__ import annotations

import contextlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.config import Settings
from app.core.exceptions import ConflictError, ValidationAppError
from app.models.ai_provider import AiProvider
from app.models.base import ensure_utc, utc_now_naive
from app.models.website import Website
from app.models.website_content import WebsiteContent
from app.repositories.activity_log_repo import SQLAlchemyActivityLogRepository
from app.repositories.ai_repo import SQLAlchemyAiRepository
from app.repositories.automation_integration_repo import AutomationIntegrationRepository
from app.repositories.content_repo import SQLAlchemyContentRepository
from app.repositories.editorial_repo import SQLAlchemyEditorialRepository
from app.repositories.keyword_approval_repo import SQLAlchemyKeywordApprovalRepository
from app.repositories.media_repo import SQLAlchemyMediaRepository
from app.repositories.social_profile_repo import SQLAlchemySocialProfileRepository
from app.repositories.website_repo import SQLAlchemyWebsiteRepository
from app.schemas.ai import GenerateSocialRequest
from app.schemas.keyword_approval import AiKeywordRefineRequest
from app.schemas.medium import ManualTaskCreate
from app.services.ai.exceptions import AiProviderNotConfiguredError
from app.services.content.keyword_suggester import suggest_keywords_for_content
from app.services.content_approval_service import ContentApprovalService
from app.services.content_source import ContentSourceService
from app.services.editorial.editorial_service import EditorialService
from app.services.indexing_service import IndexingService
from app.services.mediums import MediumService
from app.services.monitoring.health_service import HealthService
from app.services.scanner.security import SafeHttpFetcher


class HandlerError(Exception):
    """Safe message for automation logs and a retry or verification instruction."""

    def __init__(
        self,
        detail: str,
        *,
        retryable: bool = False,
        retry_after_seconds: int | None = None,
        needs_verification: bool = False,
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        self.retryable = retryable
        self.retry_after_seconds = retry_after_seconds
        self.needs_verification = needs_verification


@dataclass(frozen=True)
class HandlerDefinition:
    label: str
    description: str
    blocked_reason: str | None = None


_EDITORIAL_PENDING = "Requires administrator verification of Phase 5 editorial dependencies."

HANDLER_CATALOG = {
    "scan": HandlerDefinition("Website scanning", "Discover changes through the existing scanner."),
    "keywords": HandlerDefinition("Keyword extraction", "Suggest keywords from extracted content."),
    "approval_prep": HandlerDefinition("Approval preparation", "Queue extracted pages for review."),
    "social_drafts": HandlerDefinition(
        "Social draft generation", "Generate drafts for approved posts."
    ),
    "social_publish": HandlerDefinition(
        "Scheduled social publishing",
        "Execute approved platform publication schedules.",
        "Verify exact revision and connection revalidation before unattended publication.",
    ),
    "index_recheck": HandlerDefinition(
        "Google index rechecks",
        "Inspect previously recorded indexing requests.",
    ),
    "backlink": HandlerDefinition(
        "Backlink verification",
        "Inspect the actual published links and their website targets.",
        "The Social Media backlink workflow still awaits administrator verification.",
    ),
    "search_console": HandlerDefinition(
        "Search Console refresh",
        "Refresh observed Search Console performance.",
        "Search Console research still awaits administrator verification.",
    ),
    "weekly_plan": HandlerDefinition(
        "Weekly editorial plans",
        "Prepare weekly topic suggestions.",
        _EDITORIAL_PENDING,
    ),
    "monthly_plan": HandlerDefinition(
        "Monthly editorial plans",
        "Prepare monthly topic suggestions.",
        _EDITORIAL_PENDING,
    ),
    "content_gaps": HandlerDefinition(
        "Content gap analysis",
        "Compare website and approved keyword coverage.",
        _EDITORIAL_PENDING,
    ),
    "keyword_opportunities": HandlerDefinition(
        "Keyword opportunities",
        "Review website and Search Console evidence.",
        _EDITORIAL_PENDING,
    ),
    "article_generate": HandlerDefinition(
        "Article generation",
        "Generate an approved topic's draft.",
        _EDITORIAL_PENDING,
    ),
    "article_seo": HandlerDefinition(
        "Article SEO checks",
        "Validate the saved draft and metadata.",
        _EDITORIAL_PENDING,
    ),
    "article_publish": HandlerDefinition(
        "Scheduled article publishing",
        "Publish an approved article.",
        _EDITORIAL_PENDING,
    ),
    "daily_report": HandlerDefinition(
        "Daily activity report",
        "Collect the day's recorded website activity.",
    ),
    "content_source_refresh": HandlerDefinition(
        "Content source refresh",
        "Refresh due assigned content sources through supported adapters.",
    ),
    "sports_schedule_sync": HandlerDefinition(
        "Sports schedule synchronization",
        "Sync confirmed facts from assigned schedule sources.",
    ),
    "backlink_prepare": HandlerDefinition(
        "Backlink content preparation",
        "Plan one topic per assigned Editorial account using approved links.",
    ),
    "random_prepare": HandlerDefinition(
        "Random content preparation",
        "Plan topics using verified cached source items and available slots.",
    ),
    "medium_targets": HandlerDefinition(
        "Medium posting targets",
        "Calculate current posting allocations for assigned accounts.",
    ),
    "medium_editorial_plan": HandlerDefinition(
        "Editorial medium planning",
        "Prepare medium-aware editorial plans after approval.",
        _EDITORIAL_PENDING,
    ),
    "manual_task_creation": HandlerDefinition(
        "Manual posting task creation",
        "Prepare source links and posting instructions for Manual accounts.",
    ),
}

_SOURCE_JOBS = {"content_source_refresh", "sports_schedule_sync"}
_MEDIUM_JOBS = {"backlink_prepare", "random_prepare", "medium_targets", "manual_task_creation"}

_BULK_PREPARATION_LIMIT = 20


def _result(
    summary: str,
    *,
    processed: int = 0,
    succeeded: int = 0,
    skipped: int = 0,
    failed: int = 0,
    api_calls: int | None = 0,
    **details: Any,
) -> dict[str, Any]:
    return {
        "summary": summary,
        "processed": processed,
        "succeeded": succeeded,
        "skipped": skipped,
        "failed": failed,
        "api_calls": api_calls,
        **details,
    }


class HandlerRegistry:
    def __init__(self, settings: Settings, db: Session) -> None:
        self.settings = settings
        self.db = db
        self.integration_repo = AutomationIntegrationRepository(db)
        self.website_repo = SQLAlchemyWebsiteRepository(db)
        self.ai_repo = SQLAlchemyAiRepository(db)
        self.profile_repo = SQLAlchemySocialProfileRepository(db)
        self.review_repo = SQLAlchemyKeywordApprovalRepository(db)
        self.activity_repo = SQLAlchemyActivityLogRepository(db)

    def _gemini(self) -> AiProvider | None:
        return next(
            (
                provider
                for provider in self.ai_repo.list_providers()
                if provider.provider_type == "gemini"
                and provider.is_active
                and provider.generation_enabled
                and provider.last_test_status == "connected"
                and not provider.allow_paid_fallback
                and (provider.encrypted_api_key or self.settings.gemini_api_key.strip())
            ),
            None,
        )

    def readiness(self, kind: str, website_id: int) -> dict[str, Any]:
        handler = HANDLER_CATALOG.get(kind)
        if handler is None:
            return {"ready": False, "reason": "This automation handler is unknown."}
        if handler.blocked_reason:
            return {"ready": False, "reason": handler.blocked_reason}
        site = self.website_repo.get_by_id(website_id)
        if site is None or site.status != "active":
            return {"ready": False, "reason": "Select an active website."}
        if kind == "social_drafts":
            if not site.initial_scan_completed:
                return {"ready": False, "reason": "Complete the initial website scan first."}
            if self._gemini() is None:
                return {"ready": False, "reason": "Test and enable a free-first Gemini provider."}
            profiles = self.profile_repo.list_for_website(
                website_id,
                active_only=True,
                generation_only=True,
                automatic_only=True,
            )
            if not profiles:
                return {
                    "ready": False,
                    "reason": "Enable automatic generation on a social profile.",
                }
        if kind == "index_recheck" and not (
            site.gsc_property_verified_at
            and (site.gsc_property_url or "").strip()
            and (
                site.encrypted_gsc_service_account_json or self.settings.google_service_account_json
            )
        ):
            return {
                "ready": False,
                "reason": "Verify the configured Search Console property first.",
            }
        if kind in _SOURCE_JOBS:
            source_type = "sports_schedule" if kind == "sports_schedule_sync" else None
            plan = ContentSourceService(self.db, self.settings).refresh_plan(
                website_id, source_type=source_type
            )
            if not plan["supported_sources"]:
                return {
                    "ready": False,
                    "reason": "Assign an active source supported by a public retrieval adapter.",
                }
        if kind in _MEDIUM_JOBS and not self._medium_accounts(kind, website_id):
            return {"ready": False, "reason": "Assign an active medium in the required category."}
        return {"ready": True, "reason": None}

    def dry_run(self, kind: str, website_id: int) -> dict[str, Any]:
        dependency = self.readiness(kind, website_id)
        handler = HANDLER_CATALOG.get(kind)
        return _result(
            "Preview only. No records were changed by the automation action.",
            dry_run=True,
            intended_actions=[handler.description] if handler else [],
            dependency=dependency,
        )

    def execute(self, kind: str, website_id: int, *, run_id: int) -> dict[str, Any]:
        dependency = self.readiness(kind, website_id)
        if not dependency["ready"]:
            raise HandlerError(dependency["reason"])
        site = self.website_repo.get_by_id(website_id)
        if site is None:
            raise HandlerError("The website was removed before the run started.")
        try:
            if kind == "scan":
                return self._scan(site, run_id)
            if kind == "keywords":
                return self._keywords(site)
            if kind == "approval_prep":
                return self._prepare_approval(site)
            if kind == "social_drafts":
                return self._social(site, run_id)
            if kind == "index_recheck":
                return self._index(site, run_id)
            if kind == "daily_report":
                return self._report(site)
            if kind in _SOURCE_JOBS:
                source_type = "sports_schedule" if kind == "sports_schedule_sync" else None
                result = ContentSourceService(self.db, self.settings).refresh_for_website(
                    site.id,
                    source_type=source_type,
                )
                if wait := result.get("retry_after_seconds"):
                    raise HandlerError(result["summary"], retryable=True, retry_after_seconds=wait)
                return result
            if kind in _MEDIUM_JOBS:
                return self._medium_work(kind, site)
        except ConflictError as exc:
            raise HandlerError(
                "An existing worker still owns this resource.", retryable=True
            ) from exc
        except ValidationAppError as exc:
            raise HandlerError("The service rejected an invalid or ineligible target.") from exc
        raise HandlerError("This handler is unavailable.")

    def _medium_accounts(self, kind: str, website_id: int) -> list[Any]:
        category = {
            "backlink_prepare": "editorial",
            "random_prepare": "editorial",
            "manual_task_creation": "manual",
        }.get(kind)
        return MediumService(self.db).list_mediums(
            category=category,
            website_id=website_id,
            is_active=True,
        )

    def _medium_work(self, kind: str, site: Website) -> dict[str, Any]:
        accounts = self._medium_accounts(kind, site.id)
        mediums = MediumService(self.db)
        if kind == "medium_targets":
            return _result(
                f"Calculated allocations for {len(accounts)} medium accounts.",
                processed=len(accounts),
                succeeded=len(accounts),
                allocations=[
                    mediums.posting_targets(account.id, website_id=site.id).model_dump(
                        mode="json",
                    )
                    for account in accounts[:10]
                ],
            )
        editorial_repo = SQLAlchemyEditorialRepository(self.db)
        succeeded = 0
        skipped = 0
        now = datetime.now(UTC)
        fetcher = SafeHttpFetcher(settings=self.settings)
        try:
            editorial = EditorialService(
                settings=self.settings,
                website_repo=self.website_repo,
                content_repo=SQLAlchemyContentRepository(self.db),
                keyword_repo=self.review_repo,
                editorial_repo=editorial_repo,
                fetcher=fetcher,
                medium_service=mediums,
            )
            for account in accounts[:10]:
                try:
                    if kind == "manual_task_creation":
                        if not self._prepare_manual_task(
                            account.id, site.id, now, editorial_repo, mediums
                        ):
                            skipped += 1
                            continue
                    else:
                        post_type = "backlink_post" if kind == "backlink_prepare" else "random_post"
                        editorial.generate_plan(
                            site.id,
                            plan_type="weekly",
                            starts_at=now + timedelta(minutes=5),
                            ends_at=now + timedelta(days=7),
                            article_count=1,
                            user_id=None,
                            medium_id=account.id,
                            post_type=post_type,
                        )
                except (ConflictError, ValidationAppError):
                    self.db.rollback()
                    skipped += 1
                else:
                    succeeded += 1
        finally:
            fetcher.close()
        return _result(
            f"Prepared {succeeded} items for administrator review or manual action.",
            processed=succeeded + skipped,
            succeeded=succeeded,
            skipped=skipped,
        )

    def _prepare_manual_task(
        self,
        medium_id: int,
        website_id: int,
        now: datetime,
        editorial: SQLAlchemyEditorialRepository,
        mediums: MediumService,
    ) -> bool:
        sources = editorial.medium_sources(website_id, medium_id)
        candidates = editorial.available_source_items(
            [source.id for source in sources],
            medium_id,
            utc_now_naive() - timedelta(days=7),
        )
        for item in candidates[:10]:
            key = f"manual:reference:{item.id}"
            if mediums.repo.reservation_by_key(medium_id, key):
                continue
            source = next(source for source in sources if source.id == item.source_id)
            instructions = [source.instructions or "Review the original source before posting."]
            if account_instructions := (source.platform_instructions or {}).get(
                mediums.get_medium(medium_id).platform_key,
            ):
                instructions.append(account_instructions)
            mediums.create_manual_task(
                medium_id,
                ManualTaskCreate(
                    website_id=website_id,
                    post_type="random_post",
                    scheduled_at=now + timedelta(minutes=15),
                    idempotency_key=key,
                    caption=f"Discussion: {item.title}\n\nSource: {item.source_url}",
                    target_url=item.source_url,
                    instructions="\n".join(instructions)[:8000],
                ),
            )
            return True
        return False

    def _approval_service(self) -> ContentApprovalService:
        return ContentApprovalService(
            settings=self.settings,
            keyword_approval_repo=self.review_repo,
            content_repo=SQLAlchemyContentRepository(self.db),
            website_repo=self.website_repo,
            media_repo=SQLAlchemyMediaRepository(self.db),
            activity_repo=self.activity_repo,
            ai_repo=self.ai_repo,
        )

    def _scan(self, site: Website, run_id: int) -> dict[str, Any]:
        from app.cli import _build_scan_executor

        service = _build_scan_executor(self.db, self.settings)
        service.approval_service = None
        service.ai_generation_service = None
        trigger = f"automation:{run_id}"
        try:
            existing = self.integration_repo.scan_for_run(site.id, trigger)
            if existing is not None and existing.status in {
                "completed",
                "partially_completed",
                "incomplete",
            }:
                scan = service.get_scan(existing.id)
            else:
                if existing is not None and existing.status in {"pending", "processing"}:
                    scan = service.execute_scan(existing.id)
                else:
                    previous = service.scan_log_repo.get_latest_incomplete_for_website(site.id)
                    mode = "incremental" if site.initial_scan_completed else "full"
                    if previous is not None and previous.urls_pending_extraction:
                        mode = "resume"
                    item = service.enqueue_scan(
                        site.id,
                        scan_mode=mode,
                        trigger_type=trigger,
                        dispatch=False,
                    )
                    scan = service.execute_scan(item.id)
        finally:
            service.fetcher.close()
        if scan.status in {"paused", "pending", "processing"}:
            raise HandlerError("The scan is paused or still running.", retryable=True)
        if scan.status not in {"completed", "partially_completed", "incomplete"}:
            raise HandlerError(f"Website scan #{scan.id} failed. See the scan log.")
        return _result(
            f"Website scan #{scan.id} finished with status {scan.status}.",
            processed=scan.articles_processed,
            succeeded=scan.new_articles + scan.updated_articles + scan.unchanged_articles,
            skipped=scan.skipped_articles + scan.excluded_count,
            failed=scan.failed_articles,
            api_calls=None,
            child_ids=[scan.id],
            pending_extraction=scan.urls_pending_extraction,
        )

    def _keywords(self, site: Website) -> dict[str, Any]:
        candidates = self.integration_repo.keyword_candidates(site.id, _BULK_PREPARATION_LIMIT)
        knowledge = self.ai_repo.get_knowledge_profile(site.id)
        local_provider = next(
            (
                provider
                for provider in self.ai_repo.list_providers()
                if provider.provider_type == "localai"
                and provider.is_active
                and provider.generation_enabled
            ),
            None,
        )
        created = 0
        attempted_refinement = False
        for candidate in candidates:
            suggestion = suggest_keywords_for_content(
                content=candidate, website=site, knowledge=knowledge
            )
            secondary = suggestion.secondary_keywords
            anchors = suggestion.anchor_text_variations
            method = suggestion.keyword_generation_method
            source = suggestion.suggestion_source
            if (
                not secondary
                and not attempted_refinement
                and local_provider is not None
                and candidate.content_type != "game_page"
            ):
                attempted_refinement = True
                with contextlib.suppress(AiProviderNotConfiguredError, ValidationAppError):
                    refined = self._approval_service().suggest_keywords_with_ai(
                        candidate.id,
                        AiKeywordRefineRequest(provider_id=local_provider.id),
                        user_id=None,
                        ip_address=None,
                    )
                    if (
                        refined.suggestion_source == "localai_assisted"
                        and refined.secondary_keywords
                    ):
                        secondary = refined.secondary_keywords
                        anchors = refined.anchor_text_variations
                        method = "localai"
                        source = "localai_assisted"
            fresh = self.db.get(
                WebsiteContent,
                candidate.id,
                with_for_update=True,
                populate_existing=True,
            )
            if (
                fresh is None
                or fresh.is_excluded
                or fresh.extraction_status != "extracted"
                or self.integration_repo.lock_keyword(candidate.id) is not None
            ):
                self.db.rollback()
                continue
            self.review_repo.upsert_keyword(
                website_id=site.id,
                website_content_id=fresh.id,
                data={
                    "focus_keyphrase": suggestion.focus_keyphrase,
                    "secondary_keywords_json": secondary,
                    "anchor_text_variations_json": anchors,
                    "image_alt_suggestions_json": suggestion.image_alt_suggestions,
                    "keyword_generation_method": method,
                    "keyword_generation_status": suggestion.keyword_generation_status,
                    "keyword_evidence_json": suggestion.keyword_evidence or [],
                    "keyword_scores_json": suggestion.keyword_scores or {},
                    "keyword_model": local_provider.selected_model if method == "localai" else None,
                    "keyword_generated_at": utc_now_naive(),
                    "suggestion_source": source,
                    "game_name": suggestion.game_name,
                    "provider_name": suggestion.provider_name,
                },
                change_note="Automation generated an initial keyword suggestion",
            )
            created += 1
        return _result(
            f"Prepared {created} new keyword mappings.",
            processed=len(candidates),
            succeeded=created,
            skipped=len(candidates) - created,
            api_calls=None if attempted_refinement else 0,
        )

    def _prepare_approval(self, site: Website) -> dict[str, Any]:
        candidates = self.integration_repo.approval_candidates(site.id, _BULK_PREPARATION_LIMIT)
        service = self._approval_service()
        prepared = 0
        for candidate in candidates:
            fresh = self.db.get(
                WebsiteContent,
                candidate.id,
                with_for_update=True,
                populate_existing=True,
            )
            if fresh is None or fresh.is_excluded or fresh.extraction_status != "extracted":
                self.db.rollback()
                continue
            review = self.integration_repo.lock_review(candidate.id)
            before = None if review is None else (review.status, review.submitted_content_hash)
            service.sync_extracted_content(content=fresh, website=site, suggest_keywords=False)
            review = self.review_repo.get_approval_by_content_id(fresh.id)
            after = None if review is None else (review.status, review.submitted_content_hash)
            prepared += int(before != after)
            self.db.commit()
        return _result(
            f"Prepared {prepared} content reviews.",
            processed=len(candidates),
            succeeded=prepared,
            skipped=len(candidates) - prepared,
        )

    def _social(self, site: Website, run_id: int) -> dict[str, Any]:
        from app.cli import _build_ai_generation_service

        provider = self._gemini()
        if provider is None:
            raise HandlerError("An active verified Gemini profile is required.")
        self.ai_repo.recover_stale_jobs(stale_minutes=self.settings.ai_job_stale_timeout_minutes)
        service = _build_ai_generation_service(self.db, self.settings)
        native = self.integration_repo.social_job_for_run(site.id, run_id)
        if native is None:
            profiles = self.profile_repo.list_for_website(
                site.id,
                active_only=True,
                generation_only=True,
                automatic_only=True,
            )
            content = self.integration_repo.social_candidate(
                site.id,
                [p.id for p in profiles],
                require_published_at=site.auto_generate_require_published_at,
            )
            if content is None:
                return _result("No newly published, approved blog posts need social drafts.")
            queued = service.enqueue_social_generation(
                content.id,
                GenerateSocialRequest(
                    provider_id=provider.id,
                    context_mode=site.auto_generate_context_mode or "optimized",
                    trigger_type="auto_scan",
                ),
                user_id=None,
                ip_address=None,
                dispatch=False,
                automation_run_id=run_id,
            )
            job_id = queued.id
        else:
            job_id = native.id
            when = ensure_utc(native.next_retry_at)
            if native.status == "deferred" and when is not None and when > datetime.now(UTC):
                raise HandlerError(
                    f"Social draft job #{job_id} is waiting for a retry.",
                    retryable=True,
                    retry_after_seconds=int((when - datetime.now(UTC)).total_seconds()) + 1,
                )
            if native.status in {"queued", "deferred"} and native.ai_provider_id != provider.id:
                raise HandlerError("The queued job uses another provider. Review its AI job.")
        if native is not None and native.status in {
            "completed",
            "partially_completed",
            "failed",
            "cancelled",
        }:
            result = service._to_job_response(native)
        else:
            result = service.execute_job(
                job_id, worker_id=f"automation:{run_id}", automation_run_id=run_id
            )
        if result.status in {"queued", "processing", "deferred"}:
            retry_at = ensure_utc(result.next_retry_at)
            seconds = (
                max(15, int((retry_at - datetime.now(UTC)).total_seconds())) if retry_at else 60
            )
            raise HandlerError(
                f"Social draft job #{job_id} is deferred or still running.",
                retryable=True,
                retry_after_seconds=seconds,
            )
        if result.status not in {"completed", "partially_completed"}:
            raise HandlerError(f"Social draft job #{job_id} failed. See AI Management.")
        summary = result.result_summary or {}
        drafts = len(summary.get("created_draft_ids") or [])
        failed = len(summary.get("profile_errors") or [])
        if drafts:
            self.activity_repo.create(
                user_id=None,
                actor_type="scheduler",
                category="automation",
                action="automation.social_drafts_ready",
                level="info",
                message=f"{drafts} social drafts are ready for review.",
                metadata={"automation_run_id": run_id, "website_id": site.id, "job_id": job_id},
            )
        return _result(
            f"{drafts} social drafts are ready for administrator review.",
            processed=drafts + failed,
            succeeded=drafts,
            failed=failed,
            api_calls=summary.get("api_calls"),
            child_ids=[job_id],
        )

    def _index(self, site: Website, run_id: int) -> dict[str, Any]:
        service = IndexingService(
            db=self.db,
            settings=self.settings,
            health_service=HealthService(settings=self.settings),
        )
        try:
            result = service.run_confirmed_rechecks(site.id, automation_run_id=run_id)
            status = result.pop("worker_status", None)
            retry = result.pop("retry_after_seconds", None)
            if status in {"queued", "processing", "deferred"}:
                raise HandlerError(result["summary"], retryable=True, retry_after_seconds=retry)
            if status == "failed":
                raise HandlerError(result["summary"])
            return result
        finally:
            service.fetcher.close()

    def _report(self, site: Website) -> dict[str, Any]:
        from app.services.daily_activity import build_daily_activity

        summary = build_daily_activity(
            self.db,
            timezone=self.settings.app_timezone,
            website_id=site.id,
        )
        return _result(
            "Daily activity totals collected from saved records.",
            processed=1,
            succeeded=1,
            activity=summary.model_dump(mode="json"),
        )
