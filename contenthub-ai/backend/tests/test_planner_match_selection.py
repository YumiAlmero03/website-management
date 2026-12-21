from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from app.core.dependencies import get_publisher_registry
from app.core.exceptions import ConflictError, ValidationAppError
from app.models.base import utc_now_naive
from app.repositories.editorial_repo import SQLAlchemyEditorialRepository
from app.schemas.publishing import SchedulePostRequest
from app.services.editorial.random_post_copy import build_random_localai_prompts
from app.services.match_eligibility import (
    MANILA,
    MATCH_REVIEW_MESSAGE,
    eligible_match,
    first_eligible_start,
    match_reference,
)
from app.services.mediums import MediumService
from app.services.publishers.registry import PublisherAdapterRegistry
from app.services.publishing_service import PublishingService
from tests.test_editorial_backlink_cap_and_brand_keyphrases import _make_service, _medium, _site
from tests.test_phase4_publishing import (
    _build_pub_service,
    _create_connected_profile,
    _create_website,
    _ok_fb_handler,
    _seed_post_with_approvals,
)


def _slot(day: int) -> datetime:
    return datetime(2026, 12, day, 9, tzinfo=MANILA).astimezone(UTC).replace(tzinfo=None)


def _fixture(match_id: int, day: int) -> SimpleNamespace:
    return SimpleNamespace(
        id=match_id, source_id=3, original_id=str(match_id),
        source_url="https://example.org/games",
        title=f"Lions vs. Tigers {match_id}", extracted_text="League: PBA",
        content_hash=f"version-{match_id}", status="scheduled",
        starts_at=_slot(day), retrieved_at=utc_now_naive(), retrieval_method="http_schedule",
    )


def test_weekly_plan_selects_per_slot_and_retries_only_on_explicit_edit(monkeypatch):
    site = _site()
    medium = _medium(1, "Sports", "wordpress_com")
    service, repo = _make_service([site], [medium], [])
    source = SimpleNamespace(
        id=3, name="Official Schedule", source_type="sports_schedule",
        usage_modes=["use_reference"], instructions="Preview this match.",
    )
    fixtures = [_fixture(1, 15), _fixture(2, 16), _fixture(3, 18), _fixture(4, 19)]
    observed = []

    def available(_source_ids, _medium_id, _cutoff, *, publication_at):
        observed.append(publication_at)
        return [
            item for item in fixtures
            if eligible_match(item, publication_at, now=_slot(14))
        ]

    monkeypatch.setattr(repo, "medium_sources", lambda *_args: [source])
    monkeypatch.setattr(repo, "available_source_items", available, raising=False)
    monkeypatch.setattr(
        service, "_request_localai_random_ideas", lambda *_args, **_kwargs: []
    )
    planned = service._plan_weekly_editorial_medium(
        medium=medium, post_type="random_post", sites=[site],
        slots=[(datetime(2026, 12, day, tzinfo=MANILA), 0) for day in (15, 18, 19)],
        start=_slot(14), end=_slot(20), begin=_slot(14), week_tag="2026-W51",
        settings_map={1: {"publication_times": ["09:00"], "default_article_length": 1200}},
        approved_map={}, user_id=1, skipped_reasons=[], occupied=set(),
    )
    assert planned == 3
    assert observed == [_slot(15), _slot(18), _slot(19)]
    first, friday, waiting = repo.topics
    assert first.source_item_id == 2
    assert first.brief_json["match_content_hash"] == fixtures[1].content_hash
    assert friday.source_item_id == 4
    assert waiting.status == "awaiting_source_update"
    assert waiting.source_item_id is None
    assert waiting.title == "Awaiting Source Update"

    monkeypatch.setattr(
        repo, "get_topic", lambda _, topic_id, **_kw: repo.topics[topic_id - 1], raising=False
    )
    monkeypatch.setattr(
        repo, "update_topic", lambda topic, data: vars(topic).update(data) or topic, raising=False
    )
    with pytest.raises(ConflictError):
        service.update_topic(site.id, waiting.id, {"status": "planned"})
    fixtures.append(_fixture(5, 20))
    monkeypatch.setattr(service, "_request_localai_random_ideas", Mock(side_effect=AssertionError))
    refreshed = service.update_topic(site.id, waiting.id, {"status": "planned"})
    assert refreshed.status == "planned"
    assert refreshed.source_item_id == 5
    assert refreshed.title == fixtures[-1].title
    assert refreshed.brief_json["match_content_hash"] == fixtures[-1].content_hash

    monkeypatch.setattr(
        repo, "topic_reference_is_current",
        lambda topic, *, publication_at: eligible_match(
            fixtures[topic.source_item_id - 1], publication_at, now=_slot(14)
        ),
        raising=False,
    )
    with pytest.raises(ConflictError):
        service.update_topic(
            site.id, first.id, {"target_publish_at": _slot(16).replace(tzinfo=UTC)}
        )
    assert first.target_publish_at == _slot(15)


@pytest.mark.parametrize("league", ["PBA", "NBA"])
def test_match_revalidation_blocks_changes_removed_fixtures_and_stale_data(league, monkeypatch):
    item = _fixture(1, 16)
    item.league = league
    item.starts_at = first_eligible_start(_slot(15))
    monkeypatch.setattr(
        "app.services.match_eligibility.utc_now", lambda: _slot(14).replace(tzinfo=UTC)
    )
    item.retrieved_at = _slot(14)
    db = Mock()
    db.get.return_value = db.scalar.return_value = item
    repo = SQLAlchemyEditorialRepository(db)
    source = SimpleNamespace(source_type="sports_schedule", last_success_at=_slot(14))
    monkeypatch.setattr(repo, "medium_sources", lambda *_args: [source])
    pinned = match_reference(item)
    assert repo.match_reference_is_current(pinned, 1, 2, _slot(15))
    assert not repo.match_reference_is_current(pinned, 1, 2, _slot(16))
    for status in ("cancelled", "completed", "postponed", "unknown"):
        item.status = status
        assert not repo.match_reference_is_current(pinned, 1, 2, _slot(15))
    item.status = "rescheduled"
    item.content_hash = "new time"
    assert not repo.match_reference_is_current(pinned, 1, 2, _slot(15))
    confirmed = match_reference(item)
    assert repo.match_reference_is_current(confirmed, 1, 2, _slot(15))
    source.last_success_at = _slot(14) + timedelta(minutes=1)
    assert not repo.match_reference_is_current(confirmed, 1, 2, _slot(15))
    item.retrieval_method = "manual"
    item.retrieved_at = _slot(14) - timedelta(days=8)
    assert not repo.match_reference_is_current(confirmed, 1, 2, _slot(15))
    item.starts_at = None
    item.retrieved_at = _slot(14)
    assert not repo.match_reference_is_current(confirmed, 1, 2, _slot(15))


def test_schedule_only_source_cannot_generate_unscheduled_placeholders(monkeypatch):
    medium = _medium(1, "Sports")
    planner, repo = _make_service([_site()], [medium], [])
    monkeypatch.setattr(repo, "medium_sources", lambda *_: [SimpleNamespace(
        id=3, name="League", source_type="sports_schedule",
    )])
    monkeypatch.setattr(repo, "list_opportunities", lambda *_a, **_kw: [], raising=False)
    monkeypatch.setattr(planner, "_call_localai_topics", Mock(side_effect=AssertionError))
    assert planner._gather_random_candidates(
        1, None, medium, 1, {}, week_tag="2026-W51",
    ) == []
    suggestions = planner.suggest_topics(1, medium_id=1, post_type="random_post")
    assert suggestions["items"] == []
    assert "publication date" in suggestions["message"]


def test_random_copy_uses_content_instructions_separately_from_fetching():
    source = SimpleNamespace(
        id=3, name="League", source_type="sports_schedule",
        instructions="Preview the confirmed matchup.", record_fetch_instructions="Extract JSON.",
        platform_instructions={"facebook": "Ask fans for their predictions."},
    )
    _, prompt = build_random_localai_prompts(
        SimpleNamespace(category="social", platform_key="facebook"), [_fixture(3, 16)],
        source_map={3: source}, is_items=True,
    )
    assert source.instructions in prompt
    assert source.platform_instructions["facebook"] in prompt
    assert source.record_fetch_instructions not in prompt


def test_existing_waiting_blog_is_readable_and_rescheduling_revalidates_evidence(monkeypatch):
    site = _site()
    service, repo = _make_service([site], [], [])
    topic = SimpleNamespace(
        id=8, status="awaiting_source_update", target_publish_at=_slot(15), brief_json={},
        article_type="article",
    )
    article = SimpleNamespace(
        id=2, topic=topic, status="awaiting_source_update", website_id=site.id,
        title="PBA preview", focus_keyphrase="PBA games",
        blog_generation_json={"references": [{
            "source_kind": "sports_schedule",
            "facts": {"starts_at_utc": _slot(16).isoformat(), "status": "scheduled"},
        }]},
    )
    monkeypatch.setattr(repo, "get_topic", lambda *_args, **_kw: topic, raising=False)
    monkeypatch.setattr(repo, "get_article_for_topic", lambda *_args: article, raising=False)
    assert service.create_article(site.id, topic.id, user_id=1) is article
    with pytest.raises(ConflictError, match="Review the match"):
        service.update_topic(
            site.id, topic.id, {"target_publish_at": _slot(16).replace(tzinfo=UTC)}
        )
    assert topic.target_publish_at == _slot(15)
    monkeypatch.setattr(repo, "get_article_for_topic", lambda *_args: None)
    with pytest.raises(ConflictError):
        service.create_article(site.id, topic.id, user_id=1)


def test_weekly_social_post_uses_its_own_planned_quota(monkeypatch):
    service = object.__new__(PublishingService)
    service.post_repo = Mock()
    service.profile_repo = Mock()
    service.profile_repo.medium_block_reason.return_value = None
    mediums = Mock()
    mediums.resolve_social_medium.return_value = SimpleNamespace(id=5)
    mediums.repo.reservation_by_key.return_value = SimpleNamespace(id=8, status="planned")
    monkeypatch.setattr(service, "_medium_service", lambda: mediums)
    post = SimpleNamespace(
        id=4, status="approved", website_id=2, dedupe_key="test", scheduled_for=_slot(15),
        target_url_with_utm=None, source_url=None, website_content_id=None,
    )
    target = dict(post=post, profile=SimpleNamespace(id=9, medium_id=5), platform=Mock())
    assert service._preflight_medium_reason(**target, external=True) is None
    mediums.check_quota.assert_called_once_with(
        5, 2, "random_post", _slot(15),
        exclude_key_prefix="social:4:", exclude_reservation_id=8, social_profile_id=9,
    )
    service._reserve_social_medium_slot(
        **target, scheduled_at=_slot(15), planned=True, key_suffix="sched:test",
    )
    mediums.cancel_reservations_for_prefix.assert_any_call(
        5, "weekly_social:test", commit=False,
    )
    mediums.reserve.assert_called_once()
    assert mediums.reserve.call_args.kwargs["social_profile_id"] == 9


def test_ordinary_blog_approval_and_manual_recording_check_the_pinned_match(monkeypatch):
    service, repo = _make_service([_site()], [], [])
    topic = SimpleNamespace(
        id=8, status="approved", target_publish_at=_slot(15), brief_json={}, article_type="article",
    )
    article = SimpleNamespace(
        id=9, website_id=1, topic_id=topic.id, topic=topic, status="draft",
        title="PBA preview", focus_keyphrase="PBA games",
        blog_generation_json={"references": [{
            "source_kind": "sports_schedule",
            "facts": {"starts_at_utc": _slot(16).isoformat(), "status": "scheduled"},
        }]},
    )
    check = Mock(return_value=False)
    monkeypatch.setattr(repo, "get_article", lambda *_a, **_kw: article, raising=False)
    monkeypatch.setattr(repo, "get_topic", lambda *_a, **_kw: topic, raising=False)
    monkeypatch.setattr(repo, "list_publication_records", lambda _: [], raising=False)
    monkeypatch.setattr(repo, "match_reference_is_current", check, raising=False)
    save = Mock()
    monkeypatch.setattr(repo, "save_article", save, raising=False)
    monkeypatch.setattr("app.services.editorial.editorial_service.utc_now_naive", lambda: _slot(14))
    with pytest.raises(ConflictError, match="Review the match"):
        service.approve_article(1, article.id, user_id=1)
    assert check.call_args.args[-1] == _slot(15).replace(tzinfo=UTC)
    article.status = "approved"
    with pytest.raises(ConflictError, match="Review the match"):
        service.record_manual_publication(1, article.id, "https://example.com/pba", user_id=1)
    assert check.call_count == 2
    assert save.call_args.args[1] == {"status": "needs_review"}


def test_saving_empty_blog_keeps_source_retry_available(monkeypatch):
    service, repo = _make_service([_site()], [], [])
    article = SimpleNamespace(
        id=5, title="PBA preview", status="awaiting_source_update",
        body_html="", body_markdown="", blog_generation_json={"issues": [MATCH_REVIEW_MESSAGE]},
    )
    monkeypatch.setattr(repo, "get_article", lambda *_a, **_kw: article, raising=False)
    monkeypatch.setattr(
        repo, "save_article",
        lambda article, data, **_kw: vars(article).update(data) or article, raising=False,
    )
    data = {"title": "PBA games this week", "status": "draft", "body_html": "<p></p>"}
    saved = service.save_article(1, article.id, data, user_id=1)
    assert saved.status == "awaiting_source_update"
    assert saved.blog_generation_json["issues"] == [MATCH_REVIEW_MESSAGE]
    data["body_html"] = "<p>Manually edited copy.</p>"
    assert service.save_article(1, article.id, data, user_id=1).status == "needs_review"


def test_social_reschedule_and_worker_block_invalid_matches_before_publish(
    app, auth_client, test_settings, db_diagnostic_ok, memory_repos, monkeypatch,
):
    client, csrf = auth_client
    app.dependency_overrides[get_publisher_registry] = lambda: PublisherAdapterRegistry(
        settings=test_settings, transport=httpx.MockTransport(_ok_fb_handler),
    )
    site = _create_website(client, csrf)
    profile = _create_connected_profile(
        client, csrf, memory_repos, site["id"], platform_key="facebook", profile_name="Sports",
    )
    memory_repos["social_profiles"].update(profile["id"], {"medium_id": 5})
    _, post = _seed_post_with_approvals(memory_repos, website_id=site["id"], profile=profile)
    reference = match_reference(_fixture(1, 16))
    post.match_reference = reference
    monkeypatch.setattr(memory_repos["social_posts"], "db", Mock(), raising=False)
    current = Mock(return_value=True)
    monkeypatch.setattr(SQLAlchemyEditorialRepository, "match_reference_is_current", current)
    outbound = Mock(side_effect=AssertionError("Unexpected external publication"))
    worker = _build_pub_service(
        test_settings=test_settings, memory_repos=memory_repos,
        db_diagnostic_ok=db_diagnostic_ok, transport=httpx.MockTransport(outbound),
    )
    scheduled = utc_now_naive() + timedelta(hours=1)
    worker.schedule_post(
        post.id, SchedulePostRequest(scheduled_at=scheduled.replace(tzinfo=UTC)),
        user_id=1, ip_address=None,
    )
    current.assert_called_with(reference, site["id"], 5, scheduled)
    job = memory_repos["publishing"].get_active_job_for_post(post.id)
    current.return_value = False
    moved = scheduled + timedelta(days=1)
    with pytest.raises(ValidationAppError, match="Review the match"):
        worker.schedule_post(
            post.id, SchedulePostRequest(scheduled_at=moved.replace(tzinfo=UTC)),
            user_id=1, ip_address=None,
        )
    current.assert_called_with(reference, site["id"], 5, moved)
    assert job.scheduled_at == scheduled
    job.available_at = job.scheduled_at = utc_now_naive() - timedelta(minutes=1)
    result = worker.execute_job(job.id)
    assert result.status == "failed"
    assert MATCH_REVIEW_MESSAGE in result.error_message
    assert post.status == "needs_review"
    assert post.approved_revision_id is None
    outbound.assert_not_called()


def test_manual_completion_rechecks_match_before_transition(monkeypatch):
    service = MediumService(Mock())
    service.repo = Mock()
    service.repo.manual_task.return_value = (Mock(), SimpleNamespace(id=7, medium_id=9))
    service.repo.reservation.return_value = SimpleNamespace(
        id=7, website_id=1, status="reserved", scheduled_at=_slot(15),
    )
    reference = match_reference(_fixture(1, 16))
    service.repo.manual_task_by_reservation.return_value = SimpleNamespace(
        match_reference=reference,
    )
    monkeypatch.setattr(service, "_medium", lambda *_a, **_kw: (SimpleNamespace(id=9), Mock()))
    monkeypatch.setattr("app.services.mediums.utc_now_naive", lambda: _slot(16))
    current = Mock(return_value=False)
    monkeypatch.setattr(SQLAlchemyEditorialRepository, "match_reference_is_current", current)
    transition = Mock()
    monkeypatch.setattr(service, "transition_reservation", transition)
    with pytest.raises(ConflictError):
        service.finish_manual_task(3, completed=True)
    current.assert_called_once_with(reference, 1, 9, _slot(16))
    transition.assert_not_called()
