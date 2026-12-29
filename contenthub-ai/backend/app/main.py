from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pymysql.constants import ER
from sqlalchemy.exc import DataError, IntegrityError, SQLAlchemyError

from app.cli import (
    run_daily_indexing,
    run_due_article_publishes,
    run_scheduled_google_submissions,
)
from app.config import Settings, get_settings
from app.core.exceptions import AppError
from app.core.logging import configure_logging, get_logger
from app.database import reset_engine
from app.routers import (
    ai,
    auth,
    automation,
    backlink_indexing,
    blog_generation,
    categories,
    content_approvals,
    content_sources,
    contents,
    cron,
    dashboard,
    editorial,
    health,
    indexing,
    logs,
    media,
    mediums,
    notifications,
    publishing,
    scans,
    seo,
    social_integrations,
    social_posts,
    social_profiles,
    tasks,
    websites,
    wordpress_com,
)
from app.routers import settings as settings_router
from app.services.monitoring.cron import (
    CronOutcome,
    record_completed_run,
    should_record_periodic_heartbeat,
    track_run,
)

logger = get_logger("main")


async def _daily_indexing_scheduler_loop(app: FastAPI, cfg: Settings) -> None:
    """Trigger daily indexing at the configured local time (default 11:00 AM Asia/Manila)."""
    tz = ZoneInfo(cfg.app_timezone)
    last_triggered_date: str | None = None
    logger.info(
        "Daily indexing scheduler loop started (schedule=%02d:%02d %s)",
        cfg.indexing_daily_run_hour,
        cfg.indexing_daily_run_minute,
        cfg.app_timezone,
    )
    while True:
        try:
            app.state.indexing_scheduler_check = datetime.now(UTC)
            now_local = datetime.now(tz)
            today_key = now_local.strftime("%Y-%m-%d")
            if (
                now_local.hour == cfg.indexing_daily_run_hour
                and now_local.minute == cfg.indexing_daily_run_minute
                and last_triggered_date != today_key
            ):
                last_triggered_date = today_key
                logger.info(
                    "Running scheduled daily indexing at %02d:%02d (%s)",
                    cfg.indexing_daily_run_hour,
                    cfg.indexing_daily_run_minute,
                    cfg.app_timezone,
                )
                app.state.indexing_scheduler_running = True
                try:
                    await asyncio.to_thread(
                        track_run,
                        cfg,
                        "indexing-scheduler",
                        lambda outcome: run_daily_indexing(outcome=outcome),
                    )
                finally:
                    app.state.indexing_scheduler_running = False
        except Exception as exc:  # pragma: no cover - defensive background loop guard
            logger.warning(
                "Daily indexing scheduler check failed (%s): %s",
                type(exc).__name__,
                exc,
            )
        await asyncio.sleep(30)


async def _deferred_ai_jobs_loop(app: FastAPI, cfg: Settings) -> None:
    """Pick up queued/deferred AI generation jobs once their retry time arrives."""
    from sqlalchemy import text

    from app.cli import _build_ai_generation_service
    from app.database import get_session_factory
    from app.repositories.ai_repo import SQLAlchemyAiRepository

    def _run_due() -> int:
        with get_session_factory()() as db:
            ai_repo = SQLAlchemyAiRepository(db)
            due = ai_repo.list_due_jobs(
                limit=1, manual_only=cfg.automation_managed_schedules
            )
            if not due:
                return 0
            got = db.execute(
                text("SELECT GET_LOCK(:name, 0)"),
                {"name": "contenthub_ai_jobs_lock"},
            ).scalar()
            if got != 1:
                return 0
            try:
                svc = _build_ai_generation_service(db, cfg)
                results = svc.run_pending_jobs(limit=3)
                return len(results)
            finally:
                with contextlib.suppress(SQLAlchemyError):
                    db.execute(
                        text("SELECT RELEASE_LOCK(:name)"),
                        {"name": "contenthub_ai_jobs_lock"},
                    )

    logger.info("Deferred AI generation job loop started (poll=5s)")
    while True:
        try:
            await asyncio.to_thread(_run_due)
        except Exception as exc:  # pragma: no cover - defensive background loop guard
            logger.warning("Deferred AI jobs check failed (%s): %s", type(exc).__name__, exc)
        await asyncio.sleep(5)


async def _telegraph_auto_publish_loop(app: FastAPI, cfg: Settings) -> None:
    """Publish due scheduled Telegraph article jobs automatically under MySQL lock."""
    interval = max(5, int(cfg.telegraph_auto_publish_poll_seconds))
    logger.info("Telegraph auto-publish loop started (poll=%ds)", interval)
    while True:
        try:
            app.state.telegraph_auto_publish_check = datetime.now(UTC)
            await asyncio.to_thread(
                run_due_article_publishes,
                limit=10,
                platform="telegraph",
            )
        except Exception as exc:  # pragma: no cover - defensive background loop guard
            logger.warning(
                "Telegraph auto-publish check failed (%s): %s",
                type(exc).__name__,
                exc,
            )
        await asyncio.sleep(interval)


async def _wordpress_com_sync_loop(app: FastAPI, cfg: Settings) -> None:
    """Submit approved posts for native scheduling and reconcile their remote status."""
    interval = max(15, int(cfg.wordpress_com_sync_poll_seconds))
    logger.info("WordPress.com publication sync loop started (poll=%ds)", interval)
    while True:
        try:
            app.state.wordpress_com_sync_check = datetime.now(UTC)
            await asyncio.to_thread(
                run_due_article_publishes,
                limit=10,
                platform="wordpress_com",
            )
        except Exception as exc:  # pragma: no cover - defensive background loop guard
            logger.warning(
                "WordPress.com publication sync failed (%s): %s",
                type(exc).__name__,
                exc,
            )
        await asyncio.sleep(interval)


async def _google_submission_scheduler_loop(app: FastAPI, cfg: Settings) -> None:
    """Evaluate per-website daily Google URL + sitemap submission schedules."""
    interval = max(15, int(cfg.google_submission_scheduler_poll_seconds))
    logger.info(
        "Google submission scheduler loop started (poll=%ds, timezone=%s)",
        interval,
        cfg.app_timezone,
    )
    while True:
        try:
            app.state.google_submission_scheduler_check = datetime.now(UTC)
            started_at = datetime.now(UTC)
            outcome = CronOutcome()
            summary: dict[str, int] = {}
            app.state.google_submission_scheduler_running = True
            try:
                await asyncio.to_thread(
                    run_scheduled_google_submissions,
                    outcome=outcome,
                    summary_out=summary,
                )
            finally:
                app.state.google_submission_scheduler_running = False
            has_activity = bool(
                summary.get("ran") or summary.get("failed") or outcome.status == "failed"
            )
            record_heartbeat = False
            heartbeat_reason = "recent"
            if not has_activity and outcome.status == "succeeded":
                record_heartbeat, heartbeat_reason = await asyncio.to_thread(
                    should_record_periodic_heartbeat,
                    cfg,
                    "google-submissions",
                    now=started_at,
                )
            if has_activity or record_heartbeat:
                logger.info(
                    "Persisting google-submissions cron run "
                    "(reason=%s, status=%s, ran=%s, failed=%s)",
                    "activity" if has_activity else heartbeat_reason,
                    outcome.status,
                    summary.get("ran", 0),
                    summary.get("failed", 0),
                    extra={
                        "structured_extra": {
                            "task": "google-submissions",
                            "reason": "activity" if has_activity else heartbeat_reason,
                            "status": outcome.status,
                            "evaluated": summary.get("evaluated", 0),
                            "ran": summary.get("ran", 0),
                            "skipped": summary.get("skipped", 0),
                            "failed": summary.get("failed", 0),
                            "detail": outcome.detail,
                        }
                    },
                )
                await asyncio.to_thread(
                    record_completed_run,
                    cfg,
                    "google-submissions",
                    started_at,
                    outcome,
                )
        except Exception as exc:  # pragma: no cover - defensive background loop guard
            logger.warning(
                "Google submission scheduler check failed (%s): %s",
                type(exc).__name__,
                exc,
            )
        await asyncio.sleep(interval)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    cfg = _app.state.settings
    log_file = (
        cfg.resolved_storage_root / "logs" / "app.log" if cfg.app_env != "test" else None
    )
    configure_logging(debug=cfg.app_debug, log_file=log_file)
    logger.info("ContentHub AI backend starting (env=%s, version=%s)", cfg.app_env, cfg.app_version)
    if cfg.is_root_db_user:
        logger.warning("DB_USER is configured as 'root'; switch to a least-privilege MySQL user.")
    scheduler_task: asyncio.Task[None] | None = None
    if cfg.indexing_daily_schedule_enabled and not cfg.automation_managed_schedules:
        scheduler_task = asyncio.create_task(_daily_indexing_scheduler_loop(_app, cfg))
    telegraph_task: asyncio.Task[None] | None = None
    if (
        cfg.app_env != "test" and not cfg.automation_managed_schedules
        and cfg.telegraph_auto_publish_poll_seconds > 0
    ):
        telegraph_task = asyncio.create_task(_telegraph_auto_publish_loop(_app, cfg))
    wordpress_com_task: asyncio.Task[None] | None = None
    if (
        cfg.app_env != "test" and not cfg.automation_managed_schedules
        and cfg.wordpress_com_sync_poll_seconds > 0
    ):
        wordpress_com_task = asyncio.create_task(_wordpress_com_sync_loop(_app, cfg))
    google_sub_task: asyncio.Task[None] | None = None
    if (
        cfg.app_env != "test" and not cfg.automation_managed_schedules
        and cfg.google_submission_scheduler_poll_seconds > 0
    ):
        google_sub_task = asyncio.create_task(_google_submission_scheduler_loop(_app, cfg))
    deferred_ai_task: asyncio.Task[None] | None = None
    if cfg.app_env != "test":
        deferred_ai_task = asyncio.create_task(_deferred_ai_jobs_loop(_app, cfg))
    _app.state.indexing_scheduler_task = scheduler_task
    _app.state.telegraph_auto_publish_task = telegraph_task
    _app.state.wordpress_com_sync_task = wordpress_com_task
    _app.state.google_submission_scheduler_task = google_sub_task
    _app.state.deferred_ai_jobs_task = deferred_ai_task
    try:
        yield
    finally:
        for task in (
            scheduler_task,
            telegraph_task,
            wordpress_com_task,
            google_sub_task,
            deferred_ai_task,
        ):
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        reset_engine()
        logger.info("ContentHub AI backend shut down cleanly.")


def create_app(settings_override: Settings | None = None) -> FastAPI:
    cfg = settings_override or get_settings()
    app = FastAPI(
        title=cfg.app_name,
        version=cfg.app_version,
        docs_url="/api/docs" if cfg.app_debug else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if cfg.app_debug else None,
        lifespan=lifespan,
    )

    app.state.settings = cfg

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-CSRF-Token"],
    )

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response

    @app.exception_handler(AppError)
    async def app_error_handler(_request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "code": exc.code},
            headers=exc.headers,
        )

    @app.exception_handler(SQLAlchemyError)
    async def sqlalchemy_error_handler(request: Request, exc: SQLAlchemyError) -> JSONResponse:
        # Database messages may contain bound credentials or the value of a duplicate key.
        args = getattr(getattr(exc, "orig", None), "args", ())
        errno = args[0] if args and isinstance(args[0], int) else None
        route = getattr(request.scope.get("route"), "path", "unknown")
        logger.error(
            "Database operation failed on %s %s (%s, MySQL %s)",
            request.method,
            route,
            type(exc).__name__,
            errno or "unknown",
        )
        if isinstance(exc, IntegrityError):
            return JSONResponse(
                status_code=409,
                content={
                    "detail": (
                        "Database constraint conflict. "
                        "A matching record already exists or is referenced elsewhere."
                    ),
                    "code": "DATABASE_CONFLICT",
                },
            )
        if isinstance(exc, DataError):
            return JSONResponse(
                status_code=422,
                content={
                    "detail": (
                        "A field value exceeded the supported database column limit or format."
                    ),
                    "code": "DATABASE_DATA_ERROR",
                },
            )
        code = "DATABASE_UNAVAILABLE"
        detail = "Database is currently unavailable. Check MySQL connectivity and the API log."
        if errno in {ER.BAD_FIELD_ERROR, ER.NO_SUCH_TABLE}:
            code = "DATABASE_SCHEMA_MISMATCH"
            detail = (
                "MySQL could not find a required table or column. Check the selected database "
                "and compare Alembic current with heads in the deployed backend."
            )
        elif errno in {ER.DBACCESS_DENIED_ERROR, ER.ACCESS_DENIED_ERROR, ER.BAD_DB_ERROR}:
            code = "DATABASE_CONFIGURATION_ERROR"
            detail = "Check the API's configured MySQL database, account and permissions."
        if request.url.path.endswith("/telegraph/create-account"):
            detail += " Reopen the medium and check its Telegraph status before creating again."
        return JSONResponse(status_code=503, content={"detail": detail, "code": code})

    api_prefix = "/api/v1"
    app.include_router(cron.router, prefix=api_prefix)
    app.include_router(health.router, prefix=api_prefix)
    app.include_router(auth.router, prefix=api_prefix)
    app.include_router(automation.router, prefix=api_prefix)
    app.include_router(dashboard.router, prefix=api_prefix)
    app.include_router(settings_router.router, prefix=api_prefix)
    app.include_router(logs.router, prefix=api_prefix)
    app.include_router(categories.router, prefix=api_prefix)
    app.include_router(websites.router, prefix=api_prefix)
    app.include_router(scans.router, prefix=api_prefix)
    app.include_router(contents.router, prefix=api_prefix)
    app.include_router(content_approvals.router, prefix=api_prefix)
    app.include_router(content_sources.router, prefix=api_prefix)
    app.include_router(media.router, prefix=api_prefix)
    app.include_router(mediums.router, prefix=api_prefix)
    app.include_router(notifications.router, prefix=api_prefix)
    app.include_router(social_integrations.router, prefix=api_prefix)
    app.include_router(social_profiles.router, prefix=api_prefix)
    app.include_router(ai.router, prefix=api_prefix)
    app.include_router(social_posts.router, prefix=api_prefix)
    app.include_router(publishing.router, prefix=api_prefix)
    app.include_router(indexing.router, prefix=api_prefix)
    app.include_router(backlink_indexing.router, prefix=api_prefix)
    app.include_router(seo.router, prefix=api_prefix)
    app.include_router(editorial.router, prefix=api_prefix)
    app.include_router(blog_generation.router, prefix=api_prefix)
    app.include_router(wordpress_com.router, prefix=api_prefix)
    app.include_router(tasks.router, prefix=api_prefix)

    return app


app = create_app()
