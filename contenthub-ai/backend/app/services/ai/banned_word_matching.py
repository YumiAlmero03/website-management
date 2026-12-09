from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Iterator, Mapping
from html import unescape
from typing import TypedDict

from bs4 import BeautifulSoup
from markdownify import markdownify

_SKIP = "\0"
_ATX_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)\s*$")
_SETEXT_HEADING = re.compile(r"^ {0,3}(=+|-+)\s*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_THEMATIC_BREAK = re.compile(r"^ {0,3}(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})$")
_REFERENCE_DEFINITION = re.compile(r"^ {0,3}\[[^\]\n]+\]:\s*\S")
_REFERENCE_WITHOUT_TITLE = re.compile(r"^ {0,3}\[[^\]\n]+\]:\s*(?:<[^<>\n]+>|\S+)\s*$")
_REFERENCE_TITLE = re.compile(r'''^\s+(?:"[^"\n]*"|'[^'\n]*'|\([^()\n]*\))\s*$''')
_LIST_MARKER = re.compile(r"^\s*(?:[-+*]|\d+[.)])\s+")
_QUOTE_MARKER = re.compile(r"^\s*(?:>\s*)+")
_LINK_LABEL = r"(?P<label>(?:\\.|[^\[\]\\\n]|\[[^\[\]\n]*\])*)"
_LINK_DESTINATION_ATOM = r"(?:\\.|[^()<>\s\\])"
_INLINE_LINK = re.compile(
    rf"(?<!\\)(?P<image>!)?\[{_LINK_LABEL}\]"
    rf"\(\s*(?:<[^<>\r\n]+>|(?:{_LINK_DESTINATION_ATOM}|"
    rf"\((?:{_LINK_DESTINATION_ATOM}|\({_LINK_DESTINATION_ATOM}*\))*\))*)"
    r"""(?:[ \t]+(?:"[^"\n]*"|'[^'\n]*'|\([^()\n]*\)))?\s*\)"""
)
_REFERENCE_LINK = re.compile(rf"(?<!\\)(?P<image>!)?\[{_LINK_LABEL}\]\[[^\]\n]*\]")
_INLINE_CODE = re.compile(r"(?<![`\\])(`+)(?!`).*?(?<!`)\1(?!`)", re.S)
_AUTOLINK = re.compile(r"<(?:[a-z][a-z0-9+.-]*:\S+|[^<>\s]+@[^<>\s]+)>", re.I)
_HTML_MARKUP = re.compile(r"<\/?[a-zA-Z][a-zA-Z0-9:-]*(?=\s|[/>])")
_HTML_COMMENT = re.compile(r"<!--.*?(?:-->|$)", re.S)
_HTML_COMMENT_END = re.compile(r"-->")
_HTML_HIDDEN_TAG = re.compile(r"^ {0,3}<(script|style|template|pre|code)(?=\s|>)", re.I)
_HTML_PROSE_BLOCKS = (
    "address", "article", "aside", "blockquote", "dd", "div", "dl", "dt", "fieldset",
    "figcaption", "figure", "footer", "header", "h1", "h2", "h3", "h4", "h5", "h6", "hr",
    "li", "main", "nav", "ol", "p", "section", "table", "td", "th", "tr", "ul",
)
_ASTERISK_EMPHASIS = re.compile(r"(?<![\\*])(\*{1,3})(?![\s*])(.+?)(?<!\s)\1(?!\*)", re.S)
_UNDERSCORE_EMPHASIS = re.compile(
    r"(?<![\w\\])(_{1,3})(?![\s_])(.+?)(?<!\s)\1(?!\w)", re.S,
)
_STRIKETHROUGH = re.compile(r"(?<![\\~])~~(?!\s)(.+?)(?<!\s)~~(?!~)", re.S)
_ESCAPE = re.compile(r"\\([!\[\]()*_~#`])")
_NON_PROSE = re.compile(
    r"(?:[a-z][a-z0-9+.-]*://|(?:mailto|tel):|www\.)[^\s<>\x00]+"
    r"|\b[\w.+-]+@[\w.-]+\.\w+"
    r"|(?<![\w@#])[@#]\w[\w.-]*"
    r"|(?<!\w)(?:[A-Za-z]:[\\/]|(?:\.{1,2})?/)[\w./%+~?=&#\\-]+"
    r"|\b\w+(?:(?:[./]|::|->)\w+)+"
    r"|(?<!\w)[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b"
    r"|\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b"
    r"|\b[a-z]\w*(?=\([^()\s]*\))",
    re.IGNORECASE,
)
_ENDINGS = {
    "cta", "call to action", "faq", "faqs", "frequently asked questions",
    "conclusion", "final thoughts",
}


class BannedWordViolation(TypedDict):
    phrase: str
    section: str
    count: int


def normalize_banned_phrase(value: str) -> str:
    """Normalize presentation and whitespace while preserving the entered capitalization."""
    return " ".join(unicodedata.normalize("NFKC", value).split())


def banned_phrase_key(value: str) -> str:
    return normalize_banned_phrase(value).casefold()


def _remove_hidden_html(soup: BeautifulSoup) -> None:
    for element in soup.find_all(("script", "style", "template", "pre", "code", "img")):
        if element.parent is not None:
            element.replace_with(_SKIP)
    for element in soup.find_all("br"):
        element.replace_with(" ")


def _visible_prose(text: str) -> str:
    text = _INLINE_CODE.sub(_SKIP, text)
    text = _AUTOLINK.sub(_SKIP, text)
    text = _HTML_COMMENT.sub(_SKIP, text)
    for pattern in (_INLINE_LINK, _REFERENCE_LINK):
        text = pattern.sub(lambda match: _SKIP if match["image"] else match["label"], text)
    if _HTML_MARKUP.search(text):
        soup = BeautifulSoup(text, "html.parser")
        _remove_hidden_html(soup)
        for element in soup.find_all(_HTML_PROSE_BLOCKS):
            element.insert_before(_SKIP)
            element.insert_after(_SKIP)
        text = soup.get_text()
    # Strip delimiters before recognizing bare links and identifiers in their visible contents.
    for pattern, group in (
        (_ASTERISK_EMPHASIS, r"\2"), (_UNDERSCORE_EMPHASIS, r"\2"), (_STRIKETHROUGH, r"\1"),
    ):
        text = pattern.sub(group, text)
    return _NON_PROSE.sub(_SKIP, unescape(_ESCAPE.sub(r"\1", text)))


def _markdown_blocks(markdown: str) -> Iterator[tuple[int, str]]:
    """Yield plain paragraph blocks and the headings that delimit article sections."""
    paragraph: list[str] = []
    fence = ""
    hidden_html_end: re.Pattern[str] | None = None
    may_have_reference_title = False
    for line in markdown.splitlines():
        if hidden_html_end is not None:
            close = hidden_html_end.search(line)
            if close is None:
                continue
            hidden_html_end = None
            line = line[close.end():]
        if may_have_reference_title and _REFERENCE_TITLE.fullmatch(line):
            may_have_reference_title = False
            continue
        reference_definition = bool(_REFERENCE_DEFINITION.match(line))
        may_have_reference_title = bool(
            reference_definition and _REFERENCE_WITHOUT_TITLE.fullmatch(line),
        )
        delimiter = _FENCE.match(line)
        if fence:
            if (
                delimiter
                and delimiter[1].startswith(fence)
                and not delimiter[2].strip()
            ):
                fence = ""
            continue
        hidden = _HTML_HIDDEN_TAG.match(line)
        comment = line.startswith(("<!--", " <!--", "  <!--", "   <!--"))
        if hidden or comment:
            closing = re.compile(rf"</{hidden[1]}\s*>", re.I) if hidden else _HTML_COMMENT_END
            opening_end = hidden.end() if hidden else line.index("<!--") + 4
            if not closing.search(line, opening_end):
                if paragraph:
                    yield 0, "\n".join(paragraph)
                    paragraph.clear()
                hidden_html_end = closing
                continue
        heading = _ATX_HEADING.match(line)
        setext = _SETEXT_HEADING.fullmatch(line) if len(paragraph) == 1 else None
        if setext:
            yield (1 if setext[1][0] == "=" else 2), paragraph.pop()
            continue
        separator = (
            not line.strip()
            or delimiter
            or heading
            or reference_definition
            or _THEMATIC_BREAK.fullmatch(line)
            or _LIST_MARKER.match(line)
            or line.startswith(("    ", "\t"))
        )
        if separator and paragraph:
            yield 0, "\n".join(paragraph)
            paragraph.clear()
        if delimiter:
            fence = delimiter[1]
        elif heading:
            yield len(heading[1]), re.sub(r"[ \t]+#+[ \t]*$", "", heading[2])
        elif line.startswith(("    ", "\t")) and not _LIST_MARKER.match(line):
            # Indented code blocks have no visible article prose.
            continue
        elif line.strip() and not (reference_definition or _THEMATIC_BREAK.fullmatch(line)):
            paragraph.append(_LIST_MARKER.sub("", _QUOTE_MARKER.sub("", line)))
    if paragraph:
        yield 0, "\n".join(paragraph)


class BannedWordMatcher:
    def __init__(self, phrases: Iterable[str]) -> None:
        unique: dict[str, str] = {}
        for phrase in phrases:
            key = banned_phrase_key(phrase)
            if key:
                unique.setdefault(key, normalize_banned_phrase(phrase))
        self.phrases = tuple(unique.values())
        self._patterns = tuple(
            (phrase, re.compile(rf"(?<!\w){re.escape(key)}(?!\w)"))
            for key, phrase in unique.items()
        )

    def check(self, text: str, section: str) -> list[BannedWordViolation]:
        """Check visible prose in a caption or metadata field, including inline Markdown."""
        return self._check(_visible_prose(text), section) if self._patterns else []

    def check_keyword(
        self, keyword: str, section: str = "Primary keyword",
    ) -> list[BannedWordViolation]:
        """Check a configured phrase directly, before using it as a generation requirement."""
        return self._check(keyword, section)

    def check_fields(self, fields: Mapping[str, str]) -> list[BannedWordViolation]:
        return [
            violation
            for section, text in fields.items()
            for violation in self.check(text, section)
        ]

    def check_markdown(self, markdown: str) -> list[BannedWordViolation]:
        if not self._patterns:
            return []
        counts: dict[tuple[str, str], int] = {}
        section = "Introduction"
        ending: tuple[int, str] | None = None
        for level, block in _markdown_blocks(markdown):
            text = _visible_prose(block)
            if level:
                heading = normalize_banned_phrase(text.replace(_SKIP, " ")) or "Untitled section"
                label = f"Heading ({heading})"
                if ending and level <= ending[0]:
                    ending = None
                if banned_phrase_key(heading.rstrip(": !?.")) in _ENDINGS:
                    ending = (level, heading)
                section = f"Ending ({ending[1]})" if ending else f"Body ({heading})"
            else:
                label = section
            for violation in self._check(text, label):
                key = (violation["phrase"], violation["section"])
                counts[key] = counts.get(key, 0) + violation["count"]
        return [
            {"phrase": phrase, "section": label, "count": count}
            for (phrase, label), count in counts.items()
        ]

    def check_html(self, html: str) -> list[BannedWordViolation]:
        if not self._patterns:
            return []
        soup = BeautifulSoup(html, "html.parser")
        _remove_hidden_html(soup)
        return self.check_markdown(markdownify(str(soup), heading_style="ATX"))

    def _check(self, text: str, section: str) -> list[BannedWordViolation]:
        normalized = banned_phrase_key(text)
        return [
            {"phrase": phrase, "section": section, "count": count}
            for phrase, pattern in self._patterns
            if (count := sum(1 for _match in pattern.finditer(normalized)))
        ]
