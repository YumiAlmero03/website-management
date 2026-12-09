"""Isolated MySQL tests for removing AI configurations while preserving logs."""

from __future__ import annotations

import hashlib
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import BACKEND_ROOT
from app.database import create_mysql_engine
from app.models.activity_log import ActivityLog
from app.models.ai_generation_job import AiGenerationJob
from app.models.ai_generation_log import AiGenerationLog
from app.models.ai_provider import AiProvider
from app.models.ai_response_cache import AiResponseCache
from app.models.base import utc_now_naive
from app.models.website import Website
from app.repositories.activity_log_repo import SQLAlchemyActivityLogRepository
from app.repositories.ai_repo import SQLAlchemyAiRepository
from app.repositories.daily_activity_repo import get_daily_counts
from app.repositories.website_repo import SQLAlchemyWebsiteRepository
from app.services.ai.management_service import AiManagementService
from tests.ai_memory_fakes import FakeGeminiProviderClient
from tests.test_phase6_1_editorial_mysql import _get_isolated_test_url


@pytest.mark.mysql
def test_mysql_delete_ai_provider_unlinks_logs_and_promotes_next_default() -> None:
    settings, url = _get_isolated_test_url()
    alembic_cfg = AlembicConfig(str(Path(BACKEND_ROOT) / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(Path(BACKEND_ROOT) / "migrations"))
    alembic_cfg.set_main_option("sqlalchemy.url", url)
    alembic_command.upgrade(alembic_cfg, "head")

    engine = create_mysql_engine(settings=settings, url_override=url)
    label = uuid4().hex[:8]
    website_id: int | None = None
    provider_ids: list[int] = []
    job_id: int | None = None
    log_id: int | None = None
    cache_id: int | None = None
    activity_before: int = 0

    with Session(engine, expire_on_commit=False) as db:
        try:
            activity_before = (
                db.scalar(select(ActivityLog.id).order_by(ActivityLog.id.desc()).limit(1)) or 0
            )
            now = utc_now_naive()
            site = Website(
                name=f"ai-del-site-{label}",
                brand_name=f"Brand-{label}",
                domain=f"ai-del-{label}.example.test",
                status="active",
            )
            db.add(site)
            db.flush()
            website_id = site.id

            p1 = AiProvider(
                name=f"Gemini Primary {label}",
                provider_type="gemini",
                selected_model="gemini-3.5-flash-lite",
                is_default=True,
                is_active=True,
                generation_enabled=True,
            )
            p2 = AiProvider(
                name=f"LocalAI Secondary {label}",
                provider_type="localai",
                base_url="http://127.0.0.1:8081/v1",
                selected_model="qwen3.8-9b-q4",
                is_default=False,
                is_active=True,
                generation_enabled=True,
            )
            db.add_all([p1, p2])
            db.flush()
            provider_ids.extend([p1.id, p2.id])

            job = AiGenerationJob(
                job_uuid=f"job-{label}",
                job_type="social_generation",
                trigger_type="manual",
                website_id=site.id,
                ai_provider_id=p1.id,
                target_profile_ids_json=[],
                context_mode="optimized",
                idempotency_key=f"idemp-{label}",
                status="completed",
                created_at=now,
                updated_at=now,
            )
            db.add(job)
            db.flush()
            job_id = job.id

            log_row = AiGenerationLog(
                job_id=job.id,
                ai_provider_id=p1.id,
                website_id=site.id,
                task_type="social_generation",
                model_name="gemini-3.5-flash-lite",
                context_mode="optimized",
                cache_hit=False,
                status="succeeded",
                measured_input_tokens=120,
                measured_output_tokens=80,
                total_measured_tokens=200,
                token_usage_status="measured",
                created_at=now,
            )
            db.add(log_row)
            db.flush()
            log_id = log_row.id

            cache_row = AiResponseCache(
                cache_key_hash=hashlib.sha256(f"cache-{label}".encode()).hexdigest(),
                ai_provider_id=p1.id,
                website_id=site.id,
                task_type="social_generation",
                model_name="gemini-3.5-flash-lite",
                prompt_version=1,
                context_mode="optimized",
                language="en",
                source_content_hash=hashlib.sha256(f"src-{label}".encode()).hexdigest(),
                profile_config_hash=hashlib.sha256(f"prof-{label}".encode()).hexdigest(),
                generation_settings_json={"temperature": 0.4},
                response_json={"ok": True},
                expires_at=now + timedelta(days=7),
                created_at=now,
            )
            db.add(cache_row)
            db.flush()
            cache_id = cache_row.id
            db.commit()

            service = AiManagementService(
                settings=settings,
                ai_repo=SQLAlchemyAiRepository(db),
                website_repo=SQLAlchemyWebsiteRepository(db),
                activity_repo=SQLAlchemyActivityLogRepository(db),
                provider_client=FakeGeminiProviderClient(),
            )
            res = service.delete_provider(p1.id, user_id=None, ip_address="127.0.0.1")
            assert f"Gemini Primary {label}" in res.message

            db.expire_all()
            assert db.get(AiProvider, p1.id) is None
            assert db.get(AiResponseCache, cache_id) is None

            refreshed_p2 = db.get(AiProvider, p2.id)
            assert refreshed_p2 is not None and refreshed_p2.is_default is True

            refreshed_job = db.get(AiGenerationJob, job_id)
            assert refreshed_job is not None and refreshed_job.ai_provider_id is None

            refreshed_log = db.get(AiGenerationLog, log_id)
            assert refreshed_log is not None and refreshed_log.ai_provider_id is None

            # Daily activity still counts historical Gemini tokens even after provider removal
            counts = get_daily_counts(
                db,
                start=now - timedelta(minutes=5),
                end=now + timedelta(minutes=5),
            )
            assert counts["gemini_requests"] >= 1
            assert counts["gemini_input_tokens"] >= 120
            assert counts["gemini_output_tokens"] >= 80
        finally:
            db.close()
            with engine.begin() as conn:
                if log_id is not None:
                    conn.execute(delete(AiGenerationLog).where(AiGenerationLog.id == log_id))
                if cache_id is not None:
                    conn.execute(delete(AiResponseCache).where(AiResponseCache.id == cache_id))
                if job_id is not None:
                    conn.execute(delete(AiGenerationJob).where(AiGenerationJob.id == job_id))
                if provider_ids:
                    conn.execute(delete(AiProvider).where(AiProvider.id.in_(provider_ids)))
                if website_id is not None:
                    conn.execute(delete(Website).where(Website.id == website_id))
                conn.execute(
                    delete(ActivityLog).where(
                        ActivityLog.id > activity_before,
                        ActivityLog.action == "ai_provider.deleted",
                    )
                )
            engine.dispose()
