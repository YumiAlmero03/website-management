from app.config import Settings
from app.services.content.extractor import ContentExtractionEngine
from app.services.scanner.base import DiscoveredCandidate


def test_extracts_document_title_and_primary_content_for_each_page(test_settings: Settings):
    extractor = ContentExtractionEngine(settings=test_settings)
    pages = (
        ("privacy", "Privacy policy", "You can request a copy of your personal information."),
        ("support", "Support center", "Contact our support team for help with your account."),
    )
    content_hashes = set()
    for path, title, copy in pages:
        page = extractor.extract_from_html(
            f"""
            <html><head><title>{title} | Example</title>
              <meta property="og:title" content="Example Website">
              <meta name="description" content="Read about {title.lower()}.">
            </head><body>
              <header><h1>Example Website</h1></header>
              <section><p>{'Shared homepage text. ' * 40}</p></section>
              <main>
                <div hidden><h1>Hidden placeholder</h1><p>Invisible template copy.</p></div>
                <h1>{title}</h1><p>{copy}</p>
              </main>
            </body></html>
            """,
            page_url=f"https://example.com/{path}",
            domain="example.com",
        )

        assert page.title == f"{title} | Example"
        assert page.h1_text == title
        assert page.headings == [title]
        assert page.meta_description == f"Read about {title.lower()}."
        assert page.markdown_content == f"# {title}\n\n{copy}"
        assert "Shared homepage text" not in page.original_content
        content_hashes.add(page.content_hash)

    assert len(content_hashes) == len(pages)


def test_keeps_short_page_content_when_feed_contains_an_excerpt(test_settings: Settings):
    extractor = ContentExtractionEngine(settings=test_settings)
    url = "https://example.com/support"
    candidate = DiscoveredCandidate(
        url=url,
        normalized_url=url,
        source_method="rss",
        raw_html="<p>This older copy came from our RSS feed.</p>",
    )
    page = extractor.extract_from_html(
        '<meta property="og:title" content="Example Website">'
        '<div role="main"><h1>Support</h1><p>New contact details.</p></div>',
        page_url=url,
        domain="example.com",
        candidate=candidate,
    )

    assert page.title == "Support"
    assert page.markdown_content == "# Support\n\nNew contact details."

    empty_page = extractor.extract_from_html(
        "<html><head><title>Support</title></head><body></body></html>",
        page_url=url,
        domain="example.com",
        candidate=candidate,
    )

    assert empty_page.markdown_content == "This older copy came from our RSS feed."
