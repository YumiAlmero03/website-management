"""Exercise the planner handoff without a database, network access or AI calls."""

import json
from contextlib import nullcontext
from datetime import timedelta
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Session

from app.core.dependencies import get_editorial_service
from app.core.exceptions import ConflictError
from app.models.base import utc_now_naive
from app.models.medium import MediumReservation
from app.models.platform import Platform
from app.models.social_profile import SocialProfile
from app.schemas.editorial import WeeklySocialApproval
from app.services.ai.banned_word_matching import BannedWordMatcher
from app.services.editorial.editorial_service import EditorialService
from app.services.editorial.weekly_planning import WeeklyPlanning
from app.services.editorial.weekly_social import SocialWriter


def planned(slot_id=1, kind="random_post"):
    return MediumReservation(
        id=slot_id,
        website_id=12,
        weekly_plan_id=3,
        medium_id=6,
        social_profile_id=8,
        generation_job_id=40,
        account_key="account",
        status="planned",
        post_type=kind,
        scheduled_at=utc_now_naive() + timedelta(days=2),
        generation_state="queued",
        idempotency_key=f"weekly_social:{slot_id}",
    )


def planning(*slots):
    service = object.__new__(WeeklyPlanning)
    service.repo = Mock()
    service.repo.slots.return_value = list(slots)
    service.db = Mock()
    service.queue = Mock()
    service.queue.weekly_batch.return_value = Obj(id=50)
    service.editorial = Obj(settings=Obj(weekly_social_batch_size=5))
    return service


def writer_for(slot, settings):
    writer = object.__new__(SocialWriter)
    writer.settings = settings
    writer.params = dict(planned_post_ids=[slot.id], weekly_plan_id=3, content_type=slot.post_type)
    writer.site = Obj(
        id=12,
        name="Sports",
        domain="sports.test",
        primary_language="en",
        restricted_keywords=[],
        default_hashtags=[],
        target_country="PH",
    )
    writer.medium = Obj(id=6, account_name="Sports page", platform_key="facebook")
    writer.profile = SocialProfile(
        id=8, platform_id=2, profile_name="Desk", include_source_url=True, include_hashtags=True
    )
    writer.platform = Platform(
        platform_key="facebook",
        default_max_chars=2000,
        supports_source_url=True,
        supports_hashtags=True,
    )
    writer.account = "account"
    writer.job = Obj(
        id=40,
        status="running",
        lease_expires_at=utc_now_naive() + timedelta(minutes=5),
        claim_token="lease",
        progress=0,
        error=None,
    )
    writer.db = Mock()
    writer.db.begin_nested.side_effect = nullcontext
    writer.repo = Mock()
    writer.repo.slots.return_value = [slot]
    writer.repo.duplicate.return_value = False
    writer.repo.proposed_backlinks.return_value = []
    writer.repo.used_items.return_value = set()
    writer.queue = Mock()
    writer.queue.job.return_value = writer.job
    writer.ed = Mock()
    writer.ed.image_generation_service.generate_for_website.return_value = Obj(id=97)
    writer.ed.editorial_repo.medium_sources.return_value = [
        Obj(id=4, source_url=None, source_type="rss", instructions=None, platform_instructions={})
    ]
    writer.ed.editorial_repo.available_source_items.return_value = [
        Obj(id=7, title="City League", extracted_text="The finals are on Sunday.", source_id=4)
    ]
    writer.bans = BannedWordMatcher([])
    writer.gemini = None
    writer.local = {"provider_id": 1}
    writer.limit, writer.output, writer.context = 2000, 1500, 8192
    writer.trends = ()
    writer.calls = 0
    writer.write = Mock(
        return_value=Obj(
            model_name="mock",
            measured_output_tokens=0,
            raw_text=json.dumps(
                {"posts": [{"planned_post_id": slot.id, "caption": "Watch the finals!"}]}
            ),
        )
    )
    return writer


def approve(writer, slot):
    service = planning(slot)
    approval = WeeklySocialApproval(slot_id=slot.id, job_id=40)
    assert service.approve([approval], 1) == {"approved": 1, "job_ids": [50]}
    writer.job.id = 50
    writer.params = service.queue.weekly_batch.call_args.args[2]
    assert writer.params["stage"] == "generate"
    writer.generating = True
    with pytest.raises(ConflictError):
        service.approve([approval], 1)
    service.queue.weekly_batch.assert_called_once()


def test_preparation_stops_for_approval_then_generates_one_random_post_and_image(test_settings):
    slot = planned()
    writer = writer_for(slot, test_settings)
    assert writer.run()["succeeded"] == 1
    assert slot.social_proposal["title"] == "City League"
    assert slot.source_item_id == 7
    assert slot.generation_state == "awaiting_approval"
    assert writer.run()["skipped"] == 1
    writer.write.assert_not_called()
    writer.ed.image_generation_service.generate_for_website.assert_not_called()
    writer.repo.save.assert_not_called()
    with pytest.raises(ConflictError):
        planning(slot).retry(slot.id, 1)
    approve(writer, slot)
    assert writer.run()["succeeded"] == 1
    _, post, _, item_id = writer.repo.save.call_args.args
    assert item_id == 7 and post.featured_media_id == 97
    assert post.source_url is None and post.website_content_id is None
    assert post.status == "pending_review" and post.publishing_status == "unscheduled"
    slot.social_post_id = 11
    assert writer.run()["skipped"] == 1
    writer.ed.image_generation_service.generate_for_website.assert_called_once()
    writer.write.assert_called_once()


def test_changed_source_requires_fresh_review(test_settings):
    slot = planned()
    writer = writer_for(slot, test_settings)
    writer.run()
    approve(writer, slot)
    writer.ed.editorial_repo.available_source_items.return_value[0].title = "Different story"
    assert writer.run()["skipped"] == 1
    assert slot.generation_state == "awaiting_source_update"
    assert not slot.generation_approved_at and not slot.social_proposal
    writer.write.assert_not_called()
    writer.ed.image_generation_service.generate_for_website.assert_not_called()
    service = planning(slot)
    service.queue.repo.job.return_value = Obj(status="completed")
    service.retry(slot.id, 1)
    assert service.queue.weekly_batch.call_args.args[2]["stage"] == "prepare"


def test_progress_exposes_proposal_until_its_posting_time(test_settings):
    slot = planned()
    writer = writer_for(slot, test_settings)
    writer.run()
    service = planning(slot)
    service.repo.current.return_value = [(slot, writer.profile, writer.job, None)]
    service.repo.editorial_jobs.return_value = []
    start = utc_now_naive() - timedelta(days=1)
    end = start + timedelta(days=7)
    item = service.progress(start, end, None)["items"][0]
    assert item["status"] == "awaiting_approval" and not item["approved_for_generation"]
    assert item["proposal_title"] == "City League"
    assert item["proposal_summary"] == "The finals are on Sunday."
    slot.scheduled_at = start
    assert service.progress(start, end, None)["items"][0]["status"] == "expired"
    with pytest.raises(ConflictError, match="time has passed"):
        service.approve([WeeklySocialApproval(slot_id=slot.id, job_id=40)], 1)
    service.queue.weekly_batch.assert_not_called()


def test_image_failure_keeps_the_caption_and_offers_a_retry(test_settings):
    slot = planned()
    writer = writer_for(slot, test_settings)
    writer.run()
    approve(writer, slot)
    writer.ed.image_generation_service.generate_for_website.side_effect = TimeoutError()
    assert writer.run()["succeeded"] == 1
    post = writer.repo.save.call_args.args[1]
    assert post.caption == "Watch the finals!" and post.featured_media_id is None
    assert post.status == "pending_review"
    assert "Retry the image in Social Media" in post.validation_warnings_json[-1]


def test_clear_guards_approved_posts_and_proposals_even_before_the_draft_is_ready():
    db = Mock(spec=Session)
    db.scalars.return_value = []
    service = object.__new__(EditorialService)
    start = utc_now_naive()
    assert service._clear_social_plan_items(
        db,
        start=start,
        end=start + timedelta(days=7),
        website_id=12,
        medium_id=None,
        post_type_filter=None,
    ) == (0, 0)

    def sql(call):
        return str(
            call.args[0].compile(dialect=mysql.dialect(), compile_kwargs={"literal_binds": True})
        )

    drafts, pending = map(sql, db.scalars.call_args_list)
    assert "status NOT IN ('archived', 'approved')" in drafts
    assert "NOT (EXISTS" in drafts and "generation_approved_at IS NOT NULL" in drafts
    assert "generation_approved_at IS NULL" in pending
    assert "FOR UPDATE" in drafts and "FOR UPDATE" in pending
    assert "generation_approved_at IS NULL" in sql(db.execute.call_args)


@pytest.mark.parametrize("cached_site", [12, None, 99])
def test_backlink_keeps_reviewed_url_and_uses_page_image(test_settings, monkeypatch, cached_site):
    slot = planned(kind="backlink_post")
    writer = writer_for(slot, test_settings)
    url = "https://sports.test/finals"
    page = Obj(
        id=57,
        website_id=12,
        url=url,
        canonical_url=url,
        title="The finals",
        optimized_context="Sunday schedule",
        featured_media_id=91 if cached_site else None,
    )
    writer.ed._approved_backlink_entries.return_value = [
        (page, Obj(focus_keyphrase="finals"), True)
    ]
    writer.ed._is_target_used_on_platform.return_value = False
    writer.local_call = Mock(return_value=Obj(raw_text='{"relevant_ids":[57]}'))
    writer.ed.content_repo.get_by_id.return_value = page
    writer.db.get.return_value = Obj(id=91, website_id=cached_site)
    writer.ed.fetcher.fetch.return_value = Obj(
        status_code=200,
        final_url=url,
        text='<html><head><meta property="og:image" content="/cover.jpg"></head></html>',
    )
    process = Mock(return_value=Obj(id=92, website_id=12))
    monkeypatch.setattr(
        "app.services.editorial.weekly_social.MediaAssetProcessor.process_featured_image", process
    )
    writer.run()
    assert slot.social_proposal["url"] == url
    writer.write.assert_not_called()
    writer.ed.fetcher.fetch.assert_not_called()
    approve(writer, slot)
    writer.run()
    post = writer.repo.save.call_args.args[1]
    assert post.website_content_id == 57 and post.source_url == url
    assert post.assembled_content.count(url) == 1
    if cached_site == page.website_id:
        assert post.featured_media_id == 91
        writer.ed.fetcher.fetch.assert_not_called()
    else:
        assert post.featured_media_id == 92
        assert writer.ed.fetcher.fetch.call_args.args[0] == url
        assert process.call_args.kwargs["source_url"] == "https://sports.test/cover.jpg"
    writer.ed.image_generation_service.generate_for_website.assert_not_called()
    writer.local_call.assert_called_once()


def test_social_approval_route_checks_csrf_and_original_job_id(app, auth_client, monkeypatch):
    client, csrf = auth_client
    slots = (planned(), planned(2, "backlink_post"))
    for slot in slots:
        slot.generation_state = "awaiting_approval"
        slot.social_proposal = {"title": "Proposed topic"}
    service = planning(*slots)
    app.dependency_overrides[get_editorial_service] = lambda: service.editorial
    monkeypatch.setattr("app.services.editorial.weekly_planning.WeeklyPlanning", lambda _: service)
    url = "/api/v1/editorial/weekly-plans/slots/approve"
    body = {"slots": [{"slot_id": 1, "job_id": 40}, {"slot_id": 2, "job_id": 39}]}
    assert client.post(url, json=body).status_code == 403
    headers = {"X-CSRF-Token": csrf}
    assert client.post(url, json=body, headers=headers).status_code == 409
    service.queue.weekly_batch.assert_not_called()
    body["slots"][1]["job_id"] = 40
    response = client.post(url, json=body, headers=headers)
    assert response.status_code == 202
    assert response.json()["approved"] == 2
    assert [
        call.args[2]["planned_post_ids"] for call in service.queue.weekly_batch.call_args_list
    ] == [[1], [2]]
