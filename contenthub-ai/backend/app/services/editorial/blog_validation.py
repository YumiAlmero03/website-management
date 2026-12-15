from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from html import unescape
from typing import Any

from app.core.logging import get_logger
from app.services.editorial.blog_links import (
    BLOG_TYPE,
    MAX_BLOG_INTERNAL_LINKS,
    MIN_BLOG_INTERNAL_LINKS,
    PAGE_TYPES,
    WEBSITE_BLOG_INTERNAL_LINKS,
    WEBSITE_BLOG_LINKS_PER_TYPE,
    BlogLink,
    anchor_identity,
    descriptive_anchor,
    link_url_identity,
    valid_article_url,
)
from app.services.scanner.url_normalizer import is_same_site

logger = get_logger("editorial.blog_validation")

MARKDOWN_LINK = re.compile(
    r"(?<![!\\])\[(?P<anchor>(?:\\.|[^\[\]\\\n]|\[[^\[\]\n]*\])*)\]"
    r"\((?P<url><[^<>\n]*>|(?:[^()<>\s]|\((?:[^()<>\s]|\([^()<>\s]*\))*\))*)\)"
)
_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)\s*#*\s*$")
_LIST_ITEM = re.compile(r"^(?:[-+*]|\d+[.)])[ \t]+")
_BOLD = re.compile(
    r"\*{2,3}(.+?)\*{2,3}|_{2,3}(.+?)_{2,3}|<(?:strong|b)>((?:.|\n)*?)</(?:strong|b)>", re.I
)
_MARKDOWN_ESCAPE = re.compile(r"\\([!\[\]()*_\\])")
_WORD = re.compile(r"[^\W_]+(?:['’\-][^\W_]+)*", re.UNICODE)
_IMAGE_MARKDOWN = re.compile(r"!\[[^\]\n]*\]\(.*\)")
_SENTENCE_END = re.compile(r"""[.!?]+(?:["'”’)]*)?(?=\s|$)""")
_ABBREVIATION = re.compile(
    r"\b(?:(?:[A-Za-z]\.){2,}|(?:Dr|Mr|Mrs|Ms|Prof|Sr|Jr|vs|e\.g|i\.e)\.)", re.I
)
_PLACEHOLDER = re.compile(
    r"\[(?:insert|add|link|reference|placeholder|todo)\b[^\]]*\]"
    r"|\b(?:TODO|TBD|TK)\b|(?:example\.(?:com|net|org)|yourwebsite\.com)\b",
    re.I,
)
_ENDINGS = {
    "cta": "CTA",
    "call to action": "CTA",
    "faq": "FAQs",
    "faqs": "FAQs",
    "frequently asked questions": "FAQs",
    "conclusion": "Conclusion",
    "final thoughts": "Final Thoughts",
}


@dataclass(frozen=True)
class _Section:
    level: int
    title: str
    lines: list[str]


def markdown_link_parts(match: re.Match[str]) -> tuple[str, str]:
    return (
        _MARKDOWN_ESCAPE.sub(r"\1", unescape(match.group("anchor"))).strip(),
        _MARKDOWN_ESCAPE.sub(r"\1", unescape(match.group("url")).strip("<>")),
    )


def _matches(text: str, keyword: str) -> list[str]:
    phrase = r"\s+".join(re.escape(word) for word in keyword.split())
    return re.findall(rf"(?<!\w){phrase}(?!\w)", text, re.IGNORECASE) if phrase else []


def validate_blog_titles(*, seo_title: str, blog_title: str, primary_keyword: str) -> list[str]:
    issues = []
    if not primary_keyword.strip():
        return ["A primary keyword is required."]
    if len(seo_title.strip()) > 60:
        issues.append(f"SEO title has {len(seo_title.strip())} characters. The maximum is 60.")
    phrase = r"\s+".join(re.escape(word) for word in primary_keyword.split())
    if not re.match(rf"^{phrase}(?!\w)", seo_title.strip(), re.IGNORECASE):
        issues.append("SEO title must begin with the complete primary keyword.")
    if not _matches(blog_title, primary_keyword):
        issues.append("Blog title must contain the complete primary keyword.")
    return issues


def validate_blog_article(
    *,
    seo_title: str,
    blog_title: str,
    markdown: str,
    primary_keyword: str,
    supporting_keywords: Sequence[str],
    website_domain: str,
    approved_links: Sequence[BlogLink | Mapping[str, Any]],
    ending_section: str,
    incomplete: bool = False,
    verified_reference_urls: Sequence[str] | None = None,
    legacy_internal_links: bool = False,
    minimum_word_count: int = 0,
    website_blog: bool = False,
) -> list[str]:
    issues = validate_blog_titles(
        seo_title=seo_title, blog_title=blog_title, primary_keyword=primary_keyword
    )
    if incomplete:
        issues.append("The article generation provider returned an incomplete response.")
    if not markdown.strip():
        return [*issues, "The Markdown article is empty."]

    if website_blog:
        first_line, _, body = markdown.lstrip().partition("\n")
        heading = _HEADING.fullmatch(first_line)
        if not heading or heading.group(1) != "#":
            issues.append("Start the article with exactly one H1.")
        else:
            if heading.group(2).strip() != blog_title.strip():
                issues.append("The H1 must match the blog title.")
            markdown = body

    intro, *sections = _sections(markdown)
    intro_paragraphs, intro_list_items = _paragraphs(intro)
    if len(intro_paragraphs) != 1 or intro_list_items:
        issues.append("The introduction must contain exactly one prose paragraph.")
    intro_text = _prose(" ".join(intro_paragraphs))
    intro_words = len(_WORD.findall(intro_text))
    if intro_words > 100:
        issues.append(f"The introduction has {intro_words} words. The maximum is 100.")
    intro_occurrences = len(_matches(intro_text, primary_keyword))
    if primary_keyword.strip() and intro_occurrences != 1:
        issues.append(
            f"The introduction must contain the primary keyword exactly once. "
            f"Found {intro_occurrences} occurrences."
        )

    issues.extend(_heading_issues(sections, ending_section))
    keywords = list(
        dict.fromkeys(
            keyword.strip().casefold()
            for keyword in (primary_keyword, *supporting_keywords)
            if keyword.strip()
        )
    )
    full_prose = _prose(markdown)
    word_count = len(_WORD.findall(full_prose))
    if word_count < minimum_word_count:
        issues.append(
            f"The article has {word_count} words. The minimum is {minimum_word_count}."
        )
    for keyword in keywords:
        if keyword != primary_keyword.strip().casefold() and not _matches(full_prose, keyword):
            issues.append(f"Supporting keyword “{keyword}” is missing from the article.")
        if any(
            _matches(_prose(next(part for part in match.groups() if part is not None)), keyword)
            for match in _BOLD.finditer(markdown)
        ):
            issues.append(f"Keyword “{keyword}” appears in bold formatting.")

    for section in (intro, *sections):
        paragraphs, list_items = _paragraphs(section)
        label = f"under “{section.title}”" if section.level else "in the introduction"
        if section.level and not 1 <= len(paragraphs) <= 2:
            issues.append(f"Use one or two prose paragraphs {label}. Found {len(paragraphs)}.")
        for index, paragraph in enumerate((*paragraphs, *list_items), start=1):
            text = _prose(paragraph)
            for keyword in keywords:
                if len(_matches(text, keyword)) > 1:
                    issues.append(f"Keyword “{keyword}” repeats in text block {index} {label}.")
            for sentence_index, sentence in enumerate(_sentences(text), start=1):
                count = len(_WORD.findall(sentence))
                if count >= 20:
                    issues.append(
                        f"Sentence {sentence_index} in text block {index} {label} "
                        f"has {count} words. Use fewer than 20."
                    )
    issues.extend(
        _link_issues(
            markdown,
            "\n".join(intro.lines),
            website_domain,
            approved_links,
            verified_reference_urls,
            legacy_internal_links=legacy_internal_links,
            website_blog=website_blog,
        )
    )
    if _PLACEHOLDER.search(markdown):
        issues.append("The article contains a placeholder that needs to be replaced.")
    if re.search(r"^ {0,3}(?:```|~~~)", markdown, re.M):
        issues.append(
            "The article contains a code fence. Return the complete article as Markdown prose."
        )
    if re.search(r"</?[A-Za-z][A-Za-z0-9]*(?:\s[^<>]*)?>", markdown):
        issues.append("Write the article in Markdown without HTML tags.")
    final_paragraphs, final_items = _paragraphs(sections[-1] if sections else intro)
    final_text = _prose(
        final_items[-1] if final_items else (final_paragraphs[-1] if final_paragraphs else "")
    )
    if not re.search(r"""[.!?]["'”’)]*\s*$""", final_text) or final_text.rstrip().endswith(
        ("...", "…")
    ):
        issues.append("The final text does not end with a complete sentence.")
    return issues


def _sections(markdown: str) -> list[_Section]:
    sections = [_Section(0, "Introduction", [])]
    for line in markdown.splitlines():
        heading = _HEADING.fullmatch(line)
        if heading:
            sections.append(_Section(len(heading.group(1)), heading.group(2).strip(), []))
        else:
            sections[-1].lines.append(line)
    return sections


def _paragraphs(section: _Section) -> tuple[list[str], list[str]]:
    paragraphs, list_items = [], []
    pending: list[str] = []
    list_pending: list[str] = []
    for raw_line in (*section.lines, ""):
        line = raw_line.strip()
        if _IMAGE_MARKDOWN.fullmatch(line):
            if pending:
                paragraphs.append(" ".join(pending))
                pending = []
            if list_pending:
                list_items.append(" ".join(list_pending))
                list_pending = []
            continue
        item = _LIST_ITEM.match(line)
        if item or not line:
            if pending:
                paragraphs.append(" ".join(pending))
                pending = []
            if list_pending:
                list_items.append(" ".join(list_pending))
                list_pending = []
            if item:
                list_pending.append(line[item.end() :])
        elif list_pending:
            list_pending.append(line)
        else:
            pending.append(line)
    return paragraphs, list_items


def _heading_issues(sections: Sequence[_Section], selected: str) -> list[str]:
    issues = []
    if not sections or sections[0].level != 2:
        issues.append("The first heading after the introduction must be H2.")
    if not any(section.level == 3 for section in sections):
        issues.append("The article must contain at least one H3 heading.")
    previous = 1
    for section in sections:
        if section.level == 1 or section.level > previous + 1:
            issues.append(f"Heading “{section.title}” breaks the H2/H3 heading hierarchy.")
        previous = section.level
    expected = _ENDINGS.get(selected.strip().casefold().replace("_", " "))
    if expected is None:
        issues.append("Choose CTA, FAQs, Conclusion, or Final Thoughts as the ending section.")
        return issues
    found = [
        (index, section, _ENDINGS.get(_prose(section.title).casefold().rstrip(":")))
        for index, section in enumerate(sections)
    ]
    endings = [(index, section, ending) for index, section, ending in found if ending]
    if len(endings) != 1:
        issues.append(f"Include exactly one ending section ({expected}). Found {len(endings)}.")
    else:
        index, section, actual = endings[0]
        if actual != expected:
            issues.append(f"The ending is {actual}. Use the selected {expected} section.")
        if section.level != 2 or any(item.level == 2 for item in sections[index + 1 :]):
            issues.append("The selected ending section must be the last H2 section.")
    return issues


def _prose(markdown: str) -> str:
    text = _IMAGE_MARKDOWN.sub("", markdown)
    text = MARKDOWN_LINK.sub(lambda match: markdown_link_parts(match)[0], text)
    text = re.sub(r"<[^>]*>", "", text)
    return _MARKDOWN_ESCAPE.sub(r"\1", unescape(text)).replace("**", "").replace("__", "").strip()


def _sentences(text: str) -> list[str]:
    masked = _ABBREVIATION.sub(lambda match: match.group().replace(".", "·"), text)
    return [sentence.strip() for sentence in _SENTENCE_END.split(masked) if sentence.strip()]


def _link_issues(
    markdown: str,
    intro: str,
    domain: str,
    approved_links: Sequence[BlogLink | Mapping[str, Any]],
    verified_reference_urls: Sequence[str] | None,
    *,
    legacy_internal_links: bool,
    website_blog: bool,
) -> list[str]:
    issues = []
    approved: dict[str, tuple[str, str]] = {}
    for item in approved_links:
        url, kind = (
            (item.url, item.content_type)
            if isinstance(item, BlogLink)
            else (str(item.get("url", "")), str(item.get("content_type", "")))
        )
        identity = link_url_identity(url)
        if identity and is_same_site(url, domain):
            approved[identity] = (url, kind)
    home_urls = {identity for identity, item in approved.items() if item[1] == "homepage"}
    external = set(verified_reference_urls) if verified_reference_urls is not None else None
    internal: list[str] = []
    kinds: list[str] = []
    used_anchors: set[str] = set()
    for match in MARKDOWN_LINK.finditer(markdown):
        anchor, url = markdown_link_parts(match)
        if not descriptive_anchor(_prose(anchor)):
            issues.append(f"Link to “{url or '(empty URL)'}” needs descriptive anchor text.")
        if not valid_article_url(url):
            issues.append(
                f"“{url or '(empty URL)'}” is not a valid absolute HTTP(S) Markdown link."
            )
            continue
        if not is_same_site(url, domain):
            if external is not None and url not in external:
                issues.append(f"External link “{url}” was not supplied as a verified reference.")
            continue
        identity = link_url_identity(url)
        internal.append(identity)
        anchor_key = anchor_identity(_prose(anchor))
        if not legacy_internal_links and anchor_key in used_anchors:
            issues.append(
                f"Use different anchor text for each internal link. Repeated: “{anchor}”."
            )
        if anchor_key:
            used_anchors.add(anchor_key)
        target = approved.get(identity)
        if target is None or url != target[0]:
            issues.append(f"Internal link “{url}” does not match an approved Content Library URL.")
        if target:
            kinds.append(target[1])
    unparsed = MARKDOWN_LINK.sub("", markdown)
    if re.search(r"\]\s*\(|\]\s*\[|<\s*a\b|https?://|^ {0,3}\[[^\]]+\]:", unparsed, re.I | re.M):
        issues.append("Write each link as [descriptive anchor text](absolute URL) in Markdown.")
    minimum = 3 if legacy_internal_links else MIN_BLOG_INTERNAL_LINKS
    maximum = 5 if legacy_internal_links else MAX_BLOG_INTERNAL_LINKS
    if website_blog:
        minimum = maximum = WEBSITE_BLOG_INTERNAL_LINKS
        pages = sum(kind in PAGE_TYPES for kind in kinds)
        posts = kinds.count(BLOG_TYPE)
        if pages != WEBSITE_BLOG_LINKS_PER_TYPE or posts != WEBSITE_BLOG_LINKS_PER_TYPE:
            issues.append(
                "Include 2 regular or game page links and 2 blog post links. "
                f"Found {pages} pages and {posts} posts."
            )
    if not (minimum <= len(internal) <= maximum) or len(set(internal)) != len(internal):
        required = str(minimum) if minimum == maximum else f"{minimum} to {maximum}"
        issues.append(
            f"Use {required} distinct internal "
            f"Markdown links. Found {len(internal)} links across {len(set(internal))} URLs."
        )
    if (
        minimum <= len(approved) <= maximum
        and set(internal) != set(approved)
    ):
        missing = len(set(approved) - set(internal))
        if missing:
            issues.append(
                f"Include all {len(approved)} selected approved internal links once each "
                f"(missing {missing})."
            )
    if kinds.count("homepage") != 1:
        issues.append(
            f"Expected 1 approved homepage link. Found {kinds.count('homepage')}."
        )
    elif not legacy_internal_links and internal[0] not in home_urls:
        issues.append("Use the homepage as the first internal link.")
    intro_home = sum(
        link_url_identity(markdown_link_parts(match)[1]) in home_urls
        for match in MARKDOWN_LINK.finditer(intro)
    )
    if intro_home != 1:
        issues.append(
            f"Place exactly one approved homepage link in the introduction. Found {intro_home}."
        )
    logger.info(
        "Checked blog Markdown internal links for %s: %s internal (%s unique), %s issue(s)",
        domain,
        len(internal),
        len(set(internal)),
        len(issues),
        extra={
            "structured_extra": {
                "domain": domain,
                "internal_link_count": len(internal),
                "unique_internal_link_count": len(set(internal)),
                "approved_link_count": len(approved),
                "issue_count": len(issues),
            }
        },
    )
    return issues
