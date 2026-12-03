from __future__ import annotations

from urllib.parse import urlparse

from bs4 import BeautifulSoup

from app.models.social_profile import SocialProfile
from app.services.scanner.url_normalizer import normalize_url


def _normalized_link(url: str | None, *, base_url: str | None = None) -> str | None:
    if not url:
        return None
    try:
        normalized = normalize_url(url, base_url=base_url)
        source = urlparse(url)
        if (
            urlparse(normalized).scheme not in {"http", "https"}
            or source.username is not None
            or source.password is not None
        ):
            return None
        return normalized
    except ValueError:
        return None


def publication_permalink(
    url: str | None, profile: SocialProfile | None, platform: str | None = None
) -> str | None:
    """Suppress legacy or newly supplied profile links in post permalink fields."""
    normalized = _normalized_link(url)
    if not normalized or not url or urlparse(url).scheme not in {"http", "https"}:
        return None
    if profile is None:
        return url
    profile_url = _normalized_link(profile.profile_url)
    if profile_url and normalized.removeprefix("http://").removeprefix("https://") == (
        profile_url.removeprefix("http://").removeprefix("https://")
    ):
        return None
    parsed = urlparse(normalized)
    if (
        platform == "facebook"
        and parsed.hostname in {"www.facebook.com", "facebook.com", "m.facebook.com"}
        and profile.external_account_id
        and parsed.path == f"/{profile.external_account_id}"
    ):
        return None
    return url


def property_authorizes_url(property_url: str, url: str) -> bool:
    if property_url.startswith("sc-domain:"):
        domain = property_url.removeprefix("sc-domain:").lower()
        host = urlparse(url).hostname or ""
        return host == domain or host.endswith("." + domain)
    return bool(property_url) and url.startswith(property_url.rstrip("/") + "/")


def backlink_exists(markup: str, *, permalink: str, final_url: str, target: str) -> bool | None:
    """Return None when the request did not reach the recorded post."""
    if _normalized_link(permalink) != _normalized_link(final_url):
        return None
    normalized_target = _normalized_link(target)
    if not normalized_target:
        return None
    page = BeautifulSoup(markup, "html.parser")
    return any(
        _normalized_link(str(link["href"]), base_url=final_url) == normalized_target
        for link in page.find_all("a", href=True)
    )
