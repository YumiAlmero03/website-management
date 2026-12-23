from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as Obj
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import create_mysql_engine
from app.models.ai_provider import AiProvider
from app.models.automation import AutomationJob
from app.models.base import utc_now_naive
from app.models.medium import Medium, MediumPlatform, MediumReservation
from app.models.platform import Platform
from app.models.publishing import PublicationRecord
from app.models.social_post import SocialPost
from app.models.social_profile import SocialProfile
from app.models.website import Website
from app.models.website_content import WebsiteContent
from app.repositories.editorial_repo import SQLAlchemyEditorialRepository
from app.repositories.publishing_repo import SQLAlchemyPublishingRepository
from app.repositories.website_repo import SQLAlchemyWebsiteRepository
from app.schemas.editorial import WeeklySocialApproval
from app.services.ai.localai import LocalAiProvider
from app.services.ai.provider import ProviderGenerationResult
from app.services.automation import _capacity_problem, _recover
from app.services.automation_handlers import HandlerError, HandlerRegistry
from app.services.content_source import ContentSourceService
from app.services.editorial.editorial_service import EditorialService
from app.services.editorial.weekly_planning import WeeklyPlanning, eligible, missing, provider_time
from app.services.editorial.weekly_social import SocialWriter, batch_size, valid_captions
from app.services.medium_scheduling import MANILA
from app.services.mediums import MediumService
from app.services.publishing_service import PublishingService
from tests.test_mysql_live import _get_isolated_test_url


def test_mixed_cadence():
    m = Medium(
        random_post_count=3,
        random_post_frequency="weekly",
        backlink_post_count=6,
        backlink_post_frequency="monthly",
    )
    first = datetime(2027, 2, 1, tzinfo=MANILA)
    last = first + timedelta(days=28, seconds=-1)
    days = missing(m, "backlink_post", first, last, [])
    slices = [
        missing(
            m,
            "backlink_post",
            first + timedelta(weeks=i),
            first + timedelta(weeks=i + 1, seconds=-1),
            [],
        )
        for i in range(4)
    ]
    assert len(days) == 6 and sum(slices, []) == days
    assert len(missing(m, "random_post", first, last, [])) == 12
    occupied = [("backlink_post", "published", days[0][0], 3)]
    assert len(missing(m, "backlink_post", first, last, occupied)) == 5
    assert len(missing(m, "random_post", first, last, occupied)) == 12


def test_account_limit_and_duplicates():
    def row(site, idx, active=True):
        return (
            SocialProfile(
                id=idx,
                medium_id=1,
                website_id=site,
                external_account_id="abc",
                generation_enabled=True,
                is_active=active,
            ),
            Platform(is_enabled=True, platform_key="x"),
        )

    targets = list(
        eligible(
            Obj(id=1, platform_key="twitter"),
            [row(1, 1), row(1, 2), row(2, 3), row(3, 4, False)],
            {},
            {1, 2, 3},
        )
    )
    assert [t[0].id for t in targets] == [1, 3]
    assert targets[0][1] == targets[1][1]
    now = datetime(2027, 2, 1, 1)
    assert provider_time(now, now, now + timedelta(hours=1), [now], 1, 10) is None
    assert provider_time(now, now, now + timedelta(hours=1), [now], 2, 10) == now + timedelta(
        minutes=10
    )


@pytest.mark.parametrize("connection_status,changed", [("configured", False), ("connected", True)])
def test_weekly_api_publish_requires_verified_connection_and_exact_revision(
    connection_status, changed
):
    service = object.__new__(PublishingService)
    service.settings = Obj(publishing_stale_timeout_minutes=5, publishing_max_concurrent_jobs=1)
    service.settings_service = Mock()
    service.health_service = Mock()
    service.health_service.get_system_resources.return_value = Obj(guardian_status="normal")
    service.pub_repo = Mock()
    service.post_repo = Mock()
    service.registry = Mock()
    service.pub_repo.count_processing_jobs.return_value = 0
    service.pub_repo.get_latest_published_for_post.return_value = None
    claimed = Obj(
        id=1,
        website_id=2,
        social_profile_id=3,
        social_post_id=4,
        status="queued",
        approved_revision_id=5,
        publishing_method="api",
    )
    service.pub_repo.get_job_by_id.return_value = claimed
    service.pub_repo.claim_job.return_value = claimed
    post = SocialPost(
        id=4,
        website_id=2,
        social_profile_id=3,
        platform_id=6,
        status="approved",
        caption="Changed" if changed else "Approved",
        assembled_content="Approved",
        current_version=1,
        approved_revision_id=5,
    )
    service.post_repo.get_by_id.return_value = post
    service.post_repo.get_revision_by_id.return_value = Obj(
        social_post_id=4,
        version_number=1,
        caption="Approved",
        title=None,
        assembled_content="Approved",
    )
    service._gather_preflight_context = Mock(
        return_value={
            "weekly": True,
            "profile": Obj(id=3, website_id=2, platform_id=6),
            "platform": Mock(),
            "connection": Obj(
                social_profile_id=3,
                website_id=2,
                platform_id=6,
                connection_status=connection_status,
            ),
        }
    )
    service._mark_job_failed = Mock()
    service.execute_job(1)
    assert service._mark_job_failed.call_args.kwargs["category"] == "policy_restriction"
    service.registry.get.assert_not_called()


def test_batch_contract():
    raw = (
        '{"posts":[{"planned_post_id":3,"caption":"First post"},'
        '{"planned_post_id":4,"caption":"repeat"},{"planned_post_id":4,"caption":"repeat"},'
        '{"planned_post_id":5,"caption":"foreign"}]}'
    )
    assert valid_captions(raw, {3, 4, 6}) == {3: ("First post", [])}
    assert batch_size(5, 280, 1500, 8192) == 5
    assert batch_size(5, 2200, 750, 4096) == 1
    assert batch_size(5, 280, 1500, 8192, 550) < 5


def test_guardian_and_interrupted_batch():
    now = utc_now_naive()
    job = AutomationJob(
        kind="weekly_plan",
        status="running",
        claim_token="stale",
        max_attempts=3,
        attempt_count=1,
        parameters={"planned_post_ids": [10, 11]},
    )
    repo = Mock()
    pressure = Obj(guardian_status="critical", guardian_reasons=["Memory pressure"])
    assert _capacity_problem(Mock(), repo, job, now, pressure) == "Memory pressure"
    repo.expired.return_value = [job]
    _recover(repo, now)
    assert job.status == "deferred" and job.claim_token is None and job.scheduled_at > now
    assert job.parameters["planned_post_ids"] == [10, 11]
    job.attempt_count = 3
    _recover(repo, now)
    assert job.status == "failed"


def test_shared_source_refresh_and_per_profile_reuse(monkeypatch):
    src = Obj(
        id=8,
        source_type="feed",
        source_url="https://example.test/feed",
        retrieval_status="not_checked",
        retry_after_at=None,
        last_checked_at=None,
        refresh_interval_minutes=60,
        instructions="Official source",
        platform_instructions={},
    )
    repo = Mock()
    repo.medium_sources.return_value = [src]
    repo.available_source_items.return_value = [
        Obj(id=3, source_id=8, title="Title", extracted_text="Confirmed official news")
    ]
    refresh = Mock(side_effect=lambda *a, **kw: setattr(src, "last_checked_at", utc_now_naive()))
    monkeypatch.setattr(ContentSourceService, "refresh_for_website", refresh)
    writer = object.__new__(SocialWriter)
    writer.db = Mock()
    writer.settings = Mock()
    writer.ed = Obj(editorial_repo=repo)
    writer.medium = Obj(id=2, platform_key="x")
    writer.repo = Mock()
    writer.repo.used_items.side_effect = lambda _: set()
    slots = [Obj(id=i, scheduled_at=datetime(2035, 1, 2, 2)) for i in (5, 6)]
    for i in (1, 2):
        writer.site = Obj(id=i)
        writer.profile = Obj(id=i)
        selected = writer.random_items(slots)
        assert list(selected) == [5]
        assert selected[5][1] == 3
    refresh.assert_called_once_with(1, source_ids={8}, use_localai=True)
    assert [c.kwargs["social_profile_id"] for c in repo.available_source_items.call_args_list] == [
        1,
        2,
    ]


@pytest.mark.mysql
def test_per_connection_queue_and_recovery(monkeypatch, tmp_path):
    settings, url = _get_isolated_test_url()
    settings = settings.model_copy(
        update={
            "automation_managed_schedules": True,
            "storage_root": tmp_path,
            "gemini_api_key": "test",
        }
    )
    engine = create_mysql_engine(settings=settings, url_override=url)
    with (
        engine.connect() as conn,
        conn.begin() as tx,
        Session(conn, expire_on_commit=False, join_transaction_mode="create_savepoint") as db,
    ):
        label = uuid4().hex[:8]
        native = db.scalar(select(Platform).where(Platform.platform_key == "facebook"))
        platform = db.scalar(
            select(MediumPlatform).where(
                MediumPlatform.key == "facebook", MediumPlatform.category == "social"
            )
        )
        m = Medium(
            platform_id=platform.id,
            account_name="Test " + label,
            is_active=True,
            backlink_post_count=3,
            backlink_post_frequency="daily",
            backlink_posts_per_day=3,
            random_post_count=2,
            random_post_frequency="daily",
            random_posts_per_day=2,
        )
        sites = [
            Website(name=label + str(i), status="active", domain=f"{label}{i}.test")
            for i in range(2)
        ]
        db.add_all([m, *sites])
        db.flush()

        def link(site, external, active=True):
            p = SocialProfile(
                website_id=site.id,
                medium_id=m.id,
                platform_id=native.id,
                profile_name=external,
                external_account_id=external,
                is_active=active,
                generation_enabled=True,
                publishing_method="api",
                credential_status="configured",
            )
            db.add(p)
            db.flush()
            return p

        first = link(sites[0], "one")
        link(sites[0], "one")
        link(sites[0], "off", False)
        link(sites[1], "two")
        service = EditorialService(
            settings=settings,
            website_repo=SQLAlchemyWebsiteRepository(db),
            content_repo=Mock(),
            keyword_repo=Mock(),
            editorial_repo=SQLAlchemyEditorialRepository(db),
            medium_service=MediumService(db),
            fetcher=Mock(),
        )
        start = datetime(2035, 1, 1, tzinfo=MANILA)
        end = start + timedelta(days=7, milliseconds=-1)
        args = dict(starts_at=start, ends_at=end)
        result = service.generate_weekly_plan(**args)
        assert (result["social_backlink_created"], result["social_random_created"]) == (42, 28)
        assert result["total_created"] == 70
        jobs = [db.get(AutomationJob, i) for i in result["job_ids"]]
        assert all(0 < len(j.parameters["planned_post_ids"]) <= 5 for j in jobs)
        assert [j.parameters["content_type"] for j in jobs] == sorted(
            j.parameters["content_type"] for j in jobs
        )
        assert service.generate_weekly_plan(**args)["job_ids"] == []
        # A single site with one eligible account and an already approved scheduled post.
        later = start + timedelta(weeks=3)
        approved = SocialPost(
            website_id=sites[0].id,
            social_profile_id=first.id,
            platform_id=native.id,
            caption="Keep approved",
            assembled_content="Keep approved",
            status="approved",
            publishing_status="scheduled",
            scheduled_for=later.astimezone(UTC).replace(tzinfo=None) + timedelta(hours=10),
        )
        db.add(approved)
        db.commit()
        later_args = dict(starts_at=later, ends_at=end + timedelta(weeks=3), website_id=sites[0].id)
        partial = service.generate_weekly_plan(**later_args)
        assert (partial["social_backlink_created"], partial["social_random_created"]) == (21, 13)
        assert service.generate_weekly_plan(**later_args)["job_ids"] == []
        assert approved.status == "approved" and approved.caption == "Keep approved"
        link(sites[0], "three")
        assert service.generate_weekly_plan(**args)["total_created"] == 35
        progress = WeeklyPlanning(service).progress(
            start.astimezone(UTC).replace(tzinfo=None),
            end.astimezone(UTC).replace(tzinfo=None),
            None,
        )
        assert len(progress["items"]) == 105
        assert list(
            db.scalars(select(SocialPost.id).where(SocialPost.social_profile_id == first.id))
        ) == [approved.id]
        registry = HandlerRegistry(settings, db)
        # Exercise the complete handler, replacing only external providers and approval lookup.
        backlink = jobs[0]
        backlink.status = "running"
        backlink.claim_token = "test-backlink"
        backlink.lease_expires_at = utc_now_naive() + timedelta(minutes=5)
        target_url = "https://" + sites[0].domain + "/guide"
        page = WebsiteContent(
            website_id=sites[0].id,
            title="Guide to testing",
            url=target_url,
            canonical_url=target_url,
            content_hash=label,
            url_hash=label,
        )
        ai = AiProvider(name=label, provider_type="gemini", selected_model="fake")
        db.add_all([page, ai])
        db.commit()
        with monkeypatch.context() as mocks:
            mocks.setattr(registry, "_gemini", lambda: ai)
            mocks.setattr(
                EditorialService,
                "_localai_providers",
                lambda self: [
                    dict(
                        provider_id=None,
                        base_url="http://localhost",
                        api_key="",
                        model_name="local",
                        timeout_seconds=30,
                        max_output_tokens=1200,
                    )
                ],
            )
            wrong = Obj(
                id=99999, website_id=sites[1].id, url="https://other.test/", canonical_url=None
            )
            keyword = Obj(focus_keyphrase="guide")
            mocks.setattr(
                EditorialService,
                "_approved_backlink_entries",
                lambda self, site: [(wrong, keyword, True), (page, keyword, True)],
            )

            def local_handler(self, **kwargs):
                payload = json.loads(kwargs["user_prompt"])
                if "pages" in payload:
                    assert [p["id"] for p in payload["pages"]] == [page.id]
                    return ProviderGenerationResult(
                        json.dumps({"relevant_ids": [page.id]}), "local", 1
                    )
                assert payload["website"] == sites[0].name
                assert payload["posts"][0]["evidence"]["url"] == target_url
                post_id = payload["posts"][0]["planned_post_id"]
                return ProviderGenerationResult(
                    json.dumps(
                        {
                            "posts": [
                                {
                                    "planned_post_id": post_id,
                                    "caption": "Explore our new test guide.",
                                }
                            ]
                        }
                    ),
                    "local",
                    1,
                )

            mocks.setattr(LocalAiProvider, "evaluate_blog_context", local_handler)
            mocks.setattr(SocialWriter, "backlink_image", lambda self, post: None)
            assert registry.execute_job(backlink)["succeeded"] == 1
            slot = db.get(MediumReservation, backlink.parameters["planned_post_ids"][0])
            assert slot.social_post_id is None and slot.generation_state == "awaiting_approval"
            assert slot.social_proposal["url"] == target_url
            backlink.status = "completed"
            generation = WeeklyPlanning(service).approve(
                [WeeklySocialApproval(slot_id=slot.id, job_id=backlink.id)], 1
            )
            writing = db.get(AutomationJob, generation["job_ids"][0])
            writing.status = "running"
            writing.claim_token = "writing"
            writing.lease_expires_at = utc_now_naive() + timedelta(minutes=5)
            db.commit()
            assert registry.execute_job(writing)["succeeded"] == 1
            writing.status = "completed"
            linked = db.get(SocialPost, slot.social_post_id)
            assert SQLAlchemyPublishingRepository(db).weekly_draft(linked.id)
            assert linked.website_content_id == page.id and target_url in linked.assembled_content
            assert linked.status == "pending_review"
        backlink.status = "completed"
        job = next(j for j in jobs if j.parameters["content_type"] == "random_post")
        job.status = "running"
        job.claim_token = "test"
        job.lease_expires_at = utc_now_naive() + timedelta(minutes=5)
        db.commit()
        calls = []

        def write(self, rows, _):
            calls.append([r.id for r in rows])
            return Obj(
                raw_text=json.dumps(
                    {
                        "posts": [
                            {"planned_post_id": s.id, "caption": f"Unique test message {s.id}"}
                            for s in (rows[1:] if len(calls) == 1 else rows)
                        ]
                    }
                ),
                model_name="mock",
                measured_output_tokens=100,
            )

        monkeypatch.setattr(SocialWriter, "write", write)
        monkeypatch.setattr(
            SocialWriter,
            "random_items",
            lambda self, rows: {r.id: ({"title": label}, None, None) for r in rows},
        )
        monkeypatch.setattr(service, "_localai_providers", lambda: [{"provider_id": None}])
        preparation = job
        SocialWriter(registry, service, preparation).run()
        assert not calls
        preparation.status = "completed"
        generation = WeeklyPlanning(service).approve(
            [
                WeeklySocialApproval(slot_id=slot_id, job_id=preparation.id)
                for slot_id in preparation.parameters["planned_post_ids"]
            ],
            1,
        )
        job = db.get(AutomationJob, generation["job_ids"][0])
        job.status = "running"
        job.claim_token = "approved-random"
        job.lease_expires_at = utc_now_naive() + timedelta(minutes=5)
        db.commit()
        with pytest.raises(HandlerError, match="invalid"):
            SocialWriter(registry, service, job).run()
        slot = db.get(MediumReservation, calls[0][1])
        saved = db.get(SocialPost, slot.social_post_id)
        assert saved.status == "pending_review" and saved.publishing_status == "unscheduled"
        saved.caption = "Administrator edited this"
        db.commit()
        previous = len(calls)
        assert sorted(i for batch in calls for i in batch) == job.parameters["planned_post_ids"]
        SocialWriter(registry, service, job).run()
        assert calls[previous:] == [[calls[0][0]]]
        assert saved.caption == "Administrator edited this"
        job.status = "completed"
        other = next(
            j for j in jobs
            if j.id != preparation.id and j.parameters["content_type"] == "random_post"
        )
        other.status = "running"
        other.claim_token = "new"
        other.lease_expires_at = utc_now_naive() + timedelta(minutes=5)
        monkeypatch.setattr(SocialWriter, "random_items", lambda self, rows: {})
        assert registry.execute_job(other)["skipped"] == len(other.parameters["planned_post_ids"])
        other.status = "completed"
        waiting = db.get(MediumReservation, other.parameters["planned_post_ids"][0])
        assert waiting.generation_state == "awaiting_source_update"
        retry = WeeklyPlanning(service).retry(waiting.id, 1)
        retry_job = db.get(AutomationJob, retry["job_id"])
        assert retry_job.parameters["planned_post_ids"] == [waiting.id]

        # The same page on a second site shares provider limits and publication history.
        shared = link(sites[1], "one")
        first.daily_publishing_limit = 2
        now = utc_now_naive()
        db.add(
            PublicationRecord(
                website_id=sites[0].id,
                website_name_snapshot="one",
                social_profile_id=first.id,
                profile_name_snapshot="one",
                platform_id=native.id,
                platform_key="facebook",
                platform_display_name="Facebook",
                social_post_id=saved.id,
                idempotency_key=label,
                caption_snapshot="Already published",
                published_at=now,
            )
        )
        db.flush()
        pub = SQLAlchemyPublishingRepository(db)
        candidate = SocialPost(id=999999, assembled_content="Already published")
        since = now - timedelta(minutes=10)
        assert "already published" in pub.shared_account_reason(shared, None, candidate, since, now)
        candidate.assembled_content = "Different"
        assert pub.shared_account_reason(shared, None, candidate, since, now) is None
        first.daily_publishing_limit = 1
        assert "daily" in pub.shared_account_reason(shared, None, candidate, since, now)
        first.daily_publishing_limit = 2
        db.commit()
        second_week = dict(starts_at=start + timedelta(days=7), ends_at=end + timedelta(days=7))
        next_plan = service.generate_weekly_plan(**second_week)
        # Two independent pages and two websites sharing a third page at two per day.
        assert next_plan["total_created"] == 84
        for profile in (first, shared):
            assert (
                sum(
                    len(db.get(AutomationJob, i).parameters["planned_post_ids"])
                    for i in next_plan["job_ids"]
                    if db.get(AutomationJob, i).parameters["social_account_id"] == profile.id
                )
                == 7
            )
        editorial_platform = db.scalar(
            select(MediumPlatform).where(
                MediumPlatform.category == "editorial", MediumPlatform.is_active.is_(True)
            )
        )
        db.add(
            Medium(
                platform_id=editorial_platform.id,
                account_name="Editorial " + label,
                is_active=True,
                backlink_post_count=1,
                backlink_post_frequency="weekly",
                backlink_posts_per_week=1,
                random_post_count=0,
                random_post_frequency="daily",
            )
        )
        db.commit()
        handed_off = service.generate_weekly_plan(**second_week)
        assert len(handed_off["job_ids"]) == 1
        editorial_job = db.get(AutomationJob, handed_off["job_ids"][0])
        assert editorial_job.parameters["content_type"] == "editorial"

        def check_editorial(self, **kwargs):
            assert self._to_utc_naive(kwargs["starts_at"]) == datetime(2035, 1, 7, 16)
            assert self._to_utc_naive(kwargs["ends_at"]) == datetime(2035, 1, 14, 15, 59, 59)
            return {"total_created": 1, "skipped_reasons": []}

        monkeypatch.setattr(EditorialService, "generate_weekly_editorial", check_editorial)
        assert registry.execute_job(editorial_job)["succeeded"] == 1
        tx.rollback()


def test_social_writer_prefers_openrouter_over_gemini() -> None:
    writer = object.__new__(SocialWriter)
    writer.site = Obj(
        id=1,
        name="Site",
        brand_name="Brand",
        brand_description="",
        writing_guidelines="",
        primary_language="en",
        tone="helpful",
    )
    writer.medium = Obj(platform_name="Facebook", ai_instructions="", notes="")
    writer.profile = Obj(
        profile_name="Page",
        include_hashtags=False,
        platform_ai_instructions="",
        content_restrictions="",
        custom_language="",
        writing_tone="",
    )
    writer.platform = Obj(supports_hashtags=True)
    writer.bans = Obj(phrases=())
    writer.params = {"content_type": "backlink_post"}
    writer.limit = 1000
    writer.gemini = Obj(id=1, selected_model="gemini-3.1-flash-lite")
    writer.local = {"provider_id": 6, "model_name": "openai/gpt-4o-mini"}

    called: list[str] = []

    def _local_call(system, prompt, schema, task):
        called.append(task)
        return ProviderGenerationResult('{"posts":[]}', "openai/gpt-4o-mini", 10)

    writer.local_call = _local_call  # type: ignore[method-assign]
    slot = Obj(id=11, scheduled_at=datetime(2026, 12, 23, 8, 0))
    res = writer.write([slot], {11: ({"title": "Guide", "url": "https://site.test/g"}, None, None)})
    assert called == ["weekly_social_batch"]
    assert res.model_name == "openai/gpt-4o-mini"
