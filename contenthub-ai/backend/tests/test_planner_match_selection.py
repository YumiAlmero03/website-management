from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core.exceptions import ConflictError
from app.models.base import utc_now_naive
from app.repositories.editorial_repo import SQLAlchemyEditorialRepository
from app.services.editorial.editorial_service import EditorialService
from app.services.match_eligibility import (
    MANILA,
    eligible_match,
    first_eligible_start,
    match_reference,
)
from tests.test_editorial_backlink_cap_and_brand_keyphrases import _make_service, _medium, _site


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
        service.update_topic(site.id, first.id, {"target_publish_at": _slot(16).replace(tzinfo=UTC)})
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


def test_schedule_only_source_cannot_generate_unscheduled_placeholders():
    repo = SimpleNamespace(medium_sources=lambda *_: [SimpleNamespace(
        id=3, name="League", source_type="sports_schedule",
    )])
    planner = EditorialService(
        settings=SimpleNamespace(), website_repo=Mock(), content_repo=Mock(), keyword_repo=Mock(),
        editorial_repo=repo, fetcher=Mock(),
    )
    assert planner._gather_random_candidates(
        1, None, _medium(1, "Sports"), 1, {}, week_tag="2026-W51",
    ) == []
