from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

import feedparser
from bs4 import BeautifulSoup, Tag

from app.schemas.content_source import SportsStatus, public_http_url
from app.services.scanner.security import FetchedResponse

MANILA = ZoneInfo("Asia/Manila")
MAX_SOURCE_ITEMS = 50
MAX_SPORTS_ITEMS = 200


@dataclass(frozen=True)
class ExtractedItem:
    source_url: str
    original_id: str | None
    title: str
    extracted_text: str
    published_at: datetime | None
    retrieval_method: str


@dataclass(frozen=True)
class ExtractedMatch:
    source_url: str
    original_id: str
    sport: str
    league: str
    team_a: str
    team_b: str
    starts_at: datetime | None
    source_timezone: str | None
    status: SportsStatus
    venue: str | None
    reported_date: str | None = None
    reported_time: str | None = None

    def as_source_item(self, retrieval_method: str) -> ExtractedItem:
        title = f"{self.team_a} vs. {self.team_b}"
        facts = [f"Sport: {self.sport}", f"League: {self.league}", f"Status: {self.status}"]
        if self.starts_at:
            facts.append(f"Philippine start time: {self.starts_at.astimezone(MANILA).isoformat()}")
        elif self.reported_date or self.reported_time:
            reported = " ".join(part for part in (self.reported_date, self.reported_time) if part)
            facts.append(f"Source lists {reported}; full date and time unconfirmed")
        if self.source_timezone:
            facts.append(f"Source timezone: {self.source_timezone}")
        if self.venue:
            facts.append(f"Venue: {self.venue}")
        return ExtractedItem(
            self.source_url, self.original_id, title, "\n".join(facts), None, retrieval_method
        )


def digest(*parts: Any) -> str:
    encoded = json.dumps(parts, default=str, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    return sha256(encoded).hexdigest()


def _plain(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    if "<" in value:
        soup = BeautifulSoup(value, "html.parser")
        for tag in soup.select("script,style,noscript,template"):
            tag.decompose()
        value = soup.get_text(" ", strip=True)
    return " ".join(value.split())[:limit]


def _clean_url(value: Any, base: str, *, fallback: bool = True) -> str | None:
    if isinstance(value, str) and value.strip():
        try:
            return public_http_url(urljoin(base, value.strip()))
        except ValueError:
            pass
    return base if fallback else None


def _original_id(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("value")
    if isinstance(value, int):
        value = str(value)
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    return value if len(value) <= 255 else f"sha256:{digest(value)}"


def _aware_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        result = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return result if result.utcoffset() is not None else None


def extract_feed(response: FetchedResponse) -> list[ExtractedItem]:
    feed = feedparser.parse(response.content, resolve_relative_uris=False)
    items: list[ExtractedItem] = []
    for entry in feed.entries[:MAX_SOURCE_ITEMS]:
        title = _plain(entry.get("title"), 500)
        summary = _plain(entry.get("summary"), 12000)
        if not title or not (summary or entry.get("link")):
            continue
        link = _clean_url(entry.get("link"), response.final_url, fallback=False)
        original_id = _original_id(entry.get("id") or entry.get("guid"))
        # A feed can omit both a link and a GUID. Deduplicate repeated exact work in that case.
        if link is None and original_id is None:
            original_id = f"feed:{digest(title, summary, entry.get('published'))}"
        published = entry.get("published_parsed")
        try:
            published_at = datetime(*published[:6], tzinfo=UTC) if published else None
        except ValueError:
            published_at = None
        items.append(
            ExtractedItem(
                link or response.final_url, original_id, title, summary, published_at, "rss"
            )
        )
    return items


def extract_website(response: FetchedResponse) -> list[ExtractedItem]:
    soup = BeautifulSoup(response.text, "html.parser")
    for node in soup.select("script,style,noscript,template,nav,footer,aside,form"):
        node.decompose()
    title = soup.select_one("h1, title")
    article = soup.select_one("article, main, [role=main]") or soup.body
    text = _plain(article.get_text(" ", strip=True), 12000) if article else ""
    name = _plain(title.get_text(" ", strip=True), 500) if title else ""
    if not name or not text:
        return []
    published = soup.select_one('meta[property="article:published_time"]')
    date = _aware_datetime(published.get("content")) if published else None
    return [ExtractedItem(response.final_url, None, name, text, date, "http_html")]


def _event_nodes(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, list):
        for child in value:
            yield from _event_nodes(child)
    elif isinstance(value, dict):
        types = value.get("@type")
        types = types if isinstance(types, list) else [types]
        if any(str(kind).rsplit("/", 1)[-1] == "SportsEvent" for kind in types):
            yield value
        elif "@graph" in value:
            yield from _event_nodes(value["@graph"])
        for field in ("itemListElement", "item", "subEvent", "mainEntity"):
            if field in value:
                yield from _event_nodes(value[field])


def _schema_name(value: Any, limit: int) -> str:
    return _plain(value.get("name") if isinstance(value, dict) else value, limit)


def _schema_status(value: Any) -> SportsStatus:
    key = value.rsplit("/", 1)[-1] if isinstance(value, str) else ""
    statuses: dict[str, SportsStatus] = {
        "EventScheduled": "scheduled",
        "EventRescheduled": "scheduled",
        "EventPostponed": "postponed",
        "EventCancelled": "cancelled",
    }
    return statuses.get(key, "unknown")


def _schema_event(event: dict[str, Any], base: str) -> ExtractedMatch | None:
    away_team = _schema_name(event.get("awayTeam"), 200)
    home_team = _schema_name(event.get("homeTeam"), 200)
    sport = _schema_name(event.get("sport"), 80)
    league = _schema_name(event.get("league") or event.get("superEvent"), 100)
    if (
        not all((away_team, home_team, sport, league))
        or away_team.casefold() == home_team.casefold()
    ):
        return None
    url = _clean_url(event.get("url"), base, fallback=False)
    original_id = _original_id(event.get("identifier") or event.get("@id") or url)
    date = event.get("startDate")
    starts_at = _aware_datetime(date)
    if not original_id:
        if not date:
            return None
        original_id = f"event:{digest(league, away_team.casefold(), home_team.casefold(), date)}"
    timezone = starts_at.tzname() if starts_at else None
    return ExtractedMatch(
        url or base,
        original_id,
        sport,
        league,
        away_team,
        home_team,
        starts_at,
        timezone,
        _schema_status(event.get("eventStatus")),
        _schema_name(event.get("location"), 255) or None,
        reported_date=_plain(date, 100) or None,
    )


def _pba_matches(soup: BeautifulSoup, base: str) -> Iterator[ExtractedMatch]:
    for week in soup.select(".schedule-week"):
        date_label = ""
        full_date = ""
        for day in week.select(".schedule-day"):
            heading = day.find("h2", recursive=False)
            if heading:
                date_label = heading.get_text(" ", strip=True)
                time_tag = heading.find("time")
                full_date = (
                    _plain(time_tag.get("datetime"), 32) if isinstance(time_tag, Tag) else ""
                )
            times = day.select(".schedule-time-venue p")
            teams = day.select(".schedule-teams .schedule-team p")
            if len(teams) != 2 or not times or not date_label:
                continue
            team_a, team_b = (_plain(team.get_text(" ", strip=True), 200) for team in teams)
            if not team_a or not team_b or team_a.casefold() == team_b.casefold():
                continue
            time_label = _plain(times[0].get_text(" ", strip=True), 40)
            if not time_label:
                continue
            venue = _plain(times[1].get_text(" ", strip=True), 255) if len(times) > 1 else None
            provider_id = _original_id(day.get("data-game-id"))
            original_id = (
                provider_id
                or f"pba:{digest(full_date or date_label, team_a.casefold(), team_b.casefold())}"
            )
            starts_at = None
            if full_date:
                try:
                    starts_at = datetime.strptime(f"{full_date} {time_label}", "%Y-%m-%d %I:%M %p")
                except ValueError:
                    pass
                else:
                    starts_at = starts_at.replace(tzinfo=MANILA)
            yield ExtractedMatch(
                base,
                original_id,
                "Basketball",
                "PBA",
                team_a,
                team_b,
                starts_at,
                "Asia/Manila",
                "unknown",
                venue,
                date_label,
                time_label,
            )


def extract_sports(response: FetchedResponse) -> list[ExtractedMatch]:
    soup = BeautifulSoup(response.text, "html.parser")
    events = []
    for script in soup.select('script[type="application/ld+json"]')[:40]:
        try:
            payload = json.loads(script.string or "")
            for event in _event_nodes(payload):
                if match := _schema_event(event, response.final_url):
                    events.append(match)
                    if len(events) >= MAX_SPORTS_ITEMS:
                        return events
        except (ValueError, RecursionError):
            continue
    if events:
        return events
    parsed = urlsplit(response.final_url)
    if parsed.hostname in {"pba.ph", "www.pba.ph"} and parsed.path.rstrip("/") == "/schedule":
        return list(_pba_matches(soup, response.final_url))[:MAX_SPORTS_ITEMS]
    return []
