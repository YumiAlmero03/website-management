from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest

from app.config import Settings
from app.models.content_source import ContentSource, ContentSourceItem, SportsScheduleItem
from app.schemas.content_source import SourceUpdate
from app.services import content_source
from app.services.automation import _active_key
from app.services.content_source import ContentSourceService
from app.services.content_source_ai import SourceExtraction
from app.services.content_source_extract import ExtractedMatch
from app.services.scanner.security import FetchedResponse

URL = "https://example.org/schedule"
NOW = datetime(2026, 12, 14, 8)
MATCH = ExtractedMatch(
    URL, "event:first", "Basketball", "NBA", "Team A", "Team B",
    datetime(2026, 12, 15, 16, tzinfo=UTC), "UTC", "scheduled", None,
)


@pytest.fixture
def service(test_settings: Settings) -> ContentSourceService:
    instance = ContentSourceService(Mock(), test_settings)
    repo = instance.repo = Mock()
    source = ContentSource(
        id=5, name="Schedule", source_type="sports_schedule", source_url=URL, is_active=True,
        last_checked_at=NOW, retrieval_status="ok", record_fetch_instructions="Get teams.",
        instructions="Write a preview.", platform_instructions={}, usage_modes=["extract_schedule"],
        created_at=NOW, updated_at=NOW, refresh_interval_minutes=1440, etag="old",
    )
    repo.assignments.return_value = ({5: [6]}, {5: []})
    repo.get.return_value = source
    repo.list_sources.return_value = [source, ContentSource(id=13)]
    items: list[ContentSourceItem] = []
    matches: list[SportsScheduleItem] = []

    def add(row: ContentSourceItem | SportsScheduleItem) -> None:
        row.id = 10
        row.updated_at = NOW
        (items if isinstance(row, ContentSourceItem) else matches).append(row)

    repo.add_item.side_effect = add
    repo.item.side_effect = lambda _, key: next((i for i in items if i.identity_hash == key), None)
    repo.match.side_effect = lambda _, key: next(
        (m for m in matches if m.identity_hash == key), None
    )
    repo.matching_teams.return_value = matches
    repo.list_matches.return_value = matches
    repo.list_items.return_value = items
    repo.current_sports_items.return_value = items
    repo.match_projections.side_effect = lambda *_: {i.identity_hash: i for i in items}
    return instance


def test_edit_fetching_instructions_keeps_writing_instructions(service) -> None:
    saved = service.update_source(5, SourceUpdate(record_fetch_instructions="Get venues."))
    assert saved.record_fetch_instructions == "Get venues."
    assert saved.instructions == "Write a preview."
    assert saved.last_checked_at is None
    assert service.repo.get(5).etag is None


def test_targeted_refresh_uses_localai_even_when_not_due(service, monkeypatch) -> None:
    monkeypatch.setattr(content_source, "utc_now_naive", lambda: NOW)
    monkeypatch.setattr(service, "_resources_ready", lambda: True)
    source = service.repo.get(5)
    fetcher = Mock()
    fetcher.fetch.return_value = FetchedResponse(URL, URL, 200, {}, b"Team A vs Team B")
    monkeypatch.setattr(content_source, "SafeHttpFetcher", lambda **_: fetcher)
    monkeypatch.setattr(content_source, "RobotsPolicyChecker", lambda **_: Mock())
    extract = Mock(return_value=SourceExtraction(matches=[MATCH, MATCH], invalid=1))
    monkeypatch.setattr(content_source, "extract_with_localai", extract)
    result = service.refresh_for_website(6, source_ids={5}, force=True, use_localai=True)
    assert result["processed"] == 1
    assert result["sources"][0]["status"] == "partial"
    assert extract.call_args.kwargs["instructions"] == "Get teams."
    assert extract.call_args.args[0].content == b"Team A vs Team B"
    assert source.last_refresh_counts == {
        "retrieved": 3, "added": 1, "updated": 0, "skipped": 1, "invalid": 1,
    }
    [stored] = service.repo.list_items(5, 10)
    assert stored.structured_data["match_date"] == "2026-12-16"
    assert stored.structured_data["match_time"] == "00:00:00"
    assert stored.structured_data["venue"] is None
    assert stored.structured_data["external_match_id"] is None
    assert service.list_sports(5)[0].structured_data == stored.structured_data
    original_hash = stored.content_hash
    later = NOW + timedelta(hours=1)
    monkeypatch.setattr(content_source, "utc_now_naive", lambda: later)
    extract.return_value = SourceExtraction(matches=[MATCH])
    service.refresh_for_website(6, source_ids={5}, force=True, use_localai=True)
    assert source.last_refresh_counts["skipped"] == 1
    assert stored.content_hash == original_hash and stored.retrieved_at == later
    extract.return_value = SourceExtraction(error="LocalAI returned invalid JSON.", invalid=1)
    outcome = service.refresh_for_website(6, source_ids={5}, force=True, use_localai=True)
    assert outcome["failed"] == 1
    assert source.retrieval_message == "LocalAI returned invalid JSON."
    assert source.last_success_at == later and stored.content_hash == original_hash
    assert len(service.repo.list_items(5, 10)) == 1
    assert _active_key("content_source_refresh", 6, False, {"source_id": 5}) != _active_key(
        "content_source_refresh", 6, False, {"source_id": 13}
    )
    source.retry_after_at = later + timedelta(hours=1)
    assert not service._due(source, later, force=True)
    source.retry_after_at = None
    source.retrieval_status = "checking"
    assert not service._due(source, later, force=True)


def test_reschedule_promotes_official_identity_without_duplicates(service) -> None:
    def save(*rows: ExtractedMatch) -> Counter:
        counts = Counter()
        service._save_records(service.repo.get(5), NOW, [], list(rows), counts, "localai_schedule")
        return counts

    assert save(MATCH)["added"] == 1
    [item] = service.repo.list_items(5, 10)
    original_hash = item.content_hash
    moved = replace(
        MATCH, original_id="event:second", starts_at=MATCH.starts_at + timedelta(days=4),
        team_a=MATCH.team_b, team_b=MATCH.team_a, status="rescheduled",
    )
    assert save(moved)["updated"] == 1
    assert item.content_hash != original_hash
    official = replace(moved, original_id="league-id-25")
    counts = save(moved, official)
    assert counts["updated"] == counts["skipped"] == 1
    assert item.structured_data["external_match_id"] == "league-id-25"
    assert save(replace(official, status="cancelled"))["updated"] == 1
    assert item.structured_data["match_status"] == "cancelled"
    assert len(service.repo.list_items(5, 10)) == len(service.repo.list_matches(5, 10)) == 1


def test_legacy_partial_schedule_labels_keep_separate_games_after_refresh(service) -> None:
    rows = [
        replace(
            MATCH, league="PBA", original_id=f"pba:{index}", status="unknown", starts_at=None,
            source_timezone=None, reported_time="07:00 PM", reported_date=label,
        )
        for index, label in enumerate(("Wed, Dec 16", "Fri, Dec 18"))
    ]
    source = service.repo.get(5)
    service._save_records(source, NOW, [], rows, Counter(), "http_schedule")
    incoming = [
        replace(row, original_id=f"event:{index}", reported_date=row.reported_date[5:])
        for index, row in enumerate(rows)
    ]
    counts = Counter()
    service._save_records(source, NOW, [], incoming, counts, "localai_schedule")
    assert counts["added"] == 0
    assert len(service.repo.list_matches(5, 10)) == 2
    assert all(i.structured_data["match_date"] is None for i in service.repo.list_items(5, 10))


def test_repeated_pair_preserves_separate_meetings_and_manual_verification(service) -> None:
    second = replace(MATCH, original_id="event:two", starts_at=MATCH.starts_at + timedelta(days=2))
    source = service.repo.get(5)
    service._save_records(source, NOW, [], [MATCH, second], Counter(), "localai_schedule")
    service._upsert_match(5, replace(MATCH, venue="Arena"), method="manual", now=NOW)
    counts = Counter()
    service._save_records(source, NOW, [], [second, MATCH], counts, "localai_schedule")
    assert counts["skipped"] == 2
    assert len(service.repo.list_matches(5, 10)) == 2
    assert service.repo.list_matches(5, 10)[0].venue == "Arena"


def test_schedule_renders_only_when_needed_and_clears_shell_validators(service, monkeypatch):
    browser = Mock()
    browser.render_html.return_value = "<html>Dec 16 08:00 Team A vs Team B</html>"
    monkeypatch.setattr(content_source, "PlaywrightFallbackAdapter", lambda **_: browser)
    fetcher = Mock()
    shell = FetchedResponse(
        URL, URL, 200, {"content-type": "text/html"},
        b"<html><h1>Fixtures</h1><script src='app.js'></script></html>", etag="shell",
    )
    fetcher.fetch.return_value = shell
    result = service._fetch_source(URL, None, None, fetcher, Mock(), Counter(), schedule=True)
    assert "Team A" in result.text and result.etag is None
    fetcher.fetch.return_value = replace(shell, content=b"<html>Dec 16 08:00 Team A</html>")
    service._fetch_source(URL, None, None, fetcher, Mock(), Counter(), schedule=True)
    browser.render_html.assert_called_once()
