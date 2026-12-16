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
    if type(value) is int:
        value = str(value)
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    return value if len(value) <= 255 else f"sha256:{digest(value)}"


def aware_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        result = datetime.fromisoformat(value.strip())
        if result.utcoffset() is None:
            return None
        # Both conversions must fit in the range of dates we can represent and store.
        if min(result.astimezone(UTC).year, result.astimezone(MANILA).year) < 1000:
            return None
    except (ValueError, OverflowError):
        return None
    return result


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

    # Walk up at most 3 enclosing card wrappers without crossing into a multi-card grid.
    heading_tag = heading.name
    container = heading.parent if isinstance(heading.parent, Tag) else None
    ancestors: list[Tag] = [heading]
    for _ in range(3):
        if container is None or container.name in {"body", "main", "section", "html"}:
            break
        if len(container.find_all(heading_tag, limit=2)) > 1:
            break
        if len(container.find_all("article", limit=2)) > 1:
            break
        ancestors.append(container)
        container = container.parent if isinstance(container.parent, Tag) else None

    for node in ancestors:
        onclick = node.get("onclick")
        if isinstance(onclick, str):
            for match in _ONCLICK_URL_RE.findall(onclick):
                candidates.append(match)
        if not candidates and node is not heading:
            for a_tag in node.find_all("a", href=True, limit=5):
                href = a_tag.get("href")
                if isinstance(href, str):
                    candidates.append(href)

    base_clean = base.rstrip("/")
    valid: list[str] = []
    for raw in candidates:
        cleaned = _clean_url(raw, base, fallback=False)
        if not cleaned or cleaned.rstrip("/") == base_clean:
            continue
        parts = urlsplit(cleaned)
        if parts.hostname and parts.hostname.lower() != base_host:
            continue
        if parts.path.strip("/") == "":
            continue
        if cleaned not in valid:
            valid.append(cleaned)
    if not valid:
        return None
    # Prefer direct detail article paths over category/filter query links.
    non_query = [u for u in valid if not urlsplit(u).query]
    return non_query[0] if non_query else valid[0]


def _card_container(heading: Tag) -> Tag:
    article = heading.find_parent("article")
    if isinstance(article, Tag):
        return article
    heading_tag = heading.name
    cur = heading.parent if isinstance(heading.parent, Tag) else heading
    for _ in range(2):
        parent = cur.parent if isinstance(cur.parent, Tag) else None
        if (
            parent is None
            or parent.name in {"body", "main", "section", "html"}
            or len(parent.find_all(heading_tag, limit=2)) > 1
        ):
            break
        cur = parent
    return cur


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
        card = _card_container(heading)
        snippet_parts: list[str] = []
        published_at: datetime | None = None
        if isinstance(card, Tag):
            time_el = card.find("time", attrs={"datetime": True})
            if isinstance(time_el, Tag):
                published_at = aware_datetime(time_el.get("datetime"))
            for p_tag in card.find_all("p", limit=3):
                p_text = _plain(p_tag.get_text(" ", strip=True), 600)
                if p_text and p_text.casefold() != title.casefold():
                    snippet_parts.append(p_text)
            if not snippet_parts:
                for badge in card.find_all("span", limit=4):
                    b_text = _plain(badge.get_text(" ", strip=True), 120)
                    if (
                        b_text
                        and 2 <= len(b_text) <= 80
                        and b_text.casefold() not in {title.casefold(), "read more"}
                        and b_text not in snippet_parts
                    ):
                        snippet_parts.append(b_text)
        extracted_text = " — ".join(snippet_parts)[:4000] if snippet_parts else title
        if snippet_parts and title.casefold() not in extracted_text.casefold():
            extracted_text = f"{title} ({extracted_text})"[:4000]
        items.append(
            ExtractedItem(link, None, title, extracted_text, published_at, "http_html")
        )
        if len(items) >= MAX_SOURCE_ITEMS:
            break
    return items if len(items) >= 2 else []


def listing_pagination_urls(
    soup: BeautifulSoup, base: str, *, max_pages: int = 2
) -> list[str]:
    """Return polite next-page URLs for paginated listing pages (same host only)."""
    parsed = urlsplit(base)
    base_host = (parsed.hostname or "").lower()
    if not base_host:
        return []
    found: list[str] = []

    def add_url(raw: str) -> None:
        cleaned = _clean_url(raw, base, fallback=False)
        if not cleaned or cleaned.rstrip("/") == base.rstrip("/"):
            return
        parts = urlsplit(cleaned)
        if (parts.hostname or "").lower() != base_host:
            return
        if cleaned not in found:
            found.append(cleaned)

    # 1. Explicit <a rel="next"> or links with ?page=N / /page/N
    for a_tag in soup.find_all("a", href=True):
        rel = a_tag.get("rel") or []
        rel_vals = [str(r).lower() for r in (rel if isinstance(rel, list) else [rel])]
        href = str(a_tag.get("href") or "")
        text = " ".join(a_tag.get_text(" ", strip=True).split()).lower()
        if (
            "next" in rel_vals
            or re.search(r"[?&]page=[2-9]\b|/page/[2-9]\b", href)
            or (text in {"2", "3", "next", "next page"} and href and not href.startswith("#"))
        ):
            add_url(href)

    # 2. SPA / SSR pagination buttons (e.g., <button>2</button> without href) -> ?page=2
    if not found and "page=" not in (parsed.query or "").lower():
        button_nums = {
            " ".join(btn.get_text(" ", strip=True).split())
            for btn in soup.find_all("button")
        }
        for page_num in range(2, 2 + max_pages):
            if str(page_num) in button_nums:
                sep = "&" if parsed.query else "?"
                add_url(f"{base}{sep}page={page_num}")

    return found[:max_pages]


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
    date = aware_datetime(published.get("content")) if published else None
    return [ExtractedItem(response.final_url, None, name, text, date, "http_html")]


def _event_nodes(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, list):
        for child in value:
            yield from _event_nodes(child)
    elif isinstance(value, dict):
        types = value.get("@type")
        types = types if isinstance(types, list) else [types]
        if (
            any(str(kind).rsplit("/", 1)[-1] == "SportsEvent" for kind in types)
            or {"homeTeam", "awayTeam", "startDate", "sport", "league"} <= value.keys()
        ):
            yield value
        for child in value.values():
            if isinstance(child, dict | list):
                yield from _event_nodes(child)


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
    normalized = {status: status for status in statuses.values()}
    return statuses.get(key, normalized.get(key.lower(), "unknown"))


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
    original_id = (
        _original_id(event.get("identifier"))
        or _original_id(event.get("@id"))
        or _original_id(event.get("id"))
    )
    raw_date = event.get("startDate")
    if raw_date is not None and not isinstance(raw_date, str):
        return None
    date = _plain(raw_date, 100) or None
    starts_at = aware_datetime(date)
    if not starts_at and date and re.match(r"^\d{4}-\d{2}-\d{2}", date):
        # An incomplete ISO label may be displayed, but a malformed instant is invalid.
        try:
            local = datetime.fromisoformat(date)
        except ValueError:
            return None
        if local.utcoffset() is not None or local.year < 1000:
            return None
    if not original_id:
        if not date:
            return None
        original_id = match_fallback_id(league, away_team, home_team, starts_at or date)
    timezone = starts_at.tzname() if starts_at else None
    status = _schema_status(event.get("eventStatus") or event.get("status"))
    if starts_at is None and status in {"scheduled", "rescheduled"}:
        status = "unknown"
    return ExtractedMatch(
        url or base,
        original_id,
        sport,
        league,
        away_team,
        home_team,
        starts_at,
        timezone,
        status,
        _schema_name(event.get("location"), 255) or None,
        reported_date=date,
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


_NON_RECORD_FIELD = re.compile(
    r"password|secret|cookie|token|api[_-]?key|credential|csrf|session|authorization|"
    r"^(?:auth|user|account|config|runtimeConfig|navigation|nav|menu|ads|advertisements|"
    r"analytics|tracking|styles?|scripts?|footer|header)$",
    re.IGNORECASE,
)


def _public_data(value: Any, depth: int = 0) -> Any:
    """Drop application configuration and unrelated state before supplying JSON to LocalAI."""
    if depth > 20:
        return None
    if isinstance(value, dict):
        return {
            key: _public_data(child, depth + 1)
            for key, child in value.items()
            if not _NON_RECORD_FIELD.search(key)
        }
    if isinstance(value, list):
        return [_public_data(child, depth + 1) for child in value]
    if isinstance(value, str) and "<" in value:
        return _plain(value, 12_000)
    return value


def structured_payloads(response: FetchedResponse, soup: BeautifulSoup) -> Iterator[Any]:
    """Read public JSON documents and structured data, never executable script bodies."""
    if response.text.lstrip().startswith(("[", "{")):
        with suppress(ValueError, RecursionError):
            yield _public_data(json.loads(response.text))
        return
    seen: set[str] = set()
    for script in soup.select("script[type]"):
        media_type = script["type"].partition(";")[0].strip().lower()
        if media_type not in {"application/ld+json", "application/json"}:
            continue
        raw = (script.string or "").strip()
        if not raw or raw in seen:
            continue
        seen.add(raw)
        try:
            payload = _public_data(json.loads(raw))
        except (ValueError, RecursionError):
            continue
        if payload and isinstance(payload, dict | list):
            yield payload
        if len(seen) >= 40:
            break


def _nba_game_nodes(value: Any) -> Iterator[dict[str, Any]]:
    """Yield official NBA gameCardFeed / leagueSchedule game dicts from __NEXT_DATA__."""
    if isinstance(value, list):
        for child in value:
            yield from _nba_game_nodes(child)
    elif isinstance(value, dict):
        if (
            value.get("gameId")
            and isinstance(value.get("homeTeam"), dict)
            and isinstance(value.get("awayTeam"), dict)
            and (value.get("gameTimeUtc") or value.get("gameDateTimeUTC"))
        ):
            yield value
        for child in value.values():
            if isinstance(child, dict | list):
                yield from _nba_game_nodes(child)


def _nba_status(raw_status: Any, status_text: str) -> SportsStatus:
    text_low = status_text.lower()
    if "postponed" in text_low or "ppd" in text_low:
        return "postponed"
    if "cancel" in text_low:
        return "cancelled"
    if "resched" in text_low:
        return "rescheduled"
    if raw_status == 1 or str(raw_status) == "1":
        return "scheduled"
    if raw_status == 2 or str(raw_status) == "2":
        return "live"
    if raw_status == 3 or str(raw_status) == "3" or "final" in text_low:
        return "completed"
    return "unknown"


def _nba_team_label(team: dict[str, Any]) -> str:
    city = _plain(team.get("teamCity"), 80)
    name = _plain(team.get("teamName"), 120)
    if city and name and city.casefold() not in name.casefold():
        return f"{city} {name}"[:200]
    return name or city


def _nba_card_event(game: dict[str, Any], base: str) -> ExtractedMatch | None:
    away = _nba_team_label(game["awayTeam"])
    home = _nba_team_label(game["homeTeam"])
    if not away or not home or away.casefold() == home.casefold():
        return None
    original_id = _original_id(game.get("gameId"))
    if not original_id:
        return None
    raw_utc = _plain(game.get("gameTimeUtc") or game.get("gameDateTimeUTC"), 100)
    starts_at = aware_datetime(raw_utc)
    status_text = _plain(game.get("gameStatusText"), 80)
    status = _nba_status(game.get("gameStatus"), status_text)
    if starts_at is None and status in {"scheduled", "rescheduled"}:
        status = "unknown"
    venue = _plain(game.get("arenaName"), 255) or None
    share_url = _clean_url(game.get("shareUrl"), base, fallback=False) or base
    return ExtractedMatch(
        share_url,
        original_id,
        "Basketball",
        "NBA",
        away,
        home,
        starts_at,
        "UTC" if starts_at else None,
        status,
        venue,
        reported_date=raw_utc or None,
        reported_time=status_text or None,
    )


def structured_matches(payloads: list[Any], url: str) -> list[ExtractedMatch]:
    now = datetime.now(UTC)
    events: dict[str, ExtractedMatch] = {}
    for payload in payloads:
        for event in _event_nodes(payload):
            if match := _schema_event(event, url):
                events[match.original_id] = match
        for game in _nba_game_nodes(payload):
            if match := _nba_card_event(game, url):
                events.setdefault(match.original_id, match)

    def priority(match: ExtractedMatch) -> tuple[int, float]:
        # Cap only after sorting. An archive can precede the entire upcoming schedule.
        if not match.starts_at:
            return (2, 0)
        if match.starts_at < now:
            return (3, -match.starts_at.timestamp())
        upcoming = match.status in {"scheduled", "rescheduled"}
        return (0 if upcoming else 1, match.starts_at.timestamp())

    return sorted(events.values(), key=priority)[:MAX_SPORTS_ITEMS]


def extract_sports(response: FetchedResponse) -> list[ExtractedMatch]:
    soup = BeautifulSoup(response.text, "html.parser")
    events = structured_matches(list(structured_payloads(response, soup)), response.final_url)
    if events:
        return events
    parsed = urlsplit(response.final_url)
    if parsed.hostname in {"pba.ph", "www.pba.ph"} and parsed.path.rstrip("/") == "/schedule":
        return list(_pba_matches(soup, response.final_url))[:MAX_SPORTS_ITEMS]
    return []
