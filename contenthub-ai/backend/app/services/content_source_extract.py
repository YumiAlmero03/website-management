from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import suppress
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
    structured_data: dict[str, Any] | None = None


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


_ONCLICK_URL_RE = re.compile(r"""['"](https?://[^'"\s)]+|/[^'"\s)]+)['"]""")
_BLOCKED_TITLES = {
    "site unavailable",
    "access denied",
    "403 forbidden",
    "404 not found",
    "page not found",
    "just a moment...",
    "attention required!",
}
_GENERIC_HEADING_TITLES = {
    "news",
    "latest news",
    "latest news and events",
    "read more",
    "all games",
    "home",
    "blog",
    "articles",
}


def _card_link_url(heading: Tag, base: str, base_host: str) -> str | None:
    candidates: list[str] = []
    anchor = heading.find("a", href=True) or heading.find_parent("a", href=True)
    if isinstance(anchor, Tag) and isinstance(anchor.get("href"), str):
        candidates.append(anchor["href"])
    parent = heading.parent if isinstance(heading.parent, Tag) else None
    grandparent = parent.parent if parent and isinstance(parent.parent, Tag) else None
    for container in (heading, parent, grandparent):
        if container is None:
            continue
        onclick = container.get("onclick")
        if isinstance(onclick, str):
            for match in _ONCLICK_URL_RE.findall(onclick):
                candidates.append(match)
        if not candidates and container is parent:
            for a_tag in container.find_all("a", href=True, limit=3):
                href = a_tag.get("href")
                if isinstance(href, str):
                    candidates.append(href)
    base_clean = base.rstrip("/")
    for raw in candidates:
        cleaned = _clean_url(raw, base, fallback=False)
        if not cleaned or cleaned.rstrip("/") == base_clean:
            continue
        parts = urlsplit(cleaned)
        if parts.hostname and parts.hostname.lower() != base_host:
            continue
        if parts.path.strip("/") == "":
            continue
        return cleaned
    return None


def _extract_website_listing_items(soup: BeautifulSoup, base: str) -> list[ExtractedItem]:
    base_host = (urlsplit(base).hostname or "").lower()
    if not base_host:
        return []
    seen_urls: set[str] = set()
    items: list[ExtractedItem] = []
    scope = soup.select_one("main, [role=main]") or soup.body or soup
    for heading in scope.find_all(["h2", "h3", "h4"]):
        if heading.find_parent(["nav", "footer", "aside", "header"]):
            continue
        title = _plain(heading.get_text(" ", strip=True), 500)
        if len(title) < 12 or title.casefold() in _GENERIC_HEADING_TITLES:
            continue
        link = _card_link_url(heading, base, base_host)
        if not link or link in seen_urls:
            continue
        seen_urls.add(link)
        card = heading.find_parent("article") or heading.parent
        snippet_parts: list[str] = []
        if isinstance(card, Tag):
            for p_tag in card.find_all("p", limit=3):
                p_text = _plain(p_tag.get_text(" ", strip=True), 600)
                if p_text and p_text.casefold() != title.casefold():
                    snippet_parts.append(p_text)
        extracted_text = " ".join(snippet_parts)[:4000] or title
        items.append(ExtractedItem(link, None, title, extracted_text, None, "http_html"))
        if len(items) >= MAX_SOURCE_ITEMS:
            break
    return items if len(items) >= 2 else []


def extract_website(response: FetchedResponse) -> list[ExtractedItem]:
    if "blocked-jurisdiction" in response.final_url.lower():
        return []
    soup = BeautifulSoup(response.text, "html.parser")
    for node in soup.select("script,style,noscript,template,nav,footer,aside,form"):
        node.decompose()
    listing_items = _extract_website_listing_items(soup, response.final_url)
    if listing_items:
        return listing_items
    title = soup.select_one("h1, title")
    article = soup.select_one("article, main, [role=main]") or soup.body
    text = _plain(article.get_text(" ", strip=True), 12000) if article else ""
    name = _plain(title.get_text(" ", strip=True), 500) if title else ""
    if not name or not text:
        return []
    if name.casefold() in _BLOCKED_TITLES and len(text) < 200:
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
        "EventRescheduled": "rescheduled",
        "EventPostponed": "postponed",
        "EventCancelled": "cancelled",
        "EventCanceled": "cancelled",
        "EventCompleted": "completed",
        "EventInProgress": "live",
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
    original_id = _original_id(event.get("identifier") or event.get("@id"))
    date = event.get("startDate")
    starts_at = _aware_datetime(date)
    if not original_id:
        if not date:
            return None
        original_id = match_fallback_id(league, away_team, home_team, starts_at or date)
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


def match_fallback_id(league: str, team_a: str, team_b: str, start: datetime | str) -> str:
    teams = sorted(" ".join(team.casefold().split()) for team in (team_a, team_b))
    instant = start.astimezone(UTC).isoformat() if isinstance(start, datetime) else start
    return f"event:{digest(league.casefold(), teams, instant)}"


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


def structured_payloads(response: FetchedResponse, soup: BeautifulSoup) -> Iterator[Any]:
    """Read public JSON documents and structured data, never executable script bodies."""
    if response.text.lstrip().startswith(("[", "{")):
        with suppress(ValueError, RecursionError):
            yield json.loads(response.text)
        return
    for script in soup.select('script[type="application/ld+json"]')[:40]:
        try:
            yield json.loads(script.string or "")
        except (ValueError, RecursionError):
            continue


def structured_matches(payloads: list[Any], url: str) -> list[ExtractedMatch]:
    events = []
    for payload in payloads:
        for event in _event_nodes(payload):
            if match := _schema_event(event, url):
                events.append(match)
                if len(events) >= MAX_SPORTS_ITEMS:
                    return events
    return events


def extract_sports(response: FetchedResponse) -> list[ExtractedMatch]:
    soup = BeautifulSoup(response.text, "html.parser")
    events = structured_matches(list(structured_payloads(response, soup)), response.final_url)
    if events:
        return events
    parsed = urlsplit(response.final_url)
    if parsed.hostname in {"pba.ph", "www.pba.ph"} and parsed.path.rstrip("/") == "/schedule":
        return list(_pba_matches(soup, response.final_url))[:MAX_SPORTS_ITEMS]
    return []
