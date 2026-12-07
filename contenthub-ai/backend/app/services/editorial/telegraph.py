from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from app.core.exceptions import ValidationAppError
from app.services.editorial.editorial_service import sanitize_article_html

TELEGRAPH_API = "https://api.telegra.ph"
_TAGS = frozenset(
    {
        "a",
        "aside",
        "b",
        "blockquote",
        "br",
        "code",
        "em",
        "figcaption",
        "figure",
        "h3",
        "h4",
        "hr",
        "i",
        "img",
        "li",
        "ol",
        "p",
        "pre",
        "s",
        "strong",
        "u",
        "ul",
    }
)
_HEADINGS = {"h1": "h3", "h2": "h3", "h5": "h4", "h6": "h4"}
_INLINE_PARENT_TAGS = frozenset(
    {
        "p", "li", "blockquote", "aside", "figcaption",
        "h3", "h4", "a", "b", "em", "i", "s", "strong", "u",
    }
)


def page_content(html: str) -> str:
    def nodes(element: Any) -> list[Any]:
        if isinstance(element, Comment):
            return []
        if isinstance(element, NavigableString):
            text = str(element)
            if text.strip():
                return [text]
            if (
                text
                and isinstance(element.parent, Tag)
                and element.parent.name in _INLINE_PARENT_TAGS
                and element.previous_sibling is not None
                and element.next_sibling is not None
            ):
                return [" "]
            return []
        if not isinstance(element, Tag):
            return []
        children = [node for child in element.children for node in nodes(child)]
        name = _HEADINGS.get(element.name, element.name)
        if name not in _TAGS:
            return children
        node: dict[str, Any] = {"tag": name}
        if children:
            node["children"] = children
        attribute = {"a": "href", "img": "src"}.get(name)
        url = element.get(attribute) if attribute else None
        if isinstance(url, str):
            parsed = urlsplit(url)
            if parsed.scheme in {"http", "https"} and parsed.hostname and parsed.username is None:
                node["attrs"] = {attribute: url}
        if name == "img" and "attrs" not in node:
            return []
        return [node]

    html = sanitize_article_html(html)
    payload = [
        node for child in BeautifulSoup(html, "html.parser").children for node in nodes(child)
    ]
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if not payload or len(encoded.encode()) > 64 * 1024:
        raise ValidationAppError("Telegraph content must be nonempty and fit its 64 KB limit.")
    return encoded
