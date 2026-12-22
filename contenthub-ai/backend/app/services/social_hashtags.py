"""Keep account details out of social copy and match public trends locally."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

_EMAIL = re.compile(
    r"(?<![\w.%+'-])(?P<user>[\w.%+'-]+)(?:@|＠|%40|&#64;)(?P<domain>(?:[\w-]+\.)+[\w-]+)",
    re.I,
)
_EMAIL_TAG = re.compile(r"[#＃]+[ \t]*" + _EMAIL.pattern, re.I)
_TAG = re.compile(r"[#＃]+(\w+)")
_MAILBOX_SUFFIX = re.compile(r"(?:gmail|googlemail|hotmail|outlook|icloud|yahoo|protonmail)com$")


def without_emails(text: str) -> str:
    """Remove addresses before generating words, compact tags or prompt examples."""
    return _EMAIL.sub("", _EMAIL_TAG.sub("", text)).strip()


def social_prompt(system: str, user: str) -> tuple[str, str]:
    return (
        without_emails(system)
        + "\nUse only topic-relevant hashtags in the hashtags field when enabled. "
        "Never turn account names, handles, emails or contact details into hashtags.",
        without_emails(user),
    )


def _compact(text: str) -> str:
    return "".join(c for c in text.casefold() if c.isalnum())


def email_aliases(*values: str | None) -> set[str]:
    """Recognize model rewrites like #nameexamplecom and #name from name@example.com."""
    aliases = set()
    for value in values:
        for match in _EMAIL.finditer(value or ""):
            domain = _compact(match["domain"])
            dotted = _compact(match["domain"].replace(".", "dot"))
            for name in (match["user"], match["user"].split("+")[0]):
                user = _compact(name)
                aliases.update((user, user + domain, user + "at" + domain, user + "at" + dotted))
    return aliases


def _private_tag(key: str, aliases: set[str]) -> bool:
    return key in aliases or bool(_MAILBOX_SUFFIX.search(key))


def strip_private_tags(text: str, aliases: set[str]) -> str:
    """Remove email hashtags without changing ordinary contact text or line breaks."""
    cleaned = _EMAIL_TAG.sub("", text)
    cleaned = _TAG.sub(lambda m: "" if _private_tag(_compact(m[1]), aliases) else m[0], cleaned)
    if cleaned != text:
        cleaned = re.sub(r"[ \t]+(?=[ \t\n,.!?])", "", cleaned)
    return cleaned.strip()


def clean_hashtags(
    values: Iterable[str], *, aliases: set[str], restricted: Iterable[str] = ()
) -> list[str]:
    blocked = {_compact(term) for term in restricted} - {""}
    tags: dict[str, str] = {}
    for raw in values:
        token = unicodedata.normalize("NFKC", raw).strip().lstrip("#").replace(" ", "")
        # Reject the entire candidate before stripping punctuation could turn an
        # address, URL or handle into a seemingly valid hashtag.
        key = _compact(token)
        if not key or not re.fullmatch(r"\w+", token) or _private_tag(key, aliases):
            continue
        if any(term in key for term in blocked):
            continue
        tags.setdefault(token.casefold(), f"#{token}")
    return list(tags.values())


def related_hashtags(trends: tuple[str, ...], *topics: str) -> list[str]:
    """Require a whole term or consecutive phrase, including compact multiword tags."""
    if not trends:
        return []
    evidence: set[str] = set()
    for topic in topics:
        words = re.findall(r"\w+", without_emails(re.sub(r"https?://\S+", "", topic)).casefold())
        for start in range(len(words)):
            for count in range(1, min(5, len(words) - start) + 1):
                evidence.add("".join(words[start : start + count]))

    matches = []
    for trend in trends:
        words = trend.strip().removeprefix("#").split()
        name = "".join(w[:1].upper() + w[1:] for w in words)
        if 3 <= len(name) <= 40 and name.casefold() in evidence and not name.isdecimal():
            matches.append(f"#{name}")
    return matches
