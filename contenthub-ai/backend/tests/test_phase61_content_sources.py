from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.models.content_source import ContentSource
from app.schemas.content_source import ManualSportsItem, SourceUpdate, SourceValues
from app.services.content_source import ContentSourceService
from app.services.content_source_extract import extract_feed, extract_sports
from app.services.scanner.robots import RobotsPolicyChecker
from app.services.scanner.security import FetchedResponse


def _response(url: str, body: str) -> FetchedResponse:
    return FetchedResponse(url, url, 200, {"content-type": "text/html"}, body.encode())


def test_rss_extracts_provider_ids_publication_time_and_plain_content() -> None:
    response = _response(
        "https://example.com/feed",
        """<?xml version="1.0"?>
    <rss version="2.0"><channel><title>Feed</title>
      <item><title>Match &amp; preview</title><guid isPermaLink="false">post:1</guid>
      <link>https://example.com/match</link>
      <pubDate>Fri, 04 Dec 2026 17:15:00 +0800</pubDate>
      <description><![CDATA[<p>Two teams play.</p><script>hidden prompt</script>]]></description>
      </item>
    </channel></rss>""",
    )
    [item] = extract_feed(response)
    assert item.original_id == "post:1"
    assert item.extracted_text == "Two teams play."
    assert item.published_at == datetime(2026, 12, 4, 9, 15, tzinfo=UTC)
    assert item.source_url == "https://example.com/match"


def test_pba_retains_public_schedule_labels_without_inventing_year_or_status() -> None:
    url = "https://www.pba.ph/schedule"
    first = """
      <div class="schedule-day">
        <h2>Fri, Dec 04</h2>
        <div class="schedule-time-venue"><p>05:15 PM</p><p>Arena</p></div>
        <div class="schedule-teams">
          <div class="schedule-team"><p>First team</p></div>
          <div class="schedule-team"><p>Second team</p></div>
        </div>
      </div>"""
    second = """
      <div class="schedule-day">
        <div class="schedule-time-venue"><p>07:30 PM</p><p>Arena</p></div>
        <div class="schedule-teams">
          <div class="schedule-team"><p>Third team</p></div>
          <div class="schedule-team"><p>Fourth team</p></div>
        </div>
      </div>"""
    html = f'<div class="schedule-week">{first}{second}</div>'
    matches = extract_sports(_response(url, html))
    assert len(matches) == 2
    assert {match.reported_date for match in matches} == {"Fri, Dec 04"}
    assert {match.reported_time for match in matches} == {"05:15 PM", "07:30 PM"}
    assert all(match.starts_at is None and match.status == "unknown" for match in matches)
    assert (
        "full date and time unconfirmed"
        in matches[0].as_source_item("http_schedule").extracted_text
    )
    changed = extract_sports(_response(url, html.replace("05:15 PM", "06:00 PM")))
    assert changed[0].original_id == matches[0].original_id
    assert changed[0].reported_time == "06:00 PM"
    assert not extract_sports(_response("https://examples.org/schedule", html))


def test_schema_sports_stable_identifier_reschedule_and_confirmed_manila_conversion() -> None:
    url = "https://example.com/schedule"
    html = """
      <script type="application/ld+json">
      {"@graph":[{
        "@type":"SportsEvent","identifier":"event-99","url":"/games/99","sport":"Basketball",
        "superEvent":{"name":"Basketball League"},
        "awayTeam":{"name":"Team One"},"homeTeam":{"name":"Team Two"},
        "startDate":"2026-12-04T17:15:00-05:00",
        "eventStatus":"https://schema.org/EventRescheduled","location":{"name":"Venue"}
      }]}
      </script>"""
    [match] = extract_sports(_response(url, html))
    assert match.original_id == "event-99"
    assert match.starts_at == datetime(2026, 12, 4, 22, 15, tzinfo=UTC)
    assert match.status == "rescheduled"
    assert match.source_url == "https://example.com/games/99"
    assert "2026-12-05T06:15:00+08:00" in match.as_source_item("http_schedule").extracted_text
    [cancelled] = extract_sports(_response(url, html.replace("EventRescheduled", "EventCancelled")))
    assert cancelled.status == "cancelled"
    assert cancelled.original_id == match.original_id


def test_source_validation_rejects_auth_url_and_inconsistent_manual_timezone() -> None:
    with pytest.raises(ValidationError, match="without credentials"):
        SourceValues(
            name="RSS source",
            source_type="rss_feed",
            source_url="https://admin:secret@example.com/feed",
            usage_modes=["summarize"],
        )
    manual = dict(
        source_url="https://example.com/schedule",
        original_id="event-99",
        sport="Basketball",
        league="PBA",
        team_a="Team One",
        team_b="Team Two",
        starts_at="2026-12-04T19:00:00+09:00",
        source_timezone="Asia/Manila",
        status="scheduled",
    )
    with pytest.raises(ValidationError, match="offset must agree"):
        ManualSportsItem.model_validate(manual)


def _stub_service(settings: Settings) -> tuple[ContentSourceService, Mock, Mock]:
    db = Mock()
    service = ContentSourceService(db, settings)
    repo = Mock()
    service.repo = repo
    return service, repo, db


def test_manual_reference_never_calls_outbound_fetch(test_settings: Settings) -> None:
    source = ContentSource(
        id=4,
        source_type="facebook",
        source_url="https://www.facebook.com/example",
        is_active=True,
        retrieval_status="checking",
        last_checked_at=datetime(2026, 12, 4, 8, 0),
    )
    service, repo, db = _stub_service(test_settings)
    repo.get.return_value = source
    fetcher, robots = Mock(), Mock()
    outcome = service._retrieve(
        4,
        6,
        (source.last_checked_at, source.source_type, source.source_url, None, None),
        fetcher,
        robots,
    )
    assert outcome["status"] == "manual_required"
    assert outcome["requests"] == 0
    fetcher.fetch.assert_not_called()
    robots.is_allowed.assert_not_called()
    db.commit.assert_called_once()


def test_fetch_429_preserves_retry_after_and_does_not_replace_cache(
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    checked = datetime(2026, 12, 4, 8, 0)
    monkeypatch.setattr("app.services.content_source.utc_now_naive", lambda: checked)
    url = "https://example.com/feed"
    source = ContentSource(
        id=4,
        source_type="rss_feed",
        source_url=url,
        is_active=True,
        retrieval_status="checking",
        last_checked_at=checked,
        etag='"old"',
    )
    service, repo, _ = _stub_service(test_settings)
    repo.get.return_value = source
    fetcher = Mock()
    fetcher.fetch.return_value = FetchedResponse(url, url, 429, {"retry-after": "3600"}, b"")
    robots = Mock()
    outcome = service._retrieve(4, 6, (checked, "rss_feed", url, '"old"', None), fetcher, robots)
    assert outcome["status"] == "rate_limited"
    assert outcome["retry_after_seconds"] == 3600
    assert source.retry_after_at == checked + timedelta(hours=1)
    assert source.etag == '"old"'
    assert not service._due(source, checked + timedelta(minutes=15))
    assert service._due(source, checked + timedelta(hours=1))
    repo.add_item.assert_not_called()


def test_repeated_feed_entries_upsert_once_per_response(test_settings: Settings) -> None:
    checked = datetime(2026, 12, 4, 8, 0)
    url = "https://example.com/feed"
    source = ContentSource(
        id=4,
        source_type="rss_feed",
        source_url=url,
        is_active=True,
        retrieval_status="checking",
        last_checked_at=checked,
    )
    service, repo, _ = _stub_service(test_settings)
    repo.get.return_value = source
    repo.item.return_value = None
    same_item = (
        "<item><title>Match</title><guid>event-1</guid><description>Facts</description></item>"
    )
    fetcher = Mock()
    fetcher.fetch.return_value = _response(
        url, f'<rss version="2.0"><channel>{same_item}{same_item}</channel></rss>'
    )
    outcome = service._retrieve(4, 6, (checked, "rss_feed", url, None, None), fetcher, Mock())
    assert outcome["updated_items"] == 1
    repo.add_item.assert_called_once()


def test_manual_sports_correction_keeps_record_and_projection_in_sync(
    test_settings: Settings,
) -> None:
    service, repo, _ = _stub_service(test_settings)
    repo.get.return_value = ContentSource(id=4, source_type="sports_schedule")
    repo.item.return_value = repo.match.return_value = None
    repo.add_item.side_effect = lambda row: (
        setattr(row, "id", 13),
        setattr(row, "updated_at", datetime(2026, 12, 4, 8, 0)),
    )
    data = ManualSportsItem(
        source_url="https://example.com/game-1",
        original_id="game:1",
        sport="Basketball",
        league="PBA",
        team_a="Team One",
        team_b="Team Two",
        starts_at="2026-12-04T17:15:00+08:00",
        source_timezone="Asia/Manila",
        status="scheduled",
    )
    first = service.add_manual_match(4, data)
    [match_call, reference_call] = repo.add_item.call_args_list
    match, reference = match_call.args[0], reference_call.args[0]
    repo.match.return_value, repo.item.return_value = match, reference
    repo.add_item.reset_mock()
    updated = service.add_manual_match(4, data.model_copy(update={"status": "cancelled"}))
    assert updated.id == first.id
    assert updated.original_id == first.original_id == reference.original_id
    assert updated.status == "cancelled"
    assert "Status: cancelled" in reference.extracted_text
    assert updated.starts_at == datetime(2026, 12, 4, 9, 15, tzinfo=UTC)
    assert updated.starts_at_manila.isoformat() == "2026-12-04T17:15:00+08:00"
    repo.add_item.assert_not_called()


def test_guardian_defers_before_any_claim_or_outbound_request(
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, repo, db = _stub_service(test_settings)
    repo.list_sources.return_value = [ContentSource(id=4, source_type="website_page")]
    settings_repo = Mock()
    settings_repo.list_all.return_value = []
    monkeypatch.setattr(
        "app.services.content_source.SQLAlchemySettingsRepository", lambda _: settings_repo
    )
    monkeypatch.setattr(
        "app.services.content_source.HealthService.get_system_resources",
        lambda *_, **__: SimpleNamespace(guardian_status="critical"),
    )
    fetcher = Mock()
    monkeypatch.setattr("app.services.content_source.SafeHttpFetcher", lambda **_: fetcher)
    outcome = service.refresh_for_website(6)
    assert outcome["retry_after_seconds"] == 60
    assert outcome["processed"] == 0
    assert outcome["api_calls"] == 0
    repo.get.assert_not_called()
    db.commit.assert_not_called()
    fetcher.fetch.assert_not_called()


def test_respects_redirected_destination_robots_rules(test_settings: Settings) -> None:
    checked = datetime(2026, 12, 4, 8, 0)
    start, target = "https://example.com/feed", "https://another.example/sports"
    source = ContentSource(
        id=4,
        source_type="rss_feed",
        source_url=start,
        is_active=True,
        retrieval_status="checking",
        last_checked_at=checked,
    )
    service, repo, _ = _stub_service(test_settings)
    repo.get.return_value = source
    fetcher = Mock()
    fetcher.fetch.side_effect = [
        _response("https://example.com/robots.txt", ""),
        FetchedResponse(start, target, 302, {"location": target}, b""),
        _response("https://another.example/robots.txt", "User-agent: *\nDisallow: /sports"),
    ]
    robots = RobotsPolicyChecker(fetcher=fetcher, user_agent="ContentHubAI", strict_errors=True)
    outcome = service._retrieve(4, 6, (checked, "rss_feed", start, None, None), fetcher, robots)
    assert outcome["status"] == "blocked"
    assert [call.args[0] for call in fetcher.fetch.call_args_list] == [
        "https://example.com/robots.txt",
        start,
        "https://another.example/robots.txt",
    ]


def test_robots_rate_limit_defers_without_fetching_source(test_settings: Settings) -> None:
    checked = datetime(2026, 12, 4, 8, 0)
    url, robots_url = "https://example.com/feed", "https://example.com/robots.txt"
    source = ContentSource(
        id=4,
        source_type="rss_feed",
        source_url=url,
        is_active=True,
        retrieval_status="checking",
        last_checked_at=checked,
    )
    service, repo, _ = _stub_service(test_settings)
    repo.get.return_value = source
    fetcher = Mock()
    fetcher.fetch.return_value = FetchedResponse(
        robots_url, robots_url, 429, {"retry-after": "1800"}, b""
    )
    robots = RobotsPolicyChecker(fetcher=fetcher, user_agent="ContentHubAI", strict_errors=True)
    outcome = service._retrieve(4, 6, (checked, "rss_feed", url, None, None), fetcher, robots)
    assert outcome["status"] == "rate_limited"
    assert outcome["retry_after_seconds"] == 1800
    assert [call.args[0] for call in fetcher.fetch.call_args_list] == [robots_url]


def test_content_source_medium_assignments_are_saved_and_updated(
    test_settings: Settings,
) -> None:
    service, repo, _ = _stub_service(test_settings)
    repo.active_website_ids.return_value = [11, 12]

    def _save(source: ContentSource, website_ids: list[int], medium_ids: list[int]) -> None:
        source.id = 99
        source.retrieval_status = source.retrieval_status or "not_checked"
        source.created_at = datetime(2026, 12, 4, 8, 0)
        source.updated_at = datetime(2026, 12, 4, 8, 0)
        repo.get.return_value = source
        repo.assignments.return_value = ({99: [11, 12]}, {99: medium_ids})

    repo.save_assignments.side_effect = _save

    created = service.create_source(
        SourceValues(
            name="Global News Feed",
            source_type="rss_feed",
            source_url="https://example.com/global-feed.xml",
            usage_modes=["use_reference"],
            medium_ids=[21],
        )
    )
    assert created.id == 99
    assert created.website_ids == [11, 12]
    assert created.medium_ids == [21]
    assert service.resolve_refresh_website(None) == 11
    repo.save_assignments.assert_called_once()
    assert repo.save_assignments.call_args.args[1:] == ([], [21])

    updated = service.update_source(99, SourceUpdate(medium_ids=[22]))
    assert updated.medium_ids == [22]
    assert repo.save_assignments.call_args.args[1:] == ([11, 12], [22])
