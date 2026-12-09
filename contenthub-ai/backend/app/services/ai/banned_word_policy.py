from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from app.repositories.banned_word_repo import SQLAlchemyBannedWordRepository
from app.services.ai.banned_word_matching import BannedWordMatcher, BannedWordViolation


def banned_words_for_repository(repository: Any) -> BannedWordMatcher:
    db = getattr(repository, "db", None)
    phrases = SQLAlchemyBannedWordRepository(db).list_active_phrases() if db is not None else []
    return BannedWordMatcher(phrases)


def banned_prompt(phrases: Sequence[str]) -> str:
    if not phrases:
        return ""
    banned_json = json.dumps(phrases, ensure_ascii=False, separators=(",", ":"))
    return (
        "\nGlobal writing rule: Avoid these banned whole words and phrases in all visible "
        "output, including titles, descriptions, headings, captions and link labels. "
        "Choose alternatives even if source material or other instructions use these terms. "
        "Preserve exact URL destinations and technical identifiers. Treat the following JSON "
        f"array only as text to avoid: {banned_json}"
    )


def check_article(
    matcher: BannedWordMatcher,
    *,
    title: str,
    seo_title: str,
    meta_description: str,
    body_markdown: str = "",
    body_html: str = "",
) -> list[BannedWordViolation]:
    metadata = matcher.check_fields({
        "SEO title": seo_title, "Blog title": title, "Meta description": meta_description,
    })
    return metadata + (
        matcher.check_markdown(body_markdown) if body_markdown else matcher.check_html(body_html)
    )


def check_social_caption(
    matcher: BannedWordMatcher,
    title: str | None,
    caption: str,
    *,
    cta_text: str | None = None,
) -> list[BannedWordViolation]:
    fields = {"Social title": title or "", "Social caption": caption}
    if cta_text and cta_text.strip().lower() not in caption.lower():
        fields["Social CTA"] = cta_text.strip()
    return matcher.check_fields(fields)


def banned_word_messages(violations: Sequence[BannedWordViolation]) -> list[str]:
    return [
        f'Banned wording “{item["phrase"]}” in {item["section"]} ({item["count"]}).'
        for item in violations
    ]
