"""Natural human-like social/editorial post prompt builders and item diversification."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

MANILA = ZoneInfo("Asia/Manila")

RANDOM_POST_STYLES: tuple[tuple[str, str], ...] = (
    (
        "fan_hype_poll",
        "Write like an excited fan or community manager. Open with an energetic callout to fans "
        "and the specific story or matchup facts, add a relatable middle paragraph connecting to "
        "everyday gamers/fans, and end with an interactive question. For a head-to-head sports "
        "matchup (Team A vs Team B), close with two short reaction lines like "
        "'React ❤️ for Team #TeamA' and 'React 👍 for Team #TeamB'.",
    ),
    (
        "casual_hot_take",
        "Write in a relaxed, first-person conversational tone like a real person chatting on "
        "their timeline. Highlight what makes this specific story or game interesting, share a "
        "grounded observation, and invite readers to agree, disagree, or share their take in the "
        "comments.",
    ),
    (
        "curious_community",
        "Write like a thoughtful community host sharing a genuinely interesting find. Lead with "
        "the concrete hook from the article or schedule, unpack the standout detail in plain "
        "conversational English, and end with an open-ended question that sparks real replies.",
    ),
    (
        "watch_list_spotlight",
        "Write in a friendly 'on our radar' voice. Spotlight why this upcoming matchup or gaming "
        "story deserves attention right now, keep the middle paragraph warm and relatable, and "
        "ask readers for their predictions, picks, or plans.",
    ),
    (
        "debate_and_memories",
        "Write with nostalgic, friendly energy that brings fans together. Ground paragraph one "
        "in the exact news item or schedule matchup, connect it to what fans love about the game "
        "or league in paragraph two, and ask followers to drop their thoughts or favorites below.",
    ),
)

RANDOM_TOPICS_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "topics": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "caption": {"type": "string"},
                    "angle": {"type": "string"},
                    "hashtags": {
                        "type": "array",
                        "items": {"type": "string"},
                        "maxItems": 5,
                    },
                },
                "required": ["title", "caption", "angle", "hashtags"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["topics"],
    "additionalProperties": False,
}

BACKLINK_COPIES_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "topics": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "caption": {"type": "string"},
                    "angle": {"type": "string"},
                },
                "required": ["title", "caption", "angle"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["topics"],
    "additionalProperties": False,
}

_STOPWORDS = {
    "about", "after", "again", "against", "among", "another", "around", "because", "before",
    "being", "between", "could", "edition", "every", "first", "found", "fully", "getting",
    "going", "great", "having", "implements", "into", "just", "latest", "making", "might",
    "more", "never", "news", "other", "over", "really", "right", "ruling", "schedule",
    "should", "since", "still", "story", "their", "there", "these", "thing", "think",
    "those", "through", "today", "under", "update", "updates", "using", "watch", "what",
    "when", "where", "which", "while", "with", "would", "your",
}

_TEAM_SHORT_IGNORE = {"barangay", "san", "miguel", "tropang", "the", "fc", "club", "team"}


def interleave_source_items(
    items: list[Any],
    sources_by_id: dict[int, Any],
    *,
    seed_offset: int = 0,
) -> list[Any]:
    """Interleave real source items round-robin across distinct content sources."""
    if len(items) <= 1:
        return list(items)
    buckets: dict[int, list[Any]] = defaultdict(list)
    for item in items:
        buckets[getattr(item, "source_id", 0)].append(item)

    def _source_rank(sid: int) -> tuple[int, int]:
        src = sources_by_id.get(sid)
        stype = getattr(src, "source_type", "") if src is not None else ""
        # Prioritize timely schedules first, then RSS/news feeds, then website/manual sources.
        priority = (
            0
            if stype == "sports_schedule"
            else 1
            if stype in {"rss_feed", "news_feed"}
            else 2
        )
        return (priority, sid)

    ordered_ids = sorted(buckets.keys(), key=_source_rank)
    if ordered_ids:
        rot = seed_offset % len(ordered_ids)
        ordered_ids = ordered_ids[rot:] + ordered_ids[:rot]

    result: list[Any] = []
    depth = 0
    while True:
        added = False
        for sid in ordered_ids:
            bucket = buckets[sid]
            if depth < len(bucket):
                result.append(bucket[depth])
                added = True
        if not added:
            break
        depth += 1
    return result


def _clean_team_display(raw: str) -> str:
    text = " ".join(raw.split()).strip()
    if text.isupper() and len(text) > 4:
        words = []
        for word in text.split():
            if (len(word) <= 3 and word.isalpha()) or any(ch.isdigit() for ch in word):
                words.append(word)
            else:
                words.append(word.title())
        return " ".join(words)
    return text


def _team_hashtag(team: str) -> str:
    words = [w for w in re.findall(r"[A-Za-z0-9]+", team) if w]
    if not words:
        return "#GameDay"
    significant = [w for w in words if w.lower() not in _TEAM_SHORT_IGNORE]
    pick = significant[0] if significant else words[0]
    tag = pick if pick.isupper() and len(pick) <= 4 else pick.title()
    return f"#{tag[:24]}"


def parse_sports_item(item: Any) -> dict[str, str] | None:
    """Extract matchup facts from a sports schedule ContentSourceItem."""
    title = str(getattr(item, "title", "") or "").strip()
    text = str(getattr(item, "extracted_text", "") or "").strip()
    match = re.match(r"^\s*(.+?)\s+vs\.?\s+(.+?)\s*$", title, flags=re.IGNORECASE)
    if not match:
        return None
    team_a = _clean_team_display(match.group(1))
    team_b = _clean_team_display(match.group(2))
    sport = "Sports"
    league = ""
    venue = ""
    when_text = ""
    for line in text.splitlines():
        clean = line.strip()
        low = clean.lower()
        if low.startswith("sport:"):
            sport = clean.split(":", 1)[1].strip() or sport
        elif low.startswith("league:"):
            league = clean.split(":", 1)[1].strip()
        elif low.startswith("venue:"):
            venue = clean.split(":", 1)[1].strip()
        elif low.startswith("philippine start time:"):
            iso_raw = clean.split(":", 1)[1].strip()
            try:
                dt = datetime.fromisoformat(iso_raw).astimezone(MANILA)
                when_text = dt.strftime("%a, %b %d at %I:%M %p PHT")
            except ValueError:
                when_text = iso_raw
        elif low.startswith("source lists "):
            when_text = clean[len("Source lists ") :].split(";", 1)[0].strip()
    return {
        "team_a": team_a,
        "team_b": team_b,
        "sport": sport,
        "league": league,
        "venue": venue,
        "when": when_text,
        "tag_a": _team_hashtag(team_a),
        "tag_b": _team_hashtag(team_b),
    }


def _extract_topic_hashtags(title: str, source_name: str, *, limit: int = 3) -> list[str]:
    tags: list[str] = []
    seen: set[str] = set()
    # Prefer capitalized proper nouns / multi-word names from the title first
    for phrase in re.findall(r"\b[A-Z][a-zA-Z0-9]+(?:\s+[A-Z][a-zA-Z0-9]+)?\b", title):
        compact = re.sub(r"[^A-Za-z0-9]", "", phrase)
        if len(compact) >= 3 and compact.lower() not in _STOPWORDS and compact.lower() not in seen:
            seen.add(compact.lower())
            tags.append(f"#{compact[:24]}")
            if len(tags) >= limit:
                return tags
    for word in re.findall(r"[A-Za-z0-9]{4,}", title):
        low = word.lower()
        if low not in _STOPWORDS and low not in seen:
            seen.add(low)
            tags.append(f"#{word.title()[:24]}")
            if len(tags) >= limit:
                return tags
    if not tags and source_name:
        compact = re.sub(r"[^A-Za-z0-9]", "", source_name)[:24]
        if compact:
            tags.append(f"#{compact}")
    return tags[:limit]


def _first_sentences(text: str, max_chars: int = 240) -> str:
    clean = " ".join((text or "").split()).strip()
    if not clean:
        return ""
    if len(clean) <= max_chars:
        return clean
    cutoff = clean[:max_chars]
    for sep in (". ", "! ", "? "):
        pos = cutoff.rfind(sep)
        if pos >= max_chars // 2:
            return cutoff[: pos + 1].strip()
    return cutoff.rsplit(" ", 1)[0].rstrip(",;:-") + "..."


def natural_item_fallback(
    item: Any,
    src: Any,
    medium: Any,
    *,
    index: int = 0,
) -> dict[str, Any]:
    """Build natural, human-sounding multi-paragraph copy directly from a real source item."""
    is_social = getattr(medium, "category", "editorial") == "social"
    raw_title = " ".join(str(getattr(item, "title", "") or "").split()).strip()
    raw_text = str(
        getattr(item, "summary", None) or getattr(item, "extracted_text", None) or ""
    ).strip()
    src_name = str(getattr(src, "name", "") or "Content Source").strip()
    sports = parse_sports_item(item)

    if sports is not None:
        ta, tb = sports["team_a"], sports["team_b"]
        league = sports["league"] or sports["sport"]
        venue_part = f" at {sports['venue']}" if sports["venue"] else ""
        when_part = f" on {sports['when']}" if sports["when"] else ""
        tag_a, tag_b = sports["tag_a"], sports["tag_b"]
        league_tag = (
            f"#{re.sub(r'[^A-Za-z0-9]', '', league)[:20]}" if league else "#GameDay"
        )
        hashtags = list(dict.fromkeys([league_tag, tag_a, tag_b]))[:4]
        headline = f"{league + ': ' if league else ''}{ta} vs {tb}"
        variant = index % 3
        if variant == 0:
            caption = (
                f"{sports['sport']} fans, get ready for a big {league} clash! "
                f"{ta} and {tb} are set to face off{when_part}{venue_part}.\n\n"
                f"Whenever these two squads share the floor, momentum swings fast and every "
                f"possession matters. Who do you think takes control in the clutch?\n\n"
                f"Drop your score predictions in the comments below!\n\n"
                f"React ❤️ for Team {tag_a}\n"
                f"React 👍 for Team {tag_b}"
            )
        elif variant == 1:
            caption = (
                f"Game day is shaping up to be a thriller! {ta} goes head-to-head with {tb}"
                f"{when_part}{venue_part}.\n\n"
                f"Both rosters have plenty to prove right now, and matchups like this are why "
                f"fans never want to miss tip-off. Which player are you watching closest?\n\n"
                f"Let us know your pick in the comments!\n\n"
                f"React 🔥 for {tag_a}\n"
                f"React 👏 for {tag_b}"
            )
        else:
            caption = (
                f"All eyes on {ta} vs {tb}{when_part}{venue_part}! This {league} matchup has "
                f"all the ingredients of a down-to-the-wire battle.\n\n"
                f"Are you rolling with {ta} to set the pace early, or backing {tb} to pull away "
                f"late? Tell us your key matchup to watch below.\n\n"
                f"React 💟 for {tag_a}\n"
                f"React 👍 for {tag_b}"
            )
        return {
            "title": headline[:300],
            "caption": caption[:2000],
            "angle": f"{league} matchup preview and fan poll for {ta} vs {tb}",
            "hashtags": hashtags,
            "source": "content_source_item",
        }

    # Blog / RSS / News article
    excerpt = _first_sentences(raw_text, 260)
    if excerpt.casefold() == raw_title.casefold():
        excerpt = ""
    hashtags = _extract_topic_hashtags(raw_title, src_name, limit=3)
    variant = index % 4
    if is_social:
        if variant == 0:
            body_mid = (
                f"{excerpt}\n\n"
                if excerpt
                else "It's the kind of announcement that instantly gets fans talking.\n\n"
            )
            caption = (
                f"Big news catching everyone's eye right now: {raw_title}.\n\n"
                f"{body_mid}"
                f"What's your honest first impression — are you hyped for this or waiting to "
                f"see how it actually plays out? Drop your thoughts in the comments!"
            )
        elif variant == 1:
            body_mid = (
                f"{excerpt}\n\n"
                if excerpt
                else "Definitely something worth keeping on your radar this week.\n\n"
            )
            caption = (
                f"Okay, let's talk about this: {raw_title}.\n\n"
                f"{body_mid}"
                f"Would you jump in on day one, or are you holding off for reviews first? "
                f"Let's hear your take below!"
            )
        elif variant == 2:
            body_mid = (
                f"{excerpt}\n\n"
                if excerpt
                else "Fans have been debating where this goes next all week.\n\n"
            )
            caption = (
                f"Just spotted this story and had to share it with the community: {raw_title}.\n\n"
                f"{body_mid}"
                f"Are you excited about this direction, or is there something else you were "
                f"hoping to see? Sound off in the comments!"
            )
        else:
            body_mid = (
                f"{excerpt}\n\n"
                if excerpt
                else "There's a lot to unpack here for anyone following the scene.\n\n"
            )
            caption = (
                f"Something fun on our radar today: {raw_title}.\n\n"
                f"{body_mid}"
                f"Have you been following this? Tell us what stood out most to you below!"
            )
    else:
        caption = (
            f"{raw_title}\n\n{excerpt}" if excerpt else raw_title
        )
    return {
        "title": raw_title[:300],
        "caption": caption[:2000],
        "angle": f"Reader-focused commentary on '{raw_title[:140]}'",
        "hashtags": hashtags,
        "source": "content_source_item",
    }


def natural_backlink_social_fallback(
    site: Any,
    content: Any,
    mapping: Any,
    medium: Any,
    *,
    index: int = 0,
) -> tuple[str, str]:
    """Build natural multi-paragraph social copy for backlink posts when LocalAI is offline."""
    brand = (getattr(site, "brand_name", None) or getattr(site, "name", None) or "our team").strip()
    title = (getattr(content, "title", None) or mapping.focus_keyphrase).strip()
    kw = mapping.focus_keyphrase.strip()
    variant = index % 3
    if variant == 0:
        caption = (
            f"Looking for a clearer look at {kw}? We put together a straightforward walkthrough "
            f"covering what actually matters in {title}.\n\n"
            f"At {brand}, we like breaking down the details so you can jump straight into the "
            f"good stuff without guesswork. Check out the full guide below and let us know what "
            f"you want us to cover next!"
        )
    elif variant == 1:
        caption = (
            f"Quick question for everyone exploring {kw} — what's the #1 tip you wish you knew "
            f"before getting started?\n\n"
            f"Our latest guide on {brand} walks through {title} step by step. Take a look at the "
            f"link below and drop your own tips in the comments!"
        )
    else:
        caption = (
            f"If {kw} has been on your radar lately, {title} is worth a quick read.\n\n"
            f"We gathered the key highlights over on {brand} so everything is easy to scan in "
            f"one place. Give it a look and tell us your favorite takeaway below!"
        )
    return title[:300], caption[:2000]


def build_random_localai_prompts(
    medium: Any,
    entries: list[Any],
    *,
    source_map: dict[int, Any],
    is_items: bool,
    offset: int = 0,
) -> tuple[str, str]:
    """Create natural, human-sounding system + user prompts for LocalAI random post generation."""
    category = getattr(medium, "category", "editorial")
    instructions = (
        getattr(medium, "ai_instructions", None) or getattr(medium, "notes", None) or ""
    ).strip()

    item_blocks: list[str] = []
    for idx, entry in enumerate(entries):
        style_name, style_guide = RANDOM_POST_STYLES[(offset + idx) % len(RANDOM_POST_STYLES)]
        if is_items:
            src = source_map.get(getattr(entry, "source_id", None))
            src_label = src.name if src is not None else "Content Source"
            src_type = str(getattr(src, "source_type", "source")).replace("_", " ")
            src_guide = (getattr(src, "instructions", None) or "").strip()
            excerpt = str(
                getattr(entry, "summary", None) or getattr(entry, "extracted_text", None) or ""
            )[:550].strip()
            item_url = str(getattr(entry, "source_url", "") or "").strip()
            sports = parse_sports_item(entry)
            sports_hint = (
                f" | Matchup: {sports['team_a']} vs {sports['team_b']} "
                f"({sports['league']}, {sports['when'] or 'upcoming'}, "
                f"{sports['venue'] or 'venue TBA'})"
                if sports
                else ""
            )
            item_blocks.append(
                f"{idx + 1}. [Style: {style_name}] Source: {src_label} ({src_type})\n"
                f"   Item headline: {str(getattr(entry, 'title', ''))[:200]}{sports_hint}\n"
                + (f"   Item URL: {item_url}\n" if item_url else "")
                + (f"   Details/Excerpt: {excerpt}\n" if excerpt else "")
                + (f"   Source guidance: {src_guide[:160]}\n" if src_guide else "")
                + f"   Writing direction: {style_guide}"
            )
        else:
            src = entry
            src_label = getattr(src, "name", "Content Source")
            src_type = str(getattr(src, "source_type", "source")).replace("_", " ")
            src_guide = (getattr(src, "instructions", None) or "").strip()
            src_url = str(getattr(src, "source_url", "") or "").strip()
            item_blocks.append(
                f"{idx + 1}. [Style: {style_name}] Source: {src_label} ({src_type})"
                + (f" [{src_url[:100]}]" if src_url else "")
                + (f"\n   Source guidance: {src_guide[:180]}" if src_guide else "")
                + f"\n   Writing direction: {style_guide}"
            )

    if category == "social":
        format_rules = (
            "Write each `caption` as an authentic, natural social media post written by a real "
            "person — warm, conversational, and engaging (2 to 3 short paragraphs separated by "
            "blank lines, ~70-160 words). Open with a vivid, specific hook referencing the exact "
            "matchup or article details, follow with relatable fan/community commentary, and end "
            "with a genuine question or interactive reaction prompt (for head-to-head matchups, "
            "add two reaction lines like 'React ❤️ for #TeamA\\nReact 👍 for #TeamB'). "
            "Include 2-4 relevant organic hashtags in `hashtags`."
        )
    else:
        format_rules = (
            "Write each `title` as a compelling, natural human-written editorial headline grounded "
            "specifically in the chosen blog story or sports matchup (never 'Discussion: ...' or "
            "'Highlights and updates from ...'). Write `caption` as a warm 2-paragraph editorial "
            "intro/summary, and `angle` as the clear editorial takeaway. Include 2-4 hashtags."
        )

    sys_inst = (
        "You are a talented human community writer and editor. "
        f"{format_rules} "
        "CRITICAL RULES: "
        "1) Ground every post directly in the exact selected blog story or sports schedule item "
        "provided — never invent scores, outcomes, or facts that are not in the item. "
        "2) Vary openings and cadence so no two posts sound robotic or template-like; NEVER use "
        "robotic labels like 'Discussion:', 'Highlights and updates from', 'Curated spotlight', "
        "'Key takeaways and trends via', or '— referenced from'. "
        "3) Do NOT mention, reference, or promote any client website, brand, or domain, and "
        "include NO promotional backlinks. "
        'Return ONLY valid JSON: {"topics": [{"title": "...", "caption": "...", '
        '"angle": "...", "hashtags": ["#Tag1", "#Tag2"]}]}.'
    )
    voice_notes = instructions or "Natural, enthusiastic, human community voice"
    user_prompt = (
        f"Platform: {getattr(medium, 'platform_name', 'Social')} "
        f"({category}, account {getattr(medium, 'account_name', 'Community')}).\n"
        f"Voice / account notes: {voice_notes}.\n"
        f"Write exactly {len(entries)} distinct post(s) matching these items in order:\n\n"
        + "\n\n".join(item_blocks)
    )
    return sys_inst, user_prompt


def build_backlink_localai_prompts(
    site: Any,
    medium: Any,
    batch: list[tuple[Any, Any, Any]],
    *,
    offset: int = 0,
) -> tuple[str, str]:
    """Create natural, human-sounding LocalAI prompts for backlink posts."""
    brand = (
        getattr(site, "brand_name", None) or getattr(site, "name", None) or site.domain
    ).strip()
    instructions = (
        getattr(medium, "ai_instructions", None) or getattr(medium, "notes", None) or ""
    ).strip()
    is_social = getattr(medium, "category", "editorial") == "social"

    target_lines: list[str] = []
    for idx, (content, mapping, _approval) in enumerate(batch):
        style_name, style_guide = RANDOM_POST_STYLES[(offset + idx) % len(RANDOM_POST_STYLES)]
        excerpt = _first_sentences(
            str(
                getattr(content, "meta_description", None)
                or getattr(content, "optimized_context", None)
                or getattr(content, "extracted_content", None)
                or ""
            ),
            220,
        )
        target_lines.append(
            f"{idx + 1}. [Style: {style_name}] focus_keyword='{mapping.focus_keyphrase}'\n"
            f"   page_title='{(content.title or mapping.focus_keyphrase)[:140]}'\n"
            + (f"   page_summary='{excerpt}'\n" if excerpt else "")
            + f"   writing_direction: {style_guide}"
        )

    if is_social:
        voice = (
            "Write each `caption` like an authentic, human community manager posting naturally on "
            "social media (2 to 3 short paragraphs separated by blank lines, ~70-150 words). "
            "Start with a relatable hook, weave in the brand naturally, and close with an engaging "
            "question or community CTA. Avoid robotic phrasing like 'Read our breakdown on...'."
        )
    else:
        voice = (
            "Write a natural, reader-friendly article `title` and engaging 2-paragraph editorial "
            "summary (`caption`) that introduces the topic naturally without sounding robotic."
        )
    sys_inst = (
        f"You are a human community copywriter. {voice} "
        "Preserve each target's real topic accurately without inventing facts. "
        'Return ONLY valid JSON: {"topics": [{"title": "...", "caption": "...", "angle": "..."}]} '
        "with one entry per numbered target in order."
    )
    user_prompt = (
        f"Brand: {brand} ({site.domain}).\n"
        f"Platform: {medium.platform_name} ({medium.category}, {medium.account_name}).\n"
        f"Account instructions: {instructions or 'Warm, natural, engaging community tone'}.\n"
        f"Write exactly {len(batch)} distinct post(s) in order:\n\n"
        + "\n\n".join(target_lines)
    )
    return sys_inst, user_prompt
