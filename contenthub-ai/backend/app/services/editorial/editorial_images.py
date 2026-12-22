from __future__ import annotations

from typing import Any

from bs4 import BeautifulSoup, Tag

from app.models.editorial import is_website_blog_topic

ENDING_HEADING_LABELS = frozenset({"call to action", "faqs", "conclusion", "final thoughts"})


def is_editorial_medium_article(
    topic: Any,
    *,
    medium: Any = None,
    destination_context: dict[str, Any] | None = None,
) -> bool:
    """Return True only when a topic targets an active editorial medium article."""
    if topic is None:
        return False
    if getattr(topic, "medium_id", None) is None or is_website_blog_topic(topic):
        return False
    if getattr(topic, "article_type", "article") != "article":
        return False
    if medium is not None:
        return (
            getattr(medium, "category", None) == "editorial"
            and not bool(getattr(medium, "is_archived", False))
        )
    if destination_context is not None:
        return destination_context.get("category", "editorial") == "editorial"
    return False


def build_editorial_featured_image_prompt(
    *,
    title: str,
    focus_keyphrase: str = "",
    meta_description: str = "",
    custom_prompt: str | None = None,
) -> str:
    """Build an editorial featured image prompt from custom input or article metadata."""
    if custom_prompt is not None and custom_prompt.strip():
        return custom_prompt.strip()[:1500]
    parts = [f"Featured editorial article image for '{title.strip() or 'Medium blog article'}'"]
    if focus_keyphrase.strip():
        parts.append(f"Topic focus: {focus_keyphrase.strip()}")
    if meta_description.strip():
        parts.append(f"Context: {meta_description.strip()}")
    return ". ".join(parts)[:1500]


def build_editorial_inline_image_prompt(*, heading: str, title: str) -> str:
    """Build an inline article section image prompt matching the editorial workflow."""
    clean_heading = heading.strip() or "Article overview"
    clean_title = title.strip() or "Editorial article"
    return (
        f"Create an original, text-free editorial illustration for the article section "
        f"'{clean_heading}' in '{clean_title}'. Keep it conceptual, accurate to the topic, "
        "and free of logos or watermarks."
    )[:1500]


def html_inline_image_placements(
    body_html: str,
    *,
    max_images: int = 2,
    fallback_heading: str = "Article overview",
) -> tuple[BeautifulSoup, list[tuple[str, Tag]]]:
    """Select up to `max_images` editorial section anchors in HTML for inline images."""
    soup = BeautifulSoup(body_html or "", "html.parser")
    if max_images <= 0:
        return soup, []

    sections: list[tuple[str, list[Tag]]] = []
    for h2 in soup.find_all("h2"):
        heading_text = " ".join(h2.stripped_strings)
        if not heading_text:
            continue
        blocks: list[Tag] = []
        sibling = h2.find_next_sibling()
        while sibling is not None:
            if isinstance(sibling, Tag):
                if sibling.name == "h2":
                    break
                if sibling.name in {"p", "ul", "ol", "blockquote"} and sibling.get_text(
                    " ", strip=True
                ):
                    blocks.append(sibling)
            sibling = sibling.find_next_sibling()
        if blocks:
            sections.append((heading_text, blocks))

    non_ending = [
        section
        for section in sections
        if section[0].strip().casefold() not in ENDING_HEADING_LABELS
    ]
    candidates = non_ending or sections

    selected: list[tuple[str, Tag]] = []
    used_tags: set[int] = set()
    if candidates:
        depth = max(len(blocks) for _, blocks in candidates)
        for index in range(depth):
            for heading_text, blocks in candidates:
                if index >= len(blocks):
                    continue
                tag = blocks[index]
                if id(tag) in used_tags:
                    continue
                selected.append((heading_text, tag))
                used_tags.add(id(tag))
                if len(selected) >= max_images:
                    return soup, selected
        return soup, selected

    paragraphs = [
        tag for tag in soup.find_all("p") if isinstance(tag, Tag) and tag.get_text(" ", strip=True)
    ]
    if paragraphs:
        anchor_indices = [0] if len(paragraphs) == 1 else [0, min(len(paragraphs) - 1, 2)]
        for idx in anchor_indices:
            tag = paragraphs[idx]
            if id(tag) not in used_tags:
                selected.append((fallback_heading, tag))
                used_tags.add(id(tag))
                if len(selected) >= max_images:
                    break
    return soup, selected


def insert_inline_image_html(
    soup: BeautifulSoup,
    target: Tag,
    *,
    image_url: str,
    alt_text: str,
) -> None:
    """Insert a clean `<figure><img></figure>` right after `target`."""
    figure = soup.new_tag("figure")
    img = soup.new_tag("img", src=image_url, alt=alt_text[:255])
    figure.append(img)
    target.insert_after(figure)
