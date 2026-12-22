from __future__ import annotations

import argparse
import contextlib
import getpass
import os
import sys
from collections.abc import Callable
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.core.exceptions import AppError
from app.core.logging import configure_logging, get_logger
from app.core.rate_limit import SlidingWindowRateLimiter
from app.database import check_database_connection, get_session_factory
from app.repositories.activity_log_repo import SQLAlchemyActivityLogRepository
from app.repositories.ai_repo import SQLAlchemyAiRepository
from app.repositories.category_repo import SQLAlchemyWebsiteCategoryRepository
from app.repositories.content_repo import SQLAlchemyContentRepository
from app.repositories.editorial_repo import SQLAlchemyEditorialRepository
from app.repositories.keyword_approval_repo import SQLAlchemyKeywordApprovalRepository
from app.repositories.media_repo import SQLAlchemyMediaRepository
from app.repositories.publishing_repo import SQLAlchemyPublishingRepository
from app.repositories.scan_log_repo import SQLAlchemyScanLogRepository
from app.repositories.session_repo import SQLAlchemySessionRepository
from app.repositories.settings_repo import SQLAlchemySettingsRepository
from app.repositories.social_post_repo import SQLAlchemySocialPostRepository
from app.repositories.social_profile_repo import SQLAlchemySocialProfileRepository
from app.repositories.user_repo import SQLAlchemyUserRepository
from app.repositories.website_repo import SQLAlchemyWebsiteRepository
from app.repositories.website_source_repo import SQLAlchemyWebsiteSourceConfigRepository
from app.services.ai.gemini import GeminiSdkProvider
from app.services.ai.generation_service import AiGenerationService
from app.services.auth_service import AuthService
from app.services.backlink_indexing.service import BacklinkIndexingManagerService
from app.services.content_approval_service import ContentApprovalService
from app.services.editorial.article_publishing_service import ArticlePublishingService
from app.services.indexing_service import IndexingService
from app.services.monitoring.cron import CronOutcome, track_run
from app.services.monitoring.health_service import HealthService
from app.services.publishers.registry import PublisherAdapterRegistry
from app.services.publishing_service import PublishingService
from app.services.scan_executor import ScanExecutorService
from app.services.scanner.security import SafeHttpFetcher
from app.services.settings_service import SettingsService
from app.services.social_image_generation_service import SocialImageGenerationService
from app.services.social_post_service import SocialPostService

logger = get_logger("cli")


def _safe_mysql_error_label(exc: SQLAlchemyError) -> str:
    """Return a credential-safe MySQL error summary (exception class + numeric code)."""
    orig = getattr(exc, "orig", None)
    args = getattr(orig, "args", ()) if orig is not None else ()
    code = args[0] if args and isinstance(args[0], int) else None
    if code is not None:
        return f"{type(exc).__name__} #{code}"
    return type(exc).__name__


def _build_ai_generation_service(db: Session, settings: Settings) -> AiGenerationService:
    activity_repo = SQLAlchemyActivityLogRepository(db)
    settings_repo = SQLAlchemySettingsRepository(db)
    ai_repo = SQLAlchemyAiRepository(db)
    media_repo = SQLAlchemyMediaRepository(db)
    return AiGenerationService(
        settings=settings,
        ai_repo=ai_repo,
        website_repo=SQLAlchemyWebsiteRepository(db),
        category_repo=SQLAlchemyWebsiteCategoryRepository(db),
        content_repo=SQLAlchemyContentRepository(db),
        social_profile_repo=SQLAlchemySocialProfileRepository(db),
        social_post_repo=SQLAlchemySocialPostRepository(db),
        activity_repo=activity_repo,
        health_service=HealthService(settings=settings),
        settings_service=SettingsService(
            settings=settings,
            settings_repo=settings_repo,
            activity_repo=activity_repo,
        ),
        provider_client=GeminiSdkProvider(),
        keyword_approval_repo=SQLAlchemyKeywordApprovalRepository(db),
        editorial_repo=SQLAlchemyEditorialRepository(db),
        image_generation_service=SocialImageGenerationService(
            settings=settings,
            ai_repo=ai_repo,
            media_repo=media_repo,
            provider_client=GeminiSdkProvider(),
        ),
    )


def _build_article_publishing_service(db: Session, settings: Settings) -> ArticlePublishingService:
    from app.services.mediums import MediumService

    def queue_blog_inspection(website_id: int, content_id: int) -> None:
        fetcher = SafeHttpFetcher(settings=settings)
        try:
            IndexingService(
                db=db, settings=settings, health_service=HealthService(settings=settings),
                fetcher=fetcher,
            ).queue_published_blog_inspection(website_id, content_id)
        finally:
            fetcher.close()

    return ArticlePublishingService(
        settings=settings,
        website_repo=SQLAlchemyWebsiteRepository(db),
        editorial_repo=SQLAlchemyEditorialRepository(db),
        medium_service=MediumService(db),
        website_blog_ai=lambda: _build_ai_generation_service(db, settings),
        inspect_published_blog=queue_blog_inspection,
        media_repo=SQLAlchemyMediaRepository(db),
    )


def _build_scan_executor(db: Session, settings: Settings) -> ScanExecutorService:
    activity_repo = SQLAlchemyActivityLogRepository(db)
    settings_repo = SQLAlchemySettingsRepository(db)
    website_repo = SQLAlchemyWebsiteRepository(db)
    content_repo = SQLAlchemyContentRepository(db)
    media_repo = SQLAlchemyMediaRepository(db)
    ai_repo = SQLAlchemyAiRepository(db)
    ai_gen_service = _build_ai_generation_service(db, settings)
    approval_service = ContentApprovalService(
        settings=settings,
        keyword_approval_repo=SQLAlchemyKeywordApprovalRepository(db),
        content_repo=content_repo,
        website_repo=website_repo,
        media_repo=media_repo,
        activity_repo=activity_repo,
        ai_repo=ai_repo,
        provider_client=GeminiSdkProvider(),
        ai_generation_service=ai_gen_service,
    )
    return ScanExecutorService(
        settings=settings,
        website_repo=website_repo,
        source_config_repo=SQLAlchemyWebsiteSourceConfigRepository(db),
        content_repo=content_repo,
        scan_log_repo=SQLAlchemyScanLogRepository(db),
        media_repo=media_repo,
        activity_repo=activity_repo,
        health_service=HealthService(settings=settings),
        settings_service=SettingsService(
            settings=settings,
            settings_repo=settings_repo,
            activity_repo=activity_repo,
        ),
        fetcher=SafeHttpFetcher(settings=settings),
        ai_generation_service=ai_gen_service,
        approval_service=approval_service,
        indexing_service=IndexingService(
            db=db,
            settings=settings,
            health_service=HealthService(settings=settings),
            fetcher=SafeHttpFetcher(settings=settings),
        ),
    )


def _build_publishing_service(db: Session, settings: Settings) -> PublishingService:
    activity_repo = SQLAlchemyActivityLogRepository(db)
    settings_repo = SQLAlchemySettingsRepository(db)
    website_repo = SQLAlchemyWebsiteRepository(db)
    content_repo = SQLAlchemyContentRepository(db)
    media_repo = SQLAlchemyMediaRepository(db)
    pub_repo = SQLAlchemyPublishingRepository(db)
    profile_repo = SQLAlchemySocialProfileRepository(db)
    post_repo = SQLAlchemySocialPostRepository(db)
    kw_repo = SQLAlchemyKeywordApprovalRepository(db)
    post_svc = SocialPostService(
        settings=settings,
        social_post_repo=post_repo,
        social_profile_repo=profile_repo,
        website_repo=website_repo,
        content_repo=content_repo,
        media_repo=media_repo,
        activity_repo=activity_repo,
        publishing_repo=pub_repo,
        keyword_approval_repo=kw_repo,
    )
    return PublishingService(
        settings=settings,
        publishing_repo=pub_repo,
        social_post_repo=post_repo,
        social_profile_repo=profile_repo,
        website_repo=website_repo,
        content_repo=content_repo,
        media_repo=media_repo,
        activity_repo=activity_repo,
        health_service=HealthService(settings=settings),
        settings_service=SettingsService(
            settings=settings,
            settings_repo=settings_repo,
            activity_repo=activity_repo,
        ),
        adapter_registry=PublisherAdapterRegistry(settings=settings),
        social_post_service=post_svc,
        keyword_approval_repo=kw_repo,
        ai_repo=SQLAlchemyAiRepository(db),
        fetcher=SafeHttpFetcher(settings=settings),
    )


def run_check_db(settings: Settings | None = None) -> int:
    cfg = settings or get_settings()
    diag = check_database_connection(settings=cfg)

    print(f"Database target : {diag.user}@{diag.host}:{diag.port}/{diag.database_name}")
    print(
        f"Connection pool : size={diag.pool_size}, "
        f"max_overflow={diag.max_overflow}, recycle={diag.pool_recycle}s"
    )
    if diag.uses_root_user:
        print(
            "WARNING         : DB_USER is 'root'. "
            "Use a dedicated least-privilege MySQL user in runtime."
        )

    if not diag.connected:
        print(f"Status          : UNAVAILABLE ({diag.error})")
        return 1

    print("Status          : CONNECTED")
    print(f"Server version  : {diag.server_version}")
    print(f"Character set   : {diag.character_set}")
    print(f"InnoDB enabled  : {diag.innodb_available}")
    print(f"Latency         : {diag.latency_ms} ms")

    if diag.character_set and diag.character_set.lower() != "utf8mb4":
        print("WARNING         : Database character set is not utf8mb4.")
    if diag.innodb_available is False:
        print("WARNING         : InnoDB storage engine is not reported as available.")
    return 0


def run_init_admin(
    *,
    email: str | None,
    display_name: str | None,
    password_env: str | None,
    auth_service: AuthService | None = None,
    input_fn: Callable[[str], str] = input,
    secret_input_fn: Callable[[str], str] = getpass.getpass,
) -> int:
    """Create the single administrator account interactively without any default password."""
    resolved_email = (email or input_fn("Administrator email: ")).strip()
    resolved_name = (display_name or input_fn("Administrator display name: ")).strip()

    if password_env:
        password = os.environ.get(password_env, "")
        if not password:
            print(
                f"Error: Environment variable '{password_env}' is empty or not set.",
                file=sys.stderr,
            )
            return 1
    else:
        password = secret_input_fn(
            "Administrator password (min 12 chars, upper/lower/digit/symbol): "
        )
        confirm = secret_input_fn("Confirm administrator password: ")
        if password != confirm:
            print("Error: Passwords do not match.", file=sys.stderr)
            return 1

    if auth_service is not None:
        try:
            user = auth_service.initialize_admin(
                email=resolved_email,
                display_name=resolved_name,
                password=password,
            )
        except AppError as exc:
            print(f"Error: {exc.detail}", file=sys.stderr)
            return 1
        print(f"Administrator created: {user.email} (id={user.id})")
        return 0

    settings = get_settings()
    db = get_session_factory()()
    try:
        service = AuthService(
            settings=settings,
            user_repo=SQLAlchemyUserRepository(db),
            session_repo=SQLAlchemySessionRepository(db),
            activity_repo=SQLAlchemyActivityLogRepository(db),
            rate_limiter=SlidingWindowRateLimiter(),
        )
        user = service.initialize_admin(
            email=resolved_email,
            display_name=resolved_name,
            password=password,
        )
        print(f"Administrator created: {user.email} (id={user.id})")
        return 0
    except AppError as exc:
        print(f"Error: {exc.detail}", file=sys.stderr)
        return 1
    except SQLAlchemyError as exc:
        print(
            f"Database error ({type(exc).__name__}): "
            "verify MySQL connectivity and run `alembic upgrade head` first.",
            file=sys.stderr,
        )
        return 1
    finally:
        db.close()


def run_single_scan(
    *,
    scan_id: int,
    executor: ScanExecutorService | None = None,
) -> int:
    if executor is not None:
        result = executor.execute_scan(scan_id)
        print(
            f"Scan #{result.id}: status={result.status}, new={result.new_articles}, "
            f"updated={result.updated_articles}, failed={result.failed_articles}"
        )
        return 0 if result.status in {"completed", "partially_completed", "incomplete"} else 1

    settings = get_settings()
    db = get_session_factory()()
    try:
        service = _build_scan_executor(db, settings)
        result = service.execute_scan(scan_id)
        print(
            f"Scan #{result.id}: status={result.status}, new={result.new_articles}, "
            f"updated={result.updated_articles}, unchanged={result.unchanged_articles}, "
            f"failed={result.failed_articles}"
        )
        return 0 if result.status in {"completed", "partially_completed", "incomplete"} else 1
    except (AppError, SQLAlchemyError) as exc:
        print(f"Scan execution error: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()


def run_due_scans(
    *,
    executor: ScanExecutorService | None = None,
    outcome: CronOutcome | None = None,
) -> int:
    """Cron entrypoint: acquires a MySQL advisory lock and runs due website scans sequentially."""
    outcome = outcome or CronOutcome()
    if executor is not None:
        summary = executor.run_due_scheduled_scans()
        print(
            f"Due scans summary: guardian={summary.guardian_status}, "
            f"paused={summary.paused_by_resource_guardian}, due={summary.due_websites_found}, "
            f"executed={summary.scans_executed}, succeeded={summary.scans_succeeded}, "
            f"failed={summary.scans_failed}"
        )
        return 0

    settings = get_settings()
    db = get_session_factory()()
    lock_name = "contenthub_due_scans_lock"
    lock_acquired = False
    try:
        got = db.execute(text("SELECT GET_LOCK(:name, 0)"), {"name": lock_name}).scalar()
        if got is None:
            outcome.set("failed", "MySQL could not acquire the scheduler lock. Check MySQL.")
            return 1
        if got != 1:
            outcome.set("skipped", "Another run already holds the scheduler lock.")
            print("Another scheduled scan process already holds the MySQL advisory lock; exiting.")
            return 0
        lock_acquired = True

        service = _build_scan_executor(db, settings)
        summary = service.run_due_scheduled_scans()
        if summary.scans_failed:
            outcome.set(
                "failed", f"{summary.scans_failed} scan(s) failed. See website scan history."
            )
        elif summary.paused_by_resource_guardian:
            outcome.set("deferred", "Resource Guardian paused scheduled scans.")
        else:
            outcome.set("succeeded", f"{summary.scans_executed} scan(s) executed.")
        print(
            f"Due scans summary: guardian={summary.guardian_status}, "
            f"paused={summary.paused_by_resource_guardian}, "
            f"stale_recovered={summary.stale_recovered}, "
            f"due={summary.due_websites_found}, executed={summary.scans_executed}, "
            f"succeeded={summary.scans_succeeded}, failed={summary.scans_failed}, "
            f"skipped_locked={summary.skipped_locked}"
        )
        return 0
    except SQLAlchemyError as exc:
        outcome.set("failed", f"MySQL operation failed ({type(exc).__name__}). Check MySQL.")
        print(f"Scheduled scan DB error ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1
    finally:
        if lock_acquired:
            with contextlib.suppress(SQLAlchemyError):
                db.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": lock_name})
        db.close()


def run_single_ai_job(
    *,
    job_id: int,
    service: AiGenerationService | None = None,
) -> int:
    if service is not None:
        result = service.execute_job(job_id)
        print(
            f"AI Job #{result.id}: status={result.status}, "
            f"attempts={result.attempt_count}, error={result.error_message or 'none'}"
        )
        return 0 if result.status in {"completed", "partially_completed", "deferred"} else 1

    settings = get_settings()
    db = get_session_factory()()
    try:
        gen_service = _build_ai_generation_service(db, settings)
        result = gen_service.execute_job(job_id)
        print(
            f"AI Job #{result.id}: status={result.status}, "
            f"attempts={result.attempt_count}, error={result.error_message or 'none'}"
        )
        return 0 if result.status in {"completed", "partially_completed", "deferred"} else 1
    except (AppError, SQLAlchemyError) as exc:
        print(f"AI job execution error: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()


def run_pending_ai_jobs(
    *,
    limit: int = 10,
    service: AiGenerationService | None = None,
    outcome: CronOutcome | None = None,
) -> int:
    outcome = outcome or CronOutcome()
    if service is not None:
        results = service.run_pending_jobs(limit=limit)
        print(f"Processed {len(results)} pending/deferred AI generation job(s).")
        return 0

    settings = get_settings()
    db = get_session_factory()()
    lock_name = "contenthub_ai_jobs_lock"
    lock_acquired = False
    try:
        got = db.execute(text("SELECT GET_LOCK(:name, 0)"), {"name": lock_name}).scalar()
        if got is None:
            outcome.set("failed", "MySQL could not acquire the scheduler lock. Check MySQL.")
            return 1
        if got != 1:
            outcome.set("skipped", "Another run already holds the scheduler lock.")
            print("Another AI worker already holds the MySQL advisory lock; exiting.")
            return 0
        lock_acquired = True
        gen_service = _build_ai_generation_service(db, settings)
        results = gen_service.run_pending_jobs(limit=limit)
        failed = sum(
            job.status in {"failed", "partially_completed", "verification_required"}
            for job in results
        )
        deferred = sum(job.status == "deferred" for job in results)
        if failed:
            outcome.set("failed", f"{failed} job(s) need attention. See AI Management.")
        elif deferred:
            outcome.set("deferred", f"{deferred} job(s) deferred. See AI Management.")
        else:
            outcome.set("succeeded", f"{len(results)} job(s) processed.")
        print(f"Processed {len(results)} pending/deferred AI generation job(s).")
        return 0
    except SQLAlchemyError as exc:
        outcome.set("failed", f"MySQL operation failed ({type(exc).__name__}). Check MySQL.")
        print(f"AI job worker DB error ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1
    finally:
        if lock_acquired:
            with contextlib.suppress(SQLAlchemyError):
                db.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": lock_name})
        db.close()


def run_single_publish_job(
    *,
    job_id: int,
    service: PublishingService | None = None,
) -> int:
    if service is not None:
        result = service.execute_job(job_id)
        print(
            f"Publish Job #{result.id}: status={result.status}, "
            f"attempts={result.attempt_count}, error={result.error_message or 'none'}"
        )
        return 0 if result.status in {"published", "deferred"} else 1

    settings = get_settings()
    db = get_session_factory()()
    try:
        pub_service = _build_publishing_service(db, settings)
        result = pub_service.execute_job(job_id)
        print(
            f"Publish Job #{result.id}: status={result.status}, "
            f"attempts={result.attempt_count}, error={result.error_message or 'none'}"
        )
        return 0 if result.status in {"published", "deferred"} else 1
    except (AppError, SQLAlchemyError) as exc:
        print(f"Publishing job execution error: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()


def run_due_publishes(
    *,
    limit: int = 10,
    service: PublishingService | None = None,
    outcome: CronOutcome | None = None,
) -> int:
    outcome = outcome or CronOutcome()
    if service is not None:
        results = service.run_due_jobs(limit=limit)
        print(f"Processed {len(results)} due publishing job(s).")
        return 0

    settings = get_settings()
    db = get_session_factory()()
    lock_name = "contenthub_publishing_jobs_lock"
    lock_acquired = False
    try:
        got = db.execute(text("SELECT GET_LOCK(:name, 0)"), {"name": lock_name}).scalar()
        if got is None:
            outcome.set("failed", "MySQL could not acquire the scheduler lock. Check MySQL.")
            return 1
        if got != 1:
            outcome.set("skipped", "Another run already holds the scheduler lock.")
            print("Another publishing worker already holds the MySQL advisory lock; exiting.")
            return 0
        lock_acquired = True
        pub_service = _build_publishing_service(db, settings)
        results = pub_service.run_due_jobs(limit=limit)
        failed = sum(
            job.status in {"failed", "partially_completed", "verification_required"}
            for job in results
        )
        deferred = sum(job.status == "deferred" for job in results)
        if failed:
            outcome.set("failed", f"{failed} job(s) need attention. See the publishing calendar.")
        elif deferred:
            outcome.set("deferred", f"{deferred} job(s) deferred. See the publishing calendar.")
        else:
            outcome.set("succeeded", f"{len(results)} job(s) processed.")
        print(f"Processed {len(results)} due publishing job(s).")
        return 0
    except SQLAlchemyError as exc:
        outcome.set("failed", f"MySQL operation failed ({type(exc).__name__}). Check MySQL.")
        print(f"Publishing worker DB error ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1
    finally:
        if lock_acquired:
            with contextlib.suppress(SQLAlchemyError):
                db.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": lock_name})
        db.close()


def run_due_article_publishes(
    *,
    limit: int = 10,
    platform: str | None = None,
    outcome: CronOutcome | None = None,
) -> int:
    outcome = outcome or CronOutcome()
    settings = get_settings()
    db = get_session_factory()()
    lock_name = "contenthub_article_publishing_lock"
    lock_acquired = False
    try:
        got = db.execute(text("SELECT GET_LOCK(:name, 0)"), {"name": lock_name}).scalar()
        if got is None:
            outcome.set("failed", "MySQL could not acquire the article scheduler lock.")
            return 1
        if got != 1:
            outcome.set("skipped", "Another article publisher already holds the MySQL lock.")
            return 0
        lock_acquired = True
        art_service = _build_article_publishing_service(db, settings)
        results = art_service.run_due_jobs(limit=limit, platform=platform)
        failed = sum(
            job.status in {"failed", "verification_required"}
            for job in results
        )
        if failed:
            outcome.set("failed", f"{failed} article publication job(s) need attention.")
        else:
            outcome.set("succeeded", f"{len(results)} due article publication job(s) processed.")
        print(f"Processed {len(results)} due article publication job(s).")
        return 0
    except SQLAlchemyError as exc:
        outcome.set("failed", f"MySQL operation failed ({type(exc).__name__}). Check MySQL.")
        print(f"Article publishing DB error ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1
    finally:
        if lock_acquired:
            with contextlib.suppress(SQLAlchemyError):
                db.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": lock_name})
        db.close()


def run_single_article_publication_job(*, job_id: int) -> int:
    settings = get_settings()
    db = get_session_factory()()
    try:
        service = _build_article_publishing_service(db, settings)
        job = service.execute_job(job_id)
        print(
            f"Article publication job #{job.id}: status={job.status}, "
            f"attempts={job.attempts}, error={job.error_message or 'none'}"
        )
        return 0 if job.status in {"completed", "verification_required"} else 1
    except (AppError, SQLAlchemyError) as exc:
        print(f"Article publication worker error: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()


def run_indexing_job(*, job_id: int) -> int:
    settings = get_settings()
    db = get_session_factory()()
    try:
        service = IndexingService(
            db=db,
            settings=settings,
            health_service=HealthService(settings=settings),
        )
        job = service.execute_job(job_id)
        print(
            f"Indexing Job #{job.id}: status={job.status}, "
            f"processed={job.processed_count}/{job.requested_count}, "
            f"indexed={job.indexed_count}, ready={job.ready_count}, "
            f"skipped={job.skipped_count}, failed={job.failed_count}"
        )
        return 0 if job.status in {"completed", "deferred"} else 1
    except (AppError, SQLAlchemyError) as exc:
        print(f"Indexing job execution error: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()


def run_backlink_indexing_job(*, job_id: int) -> int:
    settings = get_settings()
    db = get_session_factory()()
    try:
        service = BacklinkIndexingManagerService(
            db=db,
            settings=settings,
            health_service=HealthService(settings=settings),
        )
        job = service.execute_job(job_id)
        print(
            f"Backlink Indexing Job #{job.id}: status={job.status}, "
            f"processed={job.processed_count}/{job.requested_count}, "
            f"verified={job.verified_count}, indexed={job.google_indexed_count}, "
            f"indexnow={job.indexnow_accepted_count}, 2index={job.twoindex_accepted_count}, "
            f"failed={job.failed_count}"
        )
        return 0 if job.status in {"completed", "deferred"} else 1
    except (AppError, SQLAlchemyError) as exc:
        print(f"Backlink indexing job execution error: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()


def run_daily_indexing(
    *,
    service: IndexingService | None = None,
    outcome: CronOutcome | None = None,
) -> int:
    outcome = outcome or CronOutcome()
    if service is not None:
        summary = service.run_daily_indexing(execute_inline=True)
        print(
            f"Daily indexing summary: state={summary['state']}, "
            f"processed={summary['processed']}/{summary['total']}, "
            f"indexed={summary['indexed']}, ready={summary['ready']}, "
            f"skipped={summary['skipped']}, failed={summary['failed']}"
        )
        return 0

    settings = get_settings()
    db = get_session_factory()()
    lock_name = "contenthub_daily_indexing_lock"
    lock_acquired = False
    try:
        got = db.execute(text("SELECT GET_LOCK(:name, 0)"), {"name": lock_name}).scalar()
        if got is None:
            outcome.set("failed", "MySQL could not acquire the scheduler lock. Check MySQL.")
            return 1
        if got != 1:
            outcome.set("skipped", "Another run already holds the scheduler lock.")
            print("Another indexing worker already holds the MySQL advisory lock; exiting.")
            return 0
        lock_acquired = True
        idx_service = IndexingService(
            db=db,
            settings=settings,
            health_service=HealthService(settings=settings),
        )
        summary = idx_service.run_daily_indexing(execute_inline=True)
        if summary["state"] == "failed" or summary["failed"]:
            outcome.set(
                "failed", f"Indexing reported {summary['failed']} failed URL(s). See SEO settings."
            )
        elif summary["state"] == "deferred":
            outcome.set("deferred", "Indexing deferred. See SEO settings for job details.")
        else:
            outcome.set("succeeded", f"{summary['processed']} URL(s) processed.")
        print(
            f"Daily indexing summary: state={summary['state']}, "
            f"processed={summary['processed']}/{summary['total']}, "
            f"indexed={summary['indexed']}, ready={summary['ready']}, "
            f"skipped={summary['skipped']}, failed={summary['failed']}"
        )
        return 0
    except AppError as exc:
        outcome.set("failed", "Indexing could not start. Check the indexing server log.")
        print(f"Daily indexing skipped: {exc.detail}")
        return 0
    except SQLAlchemyError as exc:
        outcome.set("failed", f"MySQL operation failed ({type(exc).__name__}). Check MySQL.")
        print(f"Daily indexing DB error ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1
    finally:
        if lock_acquired:
            with contextlib.suppress(SQLAlchemyError):
                db.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": lock_name})
        db.close()


def run_scheduled_google_submissions(
    *,
    service: IndexingService | None = None,
    outcome: CronOutcome | None = None,
    force: bool = False,
    summary_out: dict[str, Any] | None = None,
) -> int:
    """Run per-website daily Google URL & sitemap submissions under MySQL advisory lock."""
    outcome = outcome or CronOutcome()
    if service is not None:
        summary = service.run_scheduled_google_submissions(force=force)
        if summary_out is not None:
            summary_out.update(summary)
        logger.info(
            "Scheduled Google submissions finished (injected service): "
            "evaluated=%s ran=%s skipped=%s urls=%s sitemaps=%s failed=%s",
            summary.get("evaluated", 0),
            summary["ran"],
            summary.get("skipped", 0),
            summary["total_urls_submitted"],
            summary["total_sitemaps_submitted"],
            summary["failed"],
            extra={"structured_extra": {"force": force, **summary}},
        )
        print(
            f"Scheduled Google submissions: ran={summary['ran']}, "
            f"urls={summary['total_urls_submitted']}, "
            f"sitemaps={summary['total_sitemaps_submitted']}, failed={summary['failed']}"
        )
        return 0

    settings = get_settings()
    db = get_session_factory()()
    lock_name = "contenthub_google_submission_lock"
    lock_acquired = False
    try:
        got = db.execute(text("SELECT GET_LOCK(:name, 0)"), {"name": lock_name}).scalar()
        if got is None:
            outcome.set("failed", "MySQL could not acquire the submission lock. Check MySQL.")
            logger.error("Google submission advisory lock returned NULL (lock=%s)", lock_name)
            return 1
        if got != 1:
            outcome.set("skipped", "Another Google submission run holds the advisory lock.")
            logger.info("Google submission skipped: lock '%s' already held", lock_name)
            print("Another Google submission worker holds the MySQL advisory lock; exiting.")
            return 0
        lock_acquired = True
        idx_service = IndexingService(
            db=db,
            settings=settings,
            health_service=HealthService(settings=settings),
        )
        summary = idx_service.run_scheduled_google_submissions(force=force)
        if summary_out is not None:
            summary_out.update(summary)
        if summary["failed"]:
            failure_notes = [
                f"site #{entry.get('website_id')}: {entry.get('message') or entry.get('status')}"
                for entry in summary.get("websites", [])
                if entry.get("status") in {"failed", "quota_exceeded"}
            ]
            reason_suffix = f" ({'; '.join(failure_notes[:3])})" if failure_notes else ""
            outcome.set(
                "failed",
                f"{summary['failed']} website Google submission run(s) reported errors."
                f"{reason_suffix}",
            )
            logger.warning(
                "Scheduled Google submissions finished with errors: %s",
                outcome.detail,
                extra={
                    "structured_extra": {
                        "force": force,
                        "evaluated": summary["evaluated"],
                        "ran": summary["ran"],
                        "skipped": summary["skipped"],
                        "failed": summary["failed"],
                        "urls_submitted": summary["total_urls_submitted"],
                        "sitemaps_submitted": summary["total_sitemaps_submitted"],
                    }
                },
            )
        elif summary["evaluated"] == 0:
            outcome.set(
                "succeeded",
                "Checked daily schedules: no active websites have Daily Auto-Submit enabled.",
            )
        elif summary["ran"] == 0:
            outcome.set(
                "succeeded",
                f"Checked {summary['evaluated']} scheduled site(s); "
                f"none due right now ({summary['skipped']} skipped).",
            )
        else:
            outcome.set(
                "succeeded",
                f"Submitted {summary['total_urls_submitted']} URL(s) and "
                f"{summary['total_sitemaps_submitted']} sitemap(s) across "
                f"{summary['ran']} site(s) ({summary['skipped']} skipped).",
            )
            logger.info(
                "Scheduled Google submissions completed: %s",
                outcome.detail,
                extra={
                    "structured_extra": {
                        "force": force,
                        "evaluated": summary["evaluated"],
                        "ran": summary["ran"],
                        "skipped": summary["skipped"],
                        "urls_submitted": summary["total_urls_submitted"],
                        "sitemaps_submitted": summary["total_sitemaps_submitted"],
                    }
                },
            )
        print(
            f"Scheduled Google submissions: ran={summary['ran']}, "
            f"urls={summary['total_urls_submitted']}, "
            f"sitemaps={summary['total_sitemaps_submitted']}, failed={summary['failed']}"
        )
        return 0
    except SQLAlchemyError as exc:
        err_label = _safe_mysql_error_label(exc)
        outcome.set("failed", f"MySQL operation failed ({err_label}). Check MySQL.")
        logger.error(
            "Google submission DB error (%s): %s",
            err_label,
            exc,
            extra={"structured_extra": {"error_type": err_label, "force": force}},
        )
        print(f"Google submission DB error ({err_label}): {exc}", file=sys.stderr)
        return 1
    finally:
        if lock_acquired:
            with contextlib.suppress(SQLAlchemyError):
                db.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": lock_name})
        db.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli",
        description="ContentHub AI administration & scanner CLI",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser(
        "check-db",
        help="Verify MySQL connectivity, version, InnoDB, and utf8mb4.",
    )

    init_parser = subparsers.add_parser(
        "init-admin",
        help="Initialize the single administrator account (no default credentials).",
    )
    init_parser.add_argument("--email", help="Administrator email address.")
    init_parser.add_argument("--name", dest="display_name", help="Administrator display name.")
    init_parser.add_argument(
        "--password-env",
        help="Optional environment variable name holding the password.",
    )

    run_scan_parser = subparsers.add_parser(
        "run-scan",
        help="Claim and execute a single pending website scan by ID.",
    )
    run_scan_parser.add_argument("--scan-id", type=int, required=True, help="WebsiteScanLog ID.")

    subparsers.add_parser(
        "run-due-scans",
        help="Run due scheduled website scans sequentially under a MySQL advisory lock.",
    )

    run_ai_parser = subparsers.add_parser(
        "run-ai-job",
        help="Claim and execute a single queued or deferred AI generation job by ID.",
    )
    run_ai_parser.add_argument("--job-id", type=int, required=True, help="AiGenerationJob ID.")

    run_pending_ai = subparsers.add_parser(
        "run-pending-ai-jobs",
        help="Process queued and retryable deferred AI generation jobs under MySQL advisory lock.",
    )
    run_pending_ai.add_argument("--limit", type=int, default=10, help="Max jobs per pass.")

    run_pub_parser = subparsers.add_parser(
        "run-publish-job",
        help="Claim and execute a single queued publishing job by ID.",
    )
    run_pub_parser.add_argument("--job-id", type=int, required=True, help="PublishingJob ID.")

    run_article_pub_parser = subparsers.add_parser(
        "run-article-publication-job",
        help="Claim and execute a single approved-article publication job by ID.",
    )
    run_article_pub_parser.add_argument(
        "--job-id", type=int, required=True, help="ArticlePublicationJob ID."
    )

    run_due_pub = subparsers.add_parser(
        "run-due-publishes",
        help="Process due scheduled/queued publishing jobs under a MySQL advisory lock.",
    )
    run_due_pub.add_argument("--limit", type=int, default=10, help="Max jobs per pass.")
    run_due_art = subparsers.add_parser(
        "run-due-article-publishes",
        help="Process due queued article/Telegraph publishing jobs under a MySQL advisory lock.",
    )
    run_due_art.add_argument("--limit", type=int, default=10, help="Max jobs per pass.")
    run_due_art.add_argument("--platform", default=None, help="Optional platform filter.")
    run_indexing = subparsers.add_parser(
        "run-indexing-job",
        help="Execute a single persistent Google indexing job.",
    )
    run_indexing.add_argument("--job-id", type=int, required=True, help="IndexingJob ID.")
    run_bl_indexing = subparsers.add_parser(
        "run-backlink-indexing-job",
        help="Execute a single persistent backlink indexing job.",
    )
    run_bl_indexing.add_argument(
        "--job-id", type=int, required=True, help="BacklinkIndexingJob ID."
    )
    subparsers.add_parser(
        "run-daily-indexing",
        help="Run daily Google indexing batch across all active websites under an advisory lock.",
    )
    run_google_sub = subparsers.add_parser(
        "run-google-submissions",
        help="Run daily Google URL + sitemap submissions per website under an advisory lock.",
    )
    run_google_sub.add_argument(
        "--force",
        action="store_true",
        help="Submit immediately for all enabled verified websites regardless of scheduled minute.",
    )
    tasks_parser = subparsers.add_parser(
        "tasks",
        help="List, add, update, or sync shared admin/assistant/system tasks in MySQL.",
    )
    tasks_sub = tasks_parser.add_subparsers(dest="tasks_action", required=True)
    tasks_list = tasks_sub.add_parser("list", help="List tasks.")
    tasks_list.add_argument("--no-sync", action="store_true", help="Skip live system sync.")
    tasks_list.add_argument(
        "--status", choices=["pending", "done"], default=None, help="Filter by status."
    )
    tasks_add = tasks_sub.add_parser("add", help="Add a task to the shared tasks table.")
    tasks_add.add_argument("--title", required=True, help="Task title.")
    tasks_add.add_argument("--description", default=None, help="Optional description.")
    tasks_add.add_argument("--notes", default=None, help="Optional shared notes.")
    tasks_add.add_argument(
        "--priority", choices=["high", "normal", "low"], default="normal", help="Priority."
    )
    tasks_add.add_argument(
        "--category",
        choices=["editorial", "error", "publishing", "backlinks", "maintenance", "general"],
        default="general",
        help="Category.",
    )
    tasks_add.add_argument(
        "--source", choices=["assistant", "manual"], default="assistant", help="Task source."
    )
    tasks_add.add_argument("--website-id", type=int, default=None, help="Optional website ID.")
    tasks_add.add_argument("--action-url", default=None, help="Optional internal /route link.")
    tasks_add.add_argument("--actor", default="assistant", help="Created-by label.")
    tasks_upd = tasks_sub.add_parser("update", help="Update an existing task by ID.")
    tasks_upd.add_argument("task_id", type=int, help="Task ID.")
    tasks_upd.add_argument("--title", default=None, help="Updated title.")
    tasks_upd.add_argument("--description", default=None, help="Updated description.")
    tasks_upd.add_argument("--notes", default=None, help="Updated notes.")
    tasks_upd.add_argument(
        "--status", choices=["pending", "done"], default=None, help="Updated status."
    )
    tasks_upd.add_argument(
        "--priority", choices=["high", "normal", "low"], default=None, help="Updated priority."
    )
    tasks_upd.add_argument(
        "--category",
        choices=["editorial", "error", "publishing", "backlinks", "maintenance", "general"],
        default=None,
        help="Updated category.",
    )
    tasks_upd.add_argument("--action-url", default=None, help="Updated internal /route link.")
    tasks_upd.add_argument("--actor", default="assistant", help="Updated-by label.")
    tasks_sub.add_parser("sync", help="Run live system checks and sync tasks.")
    return parser


def run_tasks_command(args: argparse.Namespace) -> int:
    from app.schemas.admin_task import AdminTaskCreateRequest, AdminTaskUpdateRequest
    from app.services.admin_task_service import AdminTaskService

    cfg = get_settings()
    session_factory = get_session_factory()
    with session_factory() as db:
        service = AdminTaskService(db=db, timezone_name=cfg.app_timezone)
        try:
            if args.tasks_action == "sync":
                res = service.sync_system_tasks()
                print(
                    f"Synced system tasks: created={res.created}, "
                    f"updated={res.updated}, resolved={res.resolved}, pending={res.pending_count}"
                )
                return 0
            if args.tasks_action == "list":
                res = service.list_tasks(sync=not args.no_sync)
                sections = (
                    [("PENDING", res.pending)]
                    if args.status == "pending"
                    else [("DONE", res.done)]
                    if args.status == "done"
                    else [("PENDING", res.pending), ("DONE", res.done)]
                )
                for heading, items in sections:
                    print(f"=== {heading} ({len(items)}) ===")
                    for item in items:
                        print(
                            f"  #{item.id} [{item.priority}/{item.source}/{item.category}] "
                            f"{item.title}"
                        )
                        if item.notes:
                            print(f"     notes: {item.notes}")
                return 0
            if args.tasks_action == "add":
                created = service.create_task(
                    AdminTaskCreateRequest(
                        title=args.title,
                        description=args.description,
                        notes=args.notes,
                        priority=args.priority,
                        category=args.category,
                        source=args.source,
                        website_id=args.website_id,
                        action_url=args.action_url,
                        created_by_label=args.actor,
                    ),
                    actor_label=args.actor,
                )
                print(f"Created task #{created.id}: {created.title}")
                return 0
            if args.tasks_action == "update":
                patch: dict[str, Any] = {"updated_by_label": args.actor}
                for key in (
                    "title",
                    "description",
                    "notes",
                    "status",
                    "priority",
                    "category",
                    "action_url",
                ):
                    val = getattr(args, key, None)
                    if val is not None:
                        patch[key] = val
                updated = service.update_task(
                    args.task_id,
                    AdminTaskUpdateRequest(**patch),
                    actor_label=args.actor,
                )
                print(f"Updated task #{updated.id} [{updated.status}]: {updated.title}")
                return 0
        except AppError as exc:
            print(f"Error: {exc.detail}", file=sys.stderr)
            return 1
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = get_settings()
    configure_logging(
        debug=cfg.app_debug,
        log_file=cfg.resolved_storage_root / "logs" / "app.log" if cfg.app_env != "test" else None,
    )

    if args.command == "check-db":
        return run_check_db()
    if args.command == "init-admin":
        return run_init_admin(
            email=args.email,
            display_name=args.display_name,
            password_env=args.password_env,
        )
    if args.command == "run-scan":
        return run_single_scan(scan_id=args.scan_id)
    legacy_tasks = {
        "run-due-scans": "scans",
        "run-due-publishes": "publishing",
        "run-due-article-publishes": "publishing",
        "run-daily-indexing": "indexing",
        "run-google-submissions": "google-submissions",
    }
    if args.command in legacy_tasks and get_settings().automation_managed_schedules:

        def managed(outcome: CronOutcome) -> int:
            outcome.set("skipped", "Scheduled work is controlled by the Automation Engine.")
            print(outcome.detail)
            return 0

        return track_run(get_settings(), legacy_tasks[args.command], managed)

    if args.command == "run-due-scans":
        return track_run(
            get_settings(),
            "scans",
            lambda outcome: run_due_scans(outcome=outcome),
        )
    if args.command == "run-ai-job":
        return run_single_ai_job(job_id=args.job_id)
    if args.command == "run-pending-ai-jobs":
        return track_run(
            get_settings(),
            "ai",
            lambda outcome: run_pending_ai_jobs(limit=args.limit, outcome=outcome),
        )
    if args.command == "run-publish-job":
        return run_single_publish_job(job_id=args.job_id)
    if args.command == "run-article-publication-job":
        return run_single_article_publication_job(job_id=args.job_id)
    if args.command == "run-due-article-publishes":
        return run_due_article_publishes(limit=args.limit, platform=args.platform)
    if args.command == "run-due-publishes":
        return track_run(
            get_settings(),
            "publishing",
            lambda outcome: run_due_publishes(limit=args.limit, outcome=outcome),
        )
    if args.command == "run-indexing-job":
        return run_indexing_job(job_id=args.job_id)
    if args.command == "run-backlink-indexing-job":
        return run_backlink_indexing_job(job_id=args.job_id)
    if args.command == "run-daily-indexing":
        return track_run(
            get_settings(),
            "indexing",
            lambda outcome: run_daily_indexing(outcome=outcome),
        )
    if args.command == "run-google-submissions":
        return track_run(
            get_settings(),
            "google-submissions",
            lambda outcome: run_scheduled_google_submissions(
                outcome=outcome,
                force=bool(args.force),
            ),
        )
    if args.command == "tasks":
        return run_tasks_command(args)

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
