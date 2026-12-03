import httpx

from app.services.publishers.backlinks import backlink_exists
from app.services.publishers.facebook import FacebookPagesAdapter


def test_facebook_uses_actual_permalink_without_profile_fallback() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.params["fields"] == "permalink_url"
        data = {"permalink_url": permalink} if request.url.path.endswith("/123_456") else {}
        return httpx.Response(200, json=data)

    permalink = "https://www.facebook.com/123/posts/456"
    adapter = FacebookPagesAdapter(transport=httpx.MockTransport(respond))
    assert adapter._fetch_permalink(ext_id="123_999", token="fake") is None
    assert adapter._fetch_permalink(ext_id="123_456", token="fake") == permalink


def test_backlink_checks_anchors_and_refuses_a_profile_redirect() -> None:
    target = "https://example.com/posts/test/?utm_source=facebook"
    permalink = "https://www.facebook.com/123/posts/456"
    html = '<a href="https://example.com/posts/test">Read more</a>'
    assert backlink_exists(html, permalink=permalink, final_url=permalink, target=target) is True
    assert backlink_exists(
        f"<p>{target}</p>", permalink=permalink, final_url=permalink, target=target,
    ) is False
    assert backlink_exists(
        html, permalink=permalink, final_url="https://www.facebook.com/123", target=target,
    ) is None
