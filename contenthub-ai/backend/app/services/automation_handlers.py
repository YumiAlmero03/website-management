from __future__ import annotations

import contextlib
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.config import Settings
from app.core.exceptions import ConflictError, ValidationAppError
from app.models.ai_provider import AiProvider
from app.models.automation import AutomationJob
from app.models.backlink_indexing import IndexingProviderConfiguration
from app.models.base import ensure_utc, utc_now_naive
from app.models.editorial import is_blog_planner_topic, is_website_blog_topic
from app.models.website import Website
from app.models.website_content import WebsiteContent
from app.repositories.activity_log_repo import SQLAlchemyActivityLogRepository
from app.repositories.ai_repo import SQLAlchemyAiRepository
from app.repositories.automation_integration_repo import AutomationIntegrationRepository
from app.repositories.automation_repo import AutomationRepository
from app.repositories.content_repo import SQLAlchemyContentRepository
from app.repositories.editorial_repo import SQLAlchemyEditorialRepository
from app.repositories.keyword_approval_repo import SQLAlchemyKeywordApprovalRepository
from app.repositories.media_repo import SQLAlchemyMediaRepository
from app.repositories.social_profile_repo import SQLAlchemySocialProfileRepository
from app.repositories.website_repo import SQLAlchemyWebsiteRepository
from app.schemas.ai import GenerateSocialRequest
from app.schemas.backlink_indexing import RunBacklinkIndexingRequest
from app.schemas.keyword_approval import AiKeywordRefineRequest
from app.schemas.medium import ManualTaskCreate, MediumResponse
from app.services.ai.exceptions import AiProviderNotConfiguredError
from app.services.ai.function_routing import assigned_provider, is_image_model
from app.services.automation_plan import GLOBAL_KINDS, MEDIUM_KINDS, SOURCE_KINDS
from app.services.backlink_indexing.backlink_bank_sync import (
    sync_backlink_bank_from_publications,
)
from app.services.backlink_indexing.service import BacklinkIndexingManagerService
from app.services.content.keyword_suggester import suggest_keywords_for_content
from app.services.content_approval_service import ContentApprovalService
from app.services.content_source import ContentSourceService
from app.services.editorial.editorial_service import EditorialService
from app.services.indexing_service import IndexingService
from app.services.match_eligibility import match_reference
from app.services.medium_scheduling import MANILA, calendar_period_window, publication_slot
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
    ),
    "index_recheck": HandlerDefinition(
        "Google index rechecks",
        "Inspect previously recorded indexing requests.",
    ),
    "google_submit": HandlerDefinition(
        "Google URL & sitemap submission",
        "Submit unindexed URLs and sitemaps using the website's Search Console settings.",
    ),
    "backlink": HandlerDefinition(
        "Social backlink verification",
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
    ),
    "monthly_plan": HandlerDefinition(
        "Monthly editorial plans",
        "Prepare monthly topic suggestions.",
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
        "Generate drafts for approved editorial topics using AI Management.",
    ),
    "article_seo": HandlerDefinition(
        "Article SEO checks",
        "Validate the saved draft and metadata.",
        _EDITORIAL_PENDING,
    ),
    "article_publish": HandlerDefinition(
        "Scheduled article publishing",
        "Publish due approved articles through connected CMS/Telegraph profiles.",
    ),
    "website_blog_prepare": HandlerDefinition(
        "Weekly website blog generation",
        "Reserve available slots and generate website blog drafts for review.",
    ),
    "website_blog_publish": HandlerDefinition(
        "Scheduled website blog publication",
        "Run due approved website blog jobs through a verified integration.",
    ),
    "planned_keywords_generate": HandlerDefinition(
        "Planned keyword generation",
        "Generate 10 unused planned keywords from active Blog Categories using LocalAI.",
    ),
    "maintenance": HandlerDefinition("System maintenance", "Prune expired automation history."),
    "resource_guardian": HandlerDefinition("Resource Guardian monitoring", "Record host capacity."),
    "daily_report": HandlerDefinition(
        "Daily activity report",
        "Collect the day's recorded activity across all websites.",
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
        "Prepare backlink and random topics for each assigned editorial account.",
    ),
    "manual_task_creation": HandlerDefinition(
        "Manual posting task creation",
        "Prepare source links and posting instructions for Manual accounts.",
    ),
    "backlink_detect": HandlerDefinition(
        "New backlink detection",
        "Synchronize new published backlinks into Website Backlink Bank.",
    ),
    "backlink_verify": HandlerDefinition(
        "Backlink accessibility verification",
        "Inspect HTTP accessibility, robots directives, and backlink presence.",
    ),
    "backlink_live_check": HandlerDefinition(
        "Backlink link existence check",
        "Recheck all saved backlinks to verify the pages and links still exist, and log "
        "Notifications for any missing or removed backlinks.",
    ),
    "backlink_indexnow": HandlerDefinition(
        "Eligible IndexNow submission",
        "Submit new or materially updated verified-host URLs to IndexNow.",
    ),
    "backlink_google_inspect": HandlerDefinition(
        "Google index inspection",
        "Inspect authorized backlinks via the Search Console URL Inspection API.",
    ),
    "backlink_index_recheck": HandlerDefinition(
        "Scheduled backlink index rechecks",
        "Recheck unindexed monitored backlinks within configured monitoring duration.",
    ),
}

LOG_RETENTION_DAYS = 7


def _prune_storage_logs(settings: Settings, cutoff: datetime) -> int:
    root = settings.resolved_storage_root / "logs"
    if not root.is_dir():
        return 0
    active = {
        "app.log",
        "api.log",
        "automation-worker.log",
        "frontend-out.log",
        "frontend-error.log",
        "supervisord.log",
    }
    removed = 0
    for path in root.rglob("*"):
        if not path.is_file() or path.is_symlink() or path.name in active:
            continue
        try:
            if datetime.fromtimestamp(path.stat().st_mtime, UTC) < cutoff.replace(tzinfo=UTC):
                path.unlink()
                removed += 1
        except (OSError, ValueError):
            continue
    return removed

_BACKLINK_INDEXING_JOBS = {
    "backlink_detect",
    "backlink_verify",
    "backlink_indexnow",
    "backlink_google_inspect",
    "backlink_index_recheck",
}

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
                and not is_image_model(provider.selected_model)
                and provider.is_active
                and provider.generation_enabled
                and provider.last_test_status == "connected"
                and not provider.allow_paid_fallback
                and (provider.encrypted_api_key or self.settings.gemini_api_key.strip())
            ),
            None,
        )

    def _writer(self, function: str) -> AiProvider | None:
        try:
            selected = assigned_provider(self.ai_repo, function)
        except AiProviderNotConfiguredError:
            return None
        if selected is None:
            return self._gemini()
        if selected.last_test_status != "connected":
            return None
        return selected

    def readiness(self, kind: str, website_id: int | None) -> dict[str, Any]:
        handler = HANDLER_CATALOG.get(kind)
        if handler is None:
            return {"ready": False, "reason": "This automation handler is unknown."}
        if handler.blocked_reason:
            return {"ready": False, "reason": handler.blocked_reason}
        if kind in GLOBAL_KINDS:
            return {"ready": True, "reason": None}
        site = self.website_repo.get_by_id(website_id) if website_id else None
        if site is None or site.status != "active":
            return {"ready": False, "reason": "Select an active website."}
        if kind == "article_generate" and not self._writer("article_generation"):
            return {
                "ready": False,
                "reason": "Test and enable the provider in AI Management.",
            }
        if kind == "article_publish":
            profiles = [
                profile
                for profile in SQLAlchemyEditorialRepository(self.db).list_profiles(website_id)
                if profile.enabled and profile.connection_status == "connected"
            ]
            if not profiles:
                return {
                    "ready": False,
                    "reason": "Connect and enable a Telegraph or CMS publishing profile first.",
                }
        if kind == "social_drafts":
            if not site.initial_scan_completed:
                return {"ready": False, "reason": "Complete the initial website scan first."}
            if self._writer("social_generation") is None:
                return {"ready": False, "reason": "Test and enable the provider in AI Management."}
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
        if kind in {"index_recheck", "google_submit"} and not (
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
        if kind in SOURCE_KINDS:
            source_type = "sports_schedule" if kind == "sports_schedule_sync" else None
            plan = ContentSourceService(self.db, self.settings).refresh_plan(
                website_id, source_type=source_type
            )
            if not plan["supported_sources"]:
                return {
                    "ready": False,
                    "reason": "Assign an active source supported by a public retrieval adapter.",
                }
        if kind in MEDIUM_KINDS and not self._medium_accounts(kind, website_id):
            return {"ready": False, "reason": "Assign an active medium in the required category."}
        if kind == "backlink_indexnow":
            from sqlalchemy import select

            verified_inow = self.db.scalar(
                select(IndexingProviderConfiguration.id).where(
                    IndexingProviderConfiguration.provider_type == "indexnow",
                    IndexingProviderConfiguration.is_enabled.is_(True),
                    IndexingProviderConfiguration.host_verification_status == "verified",
                )
            )
            if verified_inow is None:
                return {
                    "ready": False,
                    "reason": "Configure and verify an IndexNow host integration first.",
                }
        if kind == "backlink_google_inspect":
            from sqlalchemy import select

            has_gsc = self.db.scalar(
                select(IndexingProviderConfiguration.id).where(
                    IndexingProviderConfiguration.provider_type == "google_search_console",
                    IndexingProviderConfiguration.is_enabled.is_(True),
                    IndexingProviderConfiguration.connection_status == "connected",
                )
            )
            site_has_gsc = bool(
                site.gsc_property_verified_at and (site.gsc_property_url or "").strip()
            )
            if has_gsc is None and not site_has_gsc:
                return {
                    "ready": False,
                    "reason": "Verify a Google Search Console property integration first.",
                }
        if kind == "website_blog_prepare" and not self._writer("website_blog_generation"):
            return {"ready": False, "reason": "Test and enable the provider in AI Management."}
        if kind in {"planned_keywords_generate", "website_blog_prepare"}:
            from app.services.editorial.blog_category_service import BlogCategoryService
            from app.services.editorial.blog_keyword_research import BlogKeywordResearchService

            if not BlogCategoryService(self.db, self.settings).list_active_approved(website_id):
                return {
                    "ready": False,
                    "reason": (
                        "Add or approve at least one active Blog Category under "
                        "Websites > Settings & Brand Profile > Blog Generation."
                    ),
                }
            function = (
                "planned_keyword_generation" if kind == "planned_keywords_generate"
                else "blog_keyword_research"
            )
            try:
                config = BlogKeywordResearchService(self.db, self.settings).config_for(function)
            except AiProviderNotConfiguredError as exc:
                return {"ready": False, "reason": str(exc)}
            if config is None:
                return {
                    "ready": False,
                    "reason": "Configure OpenRouter or LocalAI in AI Management.",
                }
        return {"ready": True, "reason": None}

    def medium_owners(self, kind: str) -> dict[int, list[int]]:
        category = {
            "medium_editorial_plan": "editorial",
            "backlink_prepare": "editorial",
            "random_prepare": "editorial",
            "manual_task_creation": "manual",
        }.get(kind)
        owners: dict[int, list[int]] = {}
        for medium_id, site_id in AutomationRepository(self.db).medium_sites(category):
            owners.setdefault(medium_id, []).append(site_id)
        return owners

    def job_readiness(self, job: AutomationJob) -> dict[str, Any]:
        params = job.parameters or {}
        if job.kind == "weekly_plan" and params.get("weekly_plan_id"):
            # The batch handler verifies the live connections, even for a global scope.
            return {"ready": True, "reason": None}
        if job.kind in SOURCE_KINDS and job.website_id is None:
            service = ContentSourceService(self.db, self.settings)
            if not service.repo.assigned(params["source_id"], params["owner_id"]):
                return {"ready": False, "reason": "The source assignment is no longer active."}
            return self.readiness(job.kind, params["owner_id"])
        if job.kind in MEDIUM_KINDS and job.website_id is None:
            owners = self.medium_owners(job.kind).get(params["medium_id"], [])
            if not set(owners).intersection(params["owner_ids"]):
                return {"ready": False, "reason": "The medium has no remaining active assignments."}
            return self.readiness(job.kind, owners[0])
        return self.readiness(job.kind, job.website_id)

    def preview(self, job: AutomationJob) -> dict[str, Any]:
        handler = HANDLER_CATALOG.get(job.kind)
        return _result(
            "Preview only. No records were changed by the automation action.",
            dry_run=True,
            intended_actions=[handler.description] if handler else [],
            dependency=self.job_readiness(job),
        )

    def execute_job(self, job: AutomationJob) -> dict[str, Any]:
        params = job.parameters or {}
        if job.kind == "weekly_plan" and params.get("weekly_plan_id"):
            from app.services.editorial.weekly_social import run_weekly_batch

            return run_weekly_batch(self, job)
        if job.kind == "daily_report":
            return self._report()
        if job.kind == "resource_guardian":
            from app.repositories.settings_repo import SQLAlchemySettingsRepository

            overrides = SQLAlchemySettingsRepository(self.db).list_all()
            sample = HealthService(settings=self.settings).get_system_resources(
                effective_settings={
                    r.setting_key: r.value_json for r in overrides if not r.is_secret
                }
            )
            return _result(
                f"Resource Guardian reported {sample.guardian_status}.",
                processed=1,
                succeeded=1,
                reasons=sample.guardian_reasons,
            )
        if job.kind == "maintenance":
            cutoff = utc_now_naive() - timedelta(days=LOG_RETENTION_DAYS)
            repo = AutomationRepository(self.db)
            repo.control(lock=True)
            count = repo.prune(cutoff) + repo.prune_logs(cutoff)
            count += _prune_storage_logs(self.settings, cutoff)
            return _result(
                f"Pruned {count} expired history and log records.",
                processed=count,
                succeeded=count,
            )
        if job.kind in MEDIUM_KINDS and params.get("medium_id"):
            medium_id = params["medium_id"]
            owners = self.medium_owners(job.kind).get(medium_id, [])
            actions = (
                ("backlink_prepare", "random_prepare")
                if job.kind == "medium_editorial_plan"
                else (job.kind,)
            )
            results = []
            for action in actions:
                for site_id in owners:
                    if site_id not in params["owner_ids"]:
                        continue
                    site = self.website_repo.get_by_id(site_id)
                    if site is None or site.status != "active":
                        continue
                    result = self._medium_work(action, site, medium_id=medium_id)
                    if result["succeeded"]:
                        results.append({**result, "website_id": site_id})
                        break
            if not results:
                return _result(
                    "No eligible capacity or approved material for this medium.", skipped=1
                )
            if len(actions) == 1:
                return {**results[0], "medium_id": medium_id}
            return _result(
                f"Prepared {len(results)} posting types for medium #{medium_id}.",
                processed=len(actions),
                succeeded=len(results),
                medium_id=medium_id,
                plans=results,
            )
        return self.execute(
            job.kind, job.website_id or params["owner_id"], run_id=job.id,
            due_only=bool(params.get("due_only")),
        )

    def dry_run(self, kind: str, website_id: int) -> dict[str, Any]:
        dependency = self.readiness(kind, website_id)
        handler = HANDLER_CATALOG.get(kind)
        return _result(
            "Preview only. No records were changed by the automation action.",
            dry_run=True,
            intended_actions=[handler.description] if handler else [],
            dependency=dependency,
        )

    def execute(
        self, kind: str, website_id: int, *, run_id: int, due_only: bool = False,
    ) -> dict[str, Any]:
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
            if kind == "google_submit":
                return self._google_submit(site)
            if kind in {"weekly_plan", "monthly_plan"}:
                return self._plan(site, "weekly" if kind == "weekly_plan" else "monthly")
            if kind == "social_publish":
                return self._publish_social(site)
            if kind == "article_generate":
                return self._article_generate(site, run_id)
            if kind == "article_publish":
                return self._article_publish(site, due_only=due_only)
            if kind == "website_blog_prepare":
                return self._website_blog_prepare(site, run_id)
            if kind == "website_blog_publish":
                return self._website_blog_publish(site)
            if kind == "planned_keywords_generate":
                return self._planned_keywords_generate(site, run_id)
            if kind == "daily_report":
                return self._report()
            if kind in SOURCE_KINDS:
                source_type = "sports_schedule" if kind == "sports_schedule_sync" else None
                job = self.db.get(AutomationJob, run_id)
                source_id = (job.parameters or {}).get("source_id") if job else None
                result = ContentSourceService(self.db, self.settings).refresh_for_website(
                    site.id,
                    source_type=source_type,
                    source_ids={source_id} if source_id else None,
                    force=bool(
                        source_id and job and job.website_id is not None and job.trigger == "manual"
                    ),
                    use_localai=True,
                )
                if wait := result.get("retry_after_seconds"):
                    detail = result["sources"][-1].get("message") or result["summary"]
                    raise HandlerError(detail, retryable=True, retry_after_seconds=wait)
                if source_id and result["failed"]:
                    outcomes = result["sources"]
                    detail = outcomes[0].get("message") if outcomes else None
                    raise HandlerError(detail or "Source unavailable or already refreshing.")
                return result
            if kind in MEDIUM_KINDS:
                return self._medium_work(kind, site)
            if kind == "backlink_live_check":
                return self._backlink_live_check(site)
            if kind in _BACKLINK_INDEXING_JOBS:
                return self._backlink_indexing_work(kind, site)
        except ConflictError as exc:
            raise HandlerError(
                "An existing worker still owns this resource.", retryable=True
            ) from exc
        except ValidationAppError as exc:
            raise HandlerError("The service rejected an invalid or ineligible target.") from exc
        raise HandlerError("This handler is unavailable.")

    def _medium_accounts(self, kind: str, website_id: int) -> list[MediumResponse]:
        category = {
            "medium_editorial_plan": "editorial",
            "backlink_prepare": "editorial",
            "random_prepare": "editorial",
            "manual_task_creation": "manual",
        }.get(kind)
        return MediumService(self.db).list_mediums(
            category=category,
            website_id=website_id,
            is_active=True,
        )

    def _medium_work(
        self, kind: str, site: Website, *, medium_id: int | None = None
    ) -> dict[str, Any]:
        accounts = self._medium_accounts(kind, site.id)
        if medium_id is not None:
            accounts = [account for account in accounts if account.id == medium_id]
        mediums = MediumService(self.db)
        if kind == "medium_targets":
            return _result(
                f"Calculated allocations for {len(accounts)} medium accounts.",
                processed=len(accounts),
                succeeded=len(accounts),
                allocations=[
                    mediums.posting_targets(
                        account.id, website_id=None if medium_id else site.id
                    ).model_dump(
                        mode="json",
                    )
                    for account in accounts
                ],
            )
        editorial_repo = SQLAlchemyEditorialRepository(self.db)
        succeeded = 0
        skipped = 0
        prepared_total = 0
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
            for account in accounts:
                post_type = "backlink_post" if kind == "backlink_prepare" else "random_post"
                frequency = getattr(account, f"{post_type}_frequency")
                if getattr(account, f"{post_type}_count") == 0:
                    skipped += 1
                    continue
                start, following = calendar_period_window(
                    now.astimezone(MANILA).date(),
                    frequency or "weekly",
                )
                end = following - timedelta(seconds=1)
                try:
                    if kind == "manual_task_creation":
                        prepared = self._prepare_manual_tasks(
                            account,
                            site.id,
                            start,
                            end,
                            editorial,
                            editorial_repo,
                            mediums,
                        )
                    else:
                        if AutomationRepository(self.db).has_plan(
                            site.id, start, end, frequency, account.id, post_type
                        ):
                            skipped += 1
                            continue
                        plan = editorial.generate_plan(
                            site.id,
                            plan_type=frequency if frequency in {"weekly", "monthly"} else "custom",
                            starts_at=start.replace(tzinfo=UTC),
                            ends_at=end.replace(tzinfo=UTC),
                            article_count=None if frequency else 1,
                            user_id=None,
                            medium_id=account.id,
                            post_type=post_type,
                        )
                        prepared = len(plan["topics"])
                except (ConflictError, ValidationAppError):
                    self.db.rollback()
                    skipped += 1
                else:
                    prepared_total += prepared
                    succeeded += int(prepared > 0)
                    skipped += int(prepared == 0)
        finally:
            fetcher.close()
        return _result(
            f"Prepared {prepared_total} items for administrator review or manual action.",
            processed=succeeded + skipped,
            succeeded=succeeded,
            skipped=skipped,
            prepared=prepared_total,
        )

    def _prepare_manual_tasks(
        self,
        medium: MediumResponse,
        website_id: int,
        start: datetime,
        end: datetime,
        planner: EditorialService,
        editorial: SQLAlchemyEditorialRepository,
        mediums: MediumService,
    ) -> int:
        slots = planner.medium_plan_slots(
            medium,
            "random_post",
            start,
            end,
            limit=100 if medium.random_post_frequency else 1,
        )
        if not slots:
            return 0
        sources = {source.id: source for source in editorial.medium_sources(website_id, medium.id)}
        sports = next((s for s in sources.values() if s.source_type == "sports_schedule"), None)
        occupied = planner.planner_occupied_times(start, end) | set(
            planner.planned_medium_times(medium.id, "random_post", start, end)
        )
        preferred = planner.get_settings(website_id)["publication_times"]
        prepared = 0
        for day, offset in slots:
            scheduled = publication_slot(
                day,
                offset,
                max(start, utc_now_naive()),
                end,
                preferred,
                allow_later_same_day=True,
                occupied=occupied,
            )
            if scheduled is None:
                continue
            candidates = editorial.available_source_items(
                list(sources),
                medium.id,
                utc_now_naive() - timedelta(days=7),
                publication_at=scheduled,
            )
            item = next(
                (
                    item
                    for item in candidates
                    if not mediums.repo.reservation_by_key(medium.id, f"manual:reference:{item.id}")
                ),
                None,
            )
            source = sources[item.source_id] if item else sports
            if source is None:
                continue
            reference = None
            if source.source_type == "sports_schedule":
                reference = match_reference(item) if item else {"source_id": source.id}
            key = (
                f"manual:reference:{item.id}"
                if item
                else f"manual:awaiting:{source.id}:{scheduled.isoformat()}"
            )
            instructions = [source.instructions or "Review the original source before posting."]
            if medium.ai_instructions:
                instructions.append(f"AI instructions: {medium.ai_instructions}")
            if account_instructions := (source.platform_instructions or {}).get(
                medium.platform_key,
            ):
                instructions.append(account_instructions)
            try:
                mediums.create_manual_task(
                    medium.id,
                    ManualTaskCreate(
                        website_id=website_id,
                        post_type="random_post",
                        scheduled_at=scheduled.replace(tzinfo=UTC),
                        idempotency_key=key,
                        caption=(
                            f"Discussion: {item.title}\n\nSource: {item.source_url}"
                            if item
                            else "Awaiting Source Update"
                        ),
                        target_url=item.source_url if item else None,
                        instructions="\n".join(instructions)[:8000],
                    ),
                    allow_existing=False,
                    planned_slot_offset=offset,
                    match_reference=reference,
                )
            except ConflictError as exc:
                if exc.code not in {"MEDIUM_POSTING_LIMIT", "MEDIUM_POSTING_SLOT_EXISTS"}:
                    raise
                continue
            occupied.add(scheduled)
            prepared += 1
        return prepared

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
        local_provider = assigned_provider(self.ai_repo, "keyword_refinement") or next(
            (
                provider
                for provider in self.ai_repo.list_providers()
                if provider.provider_type in {"openrouter", "localai"}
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

        provider = self._writer("social_generation")
        if provider is None:
            raise HandlerError("Test and enable the selected configuration in AI Management.")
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

    def _google_submit(self, site: Website) -> dict[str, Any]:
        service = IndexingService(
            db=self.db,
            settings=self.settings,
            health_service=HealthService(settings=self.settings),
        )
        try:
            result = service.submit_website_to_google(site.id, trigger="automation")
            if result["status"] == "deferred":
                raise HandlerError(result["message"], retryable=True, retry_after_seconds=300)
            if result["status"] == "quota_exceeded":
                raise HandlerError(
                    result["message"],
                    retryable=True,
                    retry_after_seconds=3600,
                )
            if result["status"] == "failed":
                raise HandlerError(result["message"])
            return _result(
                result["message"],
                processed=result["urls_targeted"] + len(result["sitemap_urls"]),
                succeeded=result["urls_submitted"] + result["sitemaps_submitted"],
                skipped=result["urls_skipped"],
                failed=result["urls_failed"] + result["sitemaps_failed"],
                api_calls=None,
            )
        finally:
            service.fetcher.close()

    def _article_generate(self, site: Website, run_id: int) -> dict[str, Any]:
        from app.cli import _build_ai_generation_service, _build_article_publishing_service
        from app.services.ai.generation_service import AiGenerationService

        provider = self._writer("article_generation")
        if provider is None:
            raise HandlerError("Test and enable the selected configuration in AI Management.")
        editorial_repo = SQLAlchemyEditorialRepository(self.db)
        fetcher = SafeHttpFetcher(settings=self.settings)
        mediums = MediumService(self.db)
        try:
            ai_service = _build_ai_generation_service(self.db, self.settings)
            pub_service = _build_article_publishing_service(self.db, self.settings)
            editorial = EditorialService(
                settings=self.settings,
                website_repo=self.website_repo,
                content_repo=SQLAlchemyContentRepository(self.db),
                keyword_repo=self.review_repo,
                editorial_repo=editorial_repo,
                fetcher=fetcher,
                medium_service=mediums,
                ai_repo=self.ai_repo,
                ai_generation_service=ai_service,
                article_publishing_service=pub_service,
            )
            topics = editorial_repo.list_topics(site.id, status="approved", limit=20)
            processed = 0
            succeeded = 0
            skipped = 0
            failed = 0
            for topic in topics:
                if is_website_blog_topic(topic):
                    continue
                writer = (
                    self._writer("website_blog_generation") if is_blog_planner_topic(topic)
                    else provider
                )
                if writer is None:
                    raise HandlerError("Test the website blog provider in AI Management.")
                article = editorial.create_article(site.id, topic.id, user_id=None)
                if AiGenerationService._article_has_body(article):
                    continue
                processed += 1
                profile = (
                    editorial_repo.get_profile_for_medium(topic.medium_id)
                    if getattr(topic, "medium_id", None)
                    else None
                )
                auto_pub = bool(
                    profile is not None
                    and profile.website_id == site.id
                    and profile.platform == "telegraph"
                    and profile.enabled
                    and profile.connection_status == "connected"
                    and getattr(profile, "auto_publish_enabled", False)
                )
                try:
                    queued = ai_service.enqueue_article_generation(
                        site.id,
                        article.id,
                        provider_id=writer.id,
                        user_id=None,
                        ip_address=None,
                        dispatch=False,
                        trigger_type="automation",
                        auto_approve=auto_pub,
                        auto_publish_profile_id=profile.id if auto_pub and profile else None,
                        scheduled_publish_at=topic.target_publish_at,
                        allow_localai_fallback=False,
                        automation_run_id=run_id,
                    )
                    done = ai_service.execute_job(
                        queued.id,
                        worker_id=f"automation:{run_id}",
                        automation_run_id=run_id,
                    )
                except (ConflictError, ValidationAppError, AiProviderNotConfiguredError):
                    skipped += 1
                    continue
                if done.status == "completed":
                    succeeded += 1
                elif done.status == "deferred":
                    skipped += 1
                else:
                    failed += 1
            return _result(
                f"Generated {succeeded} editorial draft(s) for {site.name}.",
                processed=processed,
                succeeded=succeeded,
                skipped=skipped,
                failed=failed,
                api_calls=succeeded,
            )
        finally:
            fetcher.close()

    def _website_blog_prepare(self, site: Website, run_id: int) -> dict[str, Any]:
        from app.cli import _build_ai_generation_service
        from app.repositories.blog_generation_repo import SQLAlchemyBlogGenerationRepository
        from app.services.editorial.weekly_blog_service import WeeklyBlogService, monday_for

        job = self.db.get(AutomationJob, run_id)
        if job is None:
            raise HandlerError("The weekly blog preparation job is unavailable.")
        parameters = job.parameters or {}
        ai = _build_ai_generation_service(self.db, self.settings)
        fetcher = SafeHttpFetcher(settings=self.settings)
        editorial = EditorialService(
            settings=self.settings,
            website_repo=self.website_repo,
            content_repo=SQLAlchemyContentRepository(self.db),
            keyword_repo=self.review_repo,
            editorial_repo=SQLAlchemyEditorialRepository(self.db),
            fetcher=fetcher,
            ai_repo=self.ai_repo,
            ai_generation_service=ai,
        )
        try:
            service = WeeklyBlogService(
                SQLAlchemyBlogGenerationRepository(self.db),
                editorial,
                ai,
            )
            if parameters.get("week_start"):
                monday = date.fromisoformat(parameters["week_start"])
            else:
                run_day = ensure_utc(job.created_at).astimezone(MANILA).date()
                if run_day.weekday() != 0:
                    run_day += timedelta(days=7)
                monday = monday_for(run_day)
            week = service.generate_week(
                site.id,
                monday,
                user_id=parameters.get("user_id"),
                automation_run_id=run_id,
            )
            if service.ready_for_retry:
                raise HandlerError(
                    "One or more drafts are waiting for generation capacity.",
                    retryable=True,
                    retry_after_seconds=service.retry_after_seconds,
                )
            return _result(
                f"Prepared {week.planned_article_count} planned website blogs.",
                processed=len(week.articles),
                succeeded=week.pending_approval_count,
                failed=sum(article.status == "needs_review" for article in week.articles),
                shortage_count=week.shortage_count,
                week_start=monday.isoformat(),
                shortage_reasons=week.shortage_reasons[:10],
                rejected_candidates=week.rejected_candidates[:20],
                inventory_warning=week.inventory_warning,
            )
        finally:
            fetcher.close()

    def _website_blog_publish(self, site: Website) -> dict[str, Any]:
        from app.cli import _build_article_publishing_service

        service = _build_article_publishing_service(self.db, self.settings)
        jobs = service.run_due_website_blog_jobs(site.id, limit=10)
        published = sum(job.status == "completed" for job in jobs)
        return _result(
            f"Published {published} approved website blogs.",
            processed=len(jobs),
            succeeded=published,
            failed=sum(job.status in {"failed", "verification_required"} for job in jobs),
            api_calls=None,
        )

    def _planned_keywords_generate(self, site: Website, run_id: int) -> dict[str, Any]:
        from app.services.editorial.blog_keyword_research import BlogKeywordResearchService

        job = self.db.get(AutomationJob, run_id)
        params = job.parameters if job and isinstance(job.parameters, dict) else {}
        raw_count = params.get("count", 10)
        try:
            count = max(1, min(int(raw_count), 30))
        except (TypeError, ValueError):
            count = 10
        res = BlogKeywordResearchService(self.db, self.settings).generate_planned_keywords(
            site.id,
            count=count,
            user_id=params.get("user_id"),
        )
        return _result(
            res.message,
            processed=len(res.added) + res.rejected_count,
            succeeded=len(res.added),
            skipped=res.rejected_count,
            failed=0,
            api_calls=0,
            added_keywords=res.added,
            rejected_count=res.rejected_count,
            planned_total=len(res.planned_keywords),
            categories_used=res.categories_used,
            inventory_warning=res.inventory_warning,
        )

    def _plan(self, site: Website, period: str) -> dict[str, Any]:
        start, following = calendar_period_window(datetime.now(MANILA).date(), period)
        end = following - timedelta(seconds=1)
        if AutomationRepository(self.db).has_plan(site.id, start, end, period):
            return _result(
                "An editorial plan already exists for this period.", skipped=1, processed=1
            )
        fetcher = SafeHttpFetcher(settings=self.settings)
        try:
            editorial = EditorialService(
                settings=self.settings,
                website_repo=self.website_repo,
                content_repo=SQLAlchemyContentRepository(self.db),
                keyword_repo=self.review_repo,
                editorial_repo=SQLAlchemyEditorialRepository(self.db),
                fetcher=fetcher,
                medium_service=MediumService(self.db),
            )
            plan = editorial.generate_plan(
                site.id,
                plan_type=period,
                starts_at=start.replace(tzinfo=UTC),
                ends_at=end.replace(tzinfo=UTC),
                article_count=None,
                user_id=None,
            )
            count = len(plan["topics"])
            return _result(f"Prepared {count} editorial topics.", processed=count, succeeded=count)
        except ValidationAppError as exc:
            return _result(exc.detail, skipped=1)
        finally:
            fetcher.close()

    def _publish_social(self, site: Website) -> dict[str, Any]:
        from app.cli import _build_publishing_service

        service = _build_publishing_service(self.db, self.settings)
        ids = AutomationRepository(self.db).social_due(site.id, utc_now_naive())
        jobs = [
            service.execute_job(
                job_id, worker_id="automation-social", automation_website_id=site.id
            )
            for job_id in ids
        ]
        published = sum(job.status == "published" for job in jobs)
        return _result(
            f"Published {published} of {len(jobs)} due social posts.",
            processed=len(jobs),
            succeeded=published,
            api_calls=None,
            failed=sum(job.status in {"failed", "verification_required"} for job in jobs),
        )

    def _article_publish(self, site: Website, *, due_only: bool = False) -> dict[str, Any]:
        from app.cli import _build_article_publishing_service

        editorial_repo = SQLAlchemyEditorialRepository(self.db)
        pub_service = _build_article_publishing_service(self.db, self.settings)
        queued_now = 0
        if not due_only:
            # Periodic reconciliation can involve provider requests and a full draft scan.
            pub_service.sync_wordpress_com_publications(website_id=site.id)
            articles = editorial_repo.list_articles(site.id, limit=50)
            for article in articles:
                if article.status != "approved" or not (article.body_html or "").strip():
                    continue
                topic = (
                    editorial_repo.get_topic(site.id, article.topic_id)
                    if getattr(article, "topic_id", None)
                    else None
                )
                medium_id = getattr(topic, "medium_id", None) if topic else None
                if not medium_id:
                    continue
                profile = editorial_repo.get_profile_for_medium(medium_id)
                if (
                    profile is None
                    or profile.platform != "telegraph"
                    or not profile.enabled
                    or profile.connection_status != "connected"
                    or not bool(getattr(profile, "auto_publish_enabled", False))
                ):
                    continue
                if editorial_repo.has_active_publication_job(article.id, profile.id):
                    continue
                if any(
                    row.profile_id == profile.id and row.status == "published"
                    for row in editorial_repo.list_publication_records(article.id)
                ):
                    continue
                scheduled_at = topic.target_publish_at or utc_now_naive()
                with contextlib.suppress(ConflictError, ValidationAppError):
                    pub_service.enqueue_publication(
                        site.id,
                        article.id,
                        profile.id,
                        requested_status="publish",
                        available_at=scheduled_at,
                        dispatch=False,
                    )
                    queued_now += 1
        jobs = [
            pub_service.execute_job(row.id)
            for row in editorial_repo.list_due_publication_jobs(limit=10, website_id=site.id)
        ]
        succeeded = sum(1 for job in jobs if job.status == "completed")
        failed = sum(1 for job in jobs if job.status in {"failed", "verification_required"})
        return _result(
            f"Published {succeeded} due article(s) for {site.name} ({queued_now} newly queued).",
            processed=len(jobs),
            succeeded=succeeded,
            skipped=0,
            failed=failed,
            api_calls=len(jobs),
        )

    def _report(self) -> dict[str, Any]:
        from app.services.daily_activity import build_daily_activity

        summary = build_daily_activity(
            self.db,
            timezone=self.settings.app_timezone,
        )
        return _result(
            "Daily activity totals collected from saved records.",
            processed=1,
            succeeded=1,
            activity=summary.model_dump(mode="json"),
        )

    def _backlink_live_check(self, site: Website) -> dict[str, Any]:
        from app.services.notification_service import NotificationService

        service = NotificationService(db=self.db, settings=self.settings)
        summary = service.check_backlinks_for_website(
            site.id,
            sync_first=True,
            max_records=200,
        )
        return _result(
            f"Checked {summary.checked} backlink(s) for {site.name}: "
            f"{summary.verified} live, {summary.missing} missing/broken "
            f"({summary.notifications_opened} new alert(s), "
            f"{summary.notifications_resolved} resolved).",
            processed=summary.checked,
            succeeded=summary.checked,
            failed=0,
            api_calls=summary.checked,
            checked=summary.checked,
            verified=summary.verified,
            missing=summary.missing,
            removed=summary.removed,
            not_found=summary.not_found,
            inaccessible=summary.inaccessible,
            notifications_opened=summary.notifications_opened,
            notifications_resolved=summary.notifications_resolved,
        )

    def _backlink_indexing_work(self, kind: str, site: Website) -> dict[str, Any]:
        if kind == "backlink_detect":
            synced = sync_backlink_bank_from_publications(self.db, website_id=site.id)
            return _result(
                f"Synchronized {synced['created']} new and {synced['updated']} updated "
                f"backlink record(s) for {site.name}.",
                processed=synced["created"] + synced["updated"],
                succeeded=synced["created"] + synced["updated"],
                **synced,
            )

        fetcher = SafeHttpFetcher(settings=self.settings)
        try:
            service = BacklinkIndexingManagerService(
                db=self.db,
                settings=self.settings,
                health_service=HealthService(settings=self.settings),
                fetcher=fetcher,
            )
            general = service.get_general_settings()
            if not general.auto_processing_enabled:
                return _result(
                    "Automatic backlink indexing processing is disabled in Settings.",
                    skip_reason="Enable automatic backlink processing in Settings.",
                    processed=0,
                    succeeded=0,
                    skipped=0,
                )
            req = RunBacklinkIndexingRequest(website_id=site.id)
            mode_kwargs: dict[str, Any] = {
                "backlink_verify": {
                    "only_unverified": True,
                    "filters_override": {"mode": "verify_only"},
                },
                "backlink_indexnow": {
                    "only_indexnow_eligible": True,
                    "filters_override": {"mode": "indexnow_only"},
                },
                "backlink_google_inspect": {
                    "only_google_authorized": True,
                    "filters_override": {"mode": "google_only"},
                },
                "backlink_index_recheck": {
                    "due_rechecks_only": True,
                    "filters_override": {"mode": "full"},
                },
            }[kind]
            job = service.start_run(
                req,
                trigger="automation",
                execute_inline=True,
                **mode_kwargs,
            )
            if job.status == "deferred":
                raise HandlerError(
                    job.deferred_reason or "Backlink indexing deferred.",
                    retryable=True,
                    retry_after_seconds=300,
                )
            return _result(
                f"{HANDLER_CATALOG[kind].label} processed {job.processed_count} backlink(s).",
                processed=job.processed_count,
                succeeded=max(
                    job.verified_count,
                    job.google_indexed_count,
                    job.indexnow_accepted_count,
                ),
                skipped=job.skipped_count,
                failed=job.failed_count,
                api_calls=job.processed_count,
                job_id=job.id,
            )
        finally:
            fetcher.close()
