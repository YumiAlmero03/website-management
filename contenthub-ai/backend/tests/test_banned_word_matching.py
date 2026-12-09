from app.services.ai.banned_word_matching import (
    BannedWordMatcher,
    banned_phrase_key,
    normalize_banned_phrase,
)


def test_banned_phrases_normalize_and_count_whole_words() -> None:
    matcher = BannedWordMatcher(["  Free\u00a0 offer ", "FREE OFFER", "win", "Straße", ""])

    assert matcher.phrases == ("Free offer", "win", "Straße")
    assert normalize_banned_phrase("Ａ\tB\n C ") == "A B C"
    assert banned_phrase_key(" STRASSE ") == "strasse"
    assert matcher.check(
        "A FREE\tOFFER. Winners win and WIN. A free offer; not a free offering. STRASSE.",
        "Social caption",
    ) == [
        {"phrase": "Free offer", "section": "Social caption", "count": 2},
        {"phrase": "win", "section": "Social caption", "count": 2},
        {"phrase": "Straße", "section": "Social caption", "count": 1},
    ]


def test_markdown_article_reports_prose_by_visible_section() -> None:
    matcher = BannedWordMatcher(["sales pitch", "hype"])
    markdown = """
Here is a **sales**
_pitch_ with [hype](<https://example.test/reference> "sales pitch").

## Avoid _hype_

Do not write a sales pitch.

Write a SALES PITCH elsewhere.

## FAQs

### What should you avoid?

Avoid a sales pitch.
"""

    assert matcher.check_markdown(markdown) == [
        {"phrase": "sales pitch", "section": "Introduction", "count": 1},
        {"phrase": "hype", "section": "Introduction", "count": 1},
        {"phrase": "hype", "section": "Heading (Avoid hype)", "count": 1},
        {"phrase": "sales pitch", "section": "Body (Avoid hype)", "count": 2},
        {"phrase": "sales pitch", "section": "Ending (FAQs)", "count": 1},
    ]


def test_markdown_ignores_technical_identifiers_and_destinations() -> None:
    matcher = BannedWordMatcher(["risk", "risk flag", "risk_flag", "limited offer"])
    markdown = """
[Read documentation](https://example.test/risk/(offer) "risk flag")
and [view the risk flag][reference].

[reference]: /risk/ "risk flag"

    risk flag

```text
risk
```

Run `risk_flag`, consult risk.flag, call risk() or review /risk/.
Email risk@example.test instead of sharing @risk or #risk.
See https://example.test/risk, <https://example.test/risk>, and a limited `x` offer.
Review ![risk flag](/risk/). Open risk_flag and risk-8a56c849-5a8c-463b-93a4-ef085f34fd58.
"""

    assert matcher.check_markdown(markdown) == [
        {"phrase": "risk", "section": "Introduction", "count": 2},
        {"phrase": "risk flag", "section": "Introduction", "count": 1},
    ]
    assert matcher.check_keyword("use RISK_FLAG today") == [
        {"phrase": "risk_flag", "section": "Primary keyword", "count": 1},
    ]


def test_html_preserves_rendered_heading_and_inline_prose() -> None:
    matcher = BannedWordMatcher(["special offer", "hype"])
    html = """
<p><a href="https://example.test/hype">Special <strong>offer</strong></a></p>
<h2>Our <em>approach</em></h2>
<p>Special&nbsp;offer and a special<br>offer.</p>
<script>hype</script>
<pre><code>special offer</code></pre>
<p>Read <code>hype</code> first.</p>
<h2>Conclusion</h2>
<p>We avoid hype.</p>
"""

    assert matcher.check_html(html) == [
        {"phrase": "special offer", "section": "Introduction", "count": 1},
        {"phrase": "special offer", "section": "Body (Our approach)", "count": 2},
        {"phrase": "hype", "section": "Ending (Conclusion)", "count": 1},
    ]


def test_multiword_phrase_does_not_cross_paragraphs_or_list_items() -> None:
    matcher = BannedWordMatcher(["special offer"])

    assert matcher.check_markdown("Special\n\noffer.\n\n- Special\n- offer.") == []
    assert matcher.check_markdown("Special\n offer.") == [
        {"phrase": "special offer", "section": "Introduction", "count": 1},
    ]
    assert not BannedWordMatcher([]).check_fields({"Meta description": "special offer"})


def test_embedded_markdown_reference_details_and_html_code_are_not_prose() -> None:
    matcher = BannedWordMatcher(["risk", "flash offer"])
    markdown = r'''
[Read more](https://example.test/manual\)risk).

[manual]: /guide/
 "risk"

<!--

risk

-->

<pre>

risk

</pre>

<p>flash</p><p>offer</p>

Use namespace::risk or object->risk in your test.

The documented risk is real.
'''

    assert matcher.check_markdown(markdown) == [
        {"phrase": "risk", "section": "Introduction", "count": 1},
    ]
