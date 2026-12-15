from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse, urlunparse

import httpx
from bs4 import BeautifulSoup

from app.config import Settings
from app.services.publishers.backlinks import publication_permalink
from app.services.scanner.browser import PlaywrightFallbackAdapter
from app.services.scanner.exceptions import (
    BrowserUnavailableError,
    ResponseTooLargeError,
    ScannerError,
    SSRFBlockedError,
)
from app.services.scanner.robots import RobotsPolicyChecker
from app.services.scanner.security import SafeHttpFetcher
from app.services.scanner.url_normalizer import is_same_site, normalize_url

_LOGIN_PATH_HINTS = ("/login", "/signin", "/sign-in", "/auth/", "/accounts/login", "/checkpoint")
_LOGIN_TEXT_HINTS = (
    "log in to continue",
    "sign in to continue",
    "you must log in to continue",
    "create an account or log into",
)


@dataclass
class TechnicalInspectionResult:
    http_status: int | None = None
    final_url: str | None = None
    redirect_chain: list[str] = field(default_factory=list)
    http_accessible: bool = False
    login_required: bool = False
    robots_txt_allowed: bool | None = None
    meta_robots: str | None = None
    x_robots_tag: str | None = None
    html_canonical_url: str | None = None
    is_indexable: bool = False
    non_indexable_reason: str | None = None
    backlink_found: bool | None = None
    found_destination_url: str | None = None
    found_anchor_text: str | None = None
    found_link_rel: str | None = None
    matched_parent_backlink_id: int | None = None
    inferred_backlink_tier: str | None = None
    backlink_verification_status: str = "not_checked"
    fetch_method: str | None = None
    content_fingerprint: str | None = None
    error_message: str | None = None


def normalize_public_url(raw_url: str | None) -> str | None:
    if not raw_url:
        return None
    stripped = raw_url.strip()
    if not stripped:
        return None
    parsed = urlparse(stripped)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    return urlunparse(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            parsed.path or "/",
            parsed.params,
            parsed.query,
            "",
        )
    )


def _comparable_destination(url: str | None, *, base_url: str | None = None) -> tuple[str, str]:
    """Return (exact_normalized_no_fragment, path_without_utm) for resilient anchor matching."""
    if not url:
        return "", ""
    try:
        resolved = urljoin(base_url, url.strip()) if base_url else url.strip()
        norm = normalize_url(resolved)
    except ValueError:
        norm = normalize_public_url(url) or ""
    if not norm:
        return "", ""
    parsed = urlparse(norm)
    filtered_pairs = [
        part
        for part in (parsed.query.split("&") if parsed.query else [])
        if part and not part.lower().startswith("utm_")
    ]
    no_utm = urlunparse(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            parsed.path.rstrip("/") or "/",
            parsed.params,
            "&".join(filtered_pairs),
            "",
        )
    )
    return norm.rstrip("/"), no_utm


def _extract_noindex_directive(meta_robots: str | None, x_robots: str | None) -> str | None:
    for label, raw in (("meta robots", meta_robots), ("X-Robots-Tag", x_robots)):
        if not raw:
            continue
        tokens = {part.strip().lower() for part in re.split(r"[,;\s]+", raw) if part.strip()}
        if "noindex" in tokens or "none" in tokens:
            return f"Blocked by {label} directive ({raw[:120]})"
    return None


def _looks_like_login_gate(
    *, status_code: int | None, final_url: str | None, html: str, platform_key: str | None
) -> bool:
    if status_code in {401, 403}:
        return True
    lowered_url = (final_url or "").lower()
    if any(hint in lowered_url for hint in _LOGIN_PATH_HINTS):
        return True
    snippet = html[:6000].lower()
    if any(hint in snippet for hint in _LOGIN_TEXT_HINTS):
        return True
    return bool(platform_key in {"facebook", "instagram"} and 'name="login"' in snippet)


def _match_anchor(
    html: str, *, final_url: str, destination_url: str | None
) -> tuple[bool | None, str | None, str | None, str | None]:
    if not destination_url:
        return None, None, None, None
    exact_target, base_target = _comparable_destination(destination_url)
    if not exact_target:
        return None, None, None, None

    soup = BeautifulSoup(html, "html.parser")
    fallback_match: tuple[str, str, str | None] | None = None
    for link in soup.find_all("a", href=True):
        raw_href = str(link["href"]).strip()
        if not raw_href or raw_href.startswith(("javascript:", "mailto:", "tel:", "#")):
            continue
        exact_href, base_href = _comparable_destination(raw_href, base_url=final_url)
        if not exact_href:
            continue
        anchor = " ".join(link.get_text(" ", strip=True).split())[:250] or None
        rel_val = link.get("rel")
        if isinstance(rel_val, list):
            rel = " ".join(str(x).strip() for x in rel_val if x).strip()[:96] or None
        elif rel_val:
            rel = str(rel_val).strip()[:96] or None
        else:
            rel = None
        abs_href = normalize_public_url(urljoin(final_url, raw_href)) or raw_href[:1000]
        if exact_href == exact_target:
            return True, abs_href, anchor, rel
        if base_href and base_href == base_target and fallback_match is None:
            fallback_match = (abs_href, anchor or "", rel)

    if fallback_match is not None:
        return True, fallback_match[0], fallback_match[1] or None, fallback_match[2]
    return False, None, None, None


def _match_site_or_parent_anchor(
    html: str,
    *,
    final_url: str,
    root_website_domain: str | None = None,
    known_backlink_targets: dict[str, tuple[int, str]] | None = None,
) -> tuple[bool | None, str | None, str | None, str | None, int | None, str | None]:
    """Match an anchor to the target website domain (Tier 1) or an existing backlink (Tier 2/3)."""
    domain = (root_website_domain or "").strip().lower()
    targets = known_backlink_targets or {}
    if not domain and not targets:
        return None, None, None, None, None, None

    soup = BeautifulSoup(html, "html.parser")
    parent_match: tuple[str, str | None, str | None, int, str | None] | None = None
    for link in soup.find_all("a", href=True):
        raw_href = str(link["href"]).strip()
        if not raw_href or raw_href.startswith(("javascript:", "mailto:", "tel:", "#")):
            continue
        exact_href, base_href = _comparable_destination(raw_href, base_url=final_url)
        if not exact_href:
            continue
        anchor = " ".join(link.get_text(" ", strip=True).split())[:250] or None
        rel_val = link.get("rel")
        if isinstance(rel_val, list):
            rel = " ".join(str(x).strip() for x in rel_val if x).strip()[:96] or None
        elif rel_val:
            rel = str(rel_val).strip()[:96] or None
        else:
            rel = None
        abs_href = normalize_public_url(urljoin(final_url, raw_href)) or raw_href[:1000]
        if domain and is_same_site(abs_href, domain):
            return True, abs_href, anchor, rel, None, "tier_1"
        if targets and parent_match is None:
            hit = targets.get(exact_href) or (targets.get(base_href) if base_href else None)
            if hit is not None:
                parent_id, parent_tier = hit
                inferred = (
                    "tier_2"
                    if parent_tier == "tier_1"
                    else ("tier_3" if parent_tier == "tier_2" else None)
                )
                parent_match = (abs_href, anchor, rel, parent_id, inferred)

    if parent_match is not None:
        return True, *parent_match
    return False, None, None, None, None, None


def inspect_backlink_url(
    *,
    url: str,
    destination_url: str | None,
    settings: Settings,
    fetcher: SafeHttpFetcher,
    platform_key: str | None = None,
    social_profile: object | None = None,
    root_website_domain: str | None = None,
    known_backlink_targets: dict[str, tuple[int, str]] | None = None,
) -> TechnicalInspectionResult:
    """Perform SSRF-safe technical, robots, indexability, and backlink verification checks."""
    res = TechnicalInspectionResult(redirect_chain=[])
    normalized_input = normalize_public_url(url)
    if not normalized_input:
        res.backlink_verification_status = "verification_failed"
        res.non_indexable_reason = "Invalid or unsupported URL."
        res.error_message = "URL must be a valid http/https address."
        return res

    max_hops = max(0, min(10, int(getattr(settings, "scanner_max_redirects", 5))))
    current_url = normalized_input
    res.redirect_chain = [current_url]
    fetched = None
    try:
        for _ in range(max_hops + 1):
            resp = fetcher.fetch(
                current_url,
                accept="text/html,application/xhtml+xml,*/*;q=0.8",
                max_bytes=min(settings.scanner_max_response_bytes, 1_572_864),
                timeout_seconds=min(float(settings.scanner_request_timeout_seconds), 15.0),
                max_retries=0,
                stop_on_redirect=True,
            )
            if 300 <= resp.status_code < 400 and resp.headers.get("location"):
                next_url = urljoin(current_url, resp.headers["location"].strip())
                res.redirect_chain.append(next_url)
                current_url = next_url
                continue
            fetched = resp
            break
    except SSRFBlockedError as exc:
        res.backlink_verification_status = "verification_failed"
        res.non_indexable_reason = "Blocked by SSRF safety policy."
        res.error_message = str(exc)[:480]
        return res
    except (ResponseTooLargeError, ScannerError, httpx.HTTPError) as exc:
        res.backlink_verification_status = "inaccessible"
        res.non_indexable_reason = "Page request failed or returned an upstream error."
        res.error_message = str(exc)[:480]
        return res

    if fetched is None:
        res.backlink_verification_status = "inaccessible"
        res.non_indexable_reason = f"Exceeded maximum redirect hops ({max_hops})."
        res.error_message = res.non_indexable_reason
        return res

    res.fetch_method = "httpx"
    res.http_status = fetched.status_code
    res.final_url = fetched.final_url
    res.x_robots_tag = (fetched.headers.get("x-robots-tag") or "").strip()[:250] or None

    robots_checker = RobotsPolicyChecker(
        fetcher=fetcher,
        user_agent=settings.scanner_user_agent,
        respect_robots=True,
        strict_errors=False,
    )
    res.robots_txt_allowed = robots_checker.is_allowed(res.final_url or normalized_input)

    html = fetched.text or ""
    if fetched.status_code in {404, 410}:
        res.http_accessible = False
        res.is_indexable = False
        res.backlink_verification_status = "removed"
        res.non_indexable_reason = f"Referring page returned HTTP {fetched.status_code}."
        return res

    if _looks_like_login_gate(
        status_code=fetched.status_code,
        final_url=res.final_url,
        html=html,
        platform_key=platform_key,
    ):
        res.login_required = True
        res.http_accessible = False
        res.is_indexable = False
        res.backlink_verification_status = "inaccessible"
        res.non_indexable_reason = "Page requires authentication or login."
        return res

    # Prevent social profile fallback URLs from being treated as valid post destinations
    if social_profile is not None and res.final_url:
        checked_permalink = publication_permalink(
            res.final_url, social_profile, platform_key  # type: ignore[arg-type]
        )
        if checked_permalink is None:
            res.http_accessible = False
            res.is_indexable = False
            res.backlink_verification_status = "removed"
            res.non_indexable_reason = "Post URL redirected to a profile homepage."
            return res

    if fetched.status_code != 200:
        res.http_accessible = False
        res.is_indexable = False
        res.backlink_verification_status = "inaccessible"
        res.non_indexable_reason = f"Referring page returned HTTP {fetched.status_code}."
        return res

    res.http_accessible = True

    # Optional Playwright fallback only when page looks like a JS shell and link was not found
    matched_parent_id: int | None = None
    inferred_tier: str | None = None
    has_match_target = bool(destination_url or root_website_domain or known_backlink_targets)
    if destination_url:
        found, found_href, anchor_text, rel = _match_anchor(
            html, final_url=res.final_url or normalized_input, destination_url=destination_url
        )
    else:
        found, found_href, anchor_text, rel, matched_parent_id, inferred_tier = (
            _match_site_or_parent_anchor(
                html,
                final_url=res.final_url or normalized_input,
                root_website_domain=root_website_domain,
                known_backlink_targets=known_backlink_targets,
            )
        )
    if (
        has_match_target
        and found is False
        and getattr(settings, "scanner_enable_playwright", False)
        and len(html.strip()) < 2000
    ):
        adapter = PlaywrightFallbackAdapter(settings=settings)
        if adapter.is_available():
            try:
                rendered_html = adapter.render_html(res.final_url or normalized_input)
                if rendered_html:
                    html = rendered_html
                    res.fetch_method = "playwright"
                    if destination_url:
                        found, found_href, anchor_text, rel = _match_anchor(
                            html,
                            final_url=res.final_url or normalized_input,
                            destination_url=destination_url,
                        )
                    else:
                        found, found_href, anchor_text, rel, matched_parent_id, inferred_tier = (
                            _match_site_or_parent_anchor(
                                html,
                                final_url=res.final_url or normalized_input,
                                root_website_domain=root_website_domain,
                                known_backlink_targets=known_backlink_targets,
                            )
                        )
            except (BrowserUnavailableError, SSRFBlockedError):
                pass

    soup = BeautifulSoup(html, "html.parser")
    meta_parts: list[str] = []
    for attr_name in ("robots", "googlebot"):
        tag = soup.find("meta", attrs={"name": re.compile(f"^{attr_name}$", re.I)})
        if tag and tag.get("content"):
            meta_parts.append(str(tag["content"]).strip())
    res.meta_robots = ", ".join(meta_parts)[:250] or None

    canonical_tag = soup.find("link", attrs={"rel": re.compile(r"\bcanonical\b", re.I)})
    if canonical_tag and canonical_tag.get("href"):
        res.html_canonical_url = normalize_public_url(
            urljoin(res.final_url or normalized_input, str(canonical_tag["href"]).strip())
        )

    noindex_reason = _extract_noindex_directive(res.meta_robots, res.x_robots_tag)
    if res.robots_txt_allowed is False:
        res.is_indexable = False
        res.non_indexable_reason = "Blocked by host robots.txt."
    elif noindex_reason:
        res.is_indexable = False
        res.non_indexable_reason = noindex_reason
    else:
        res.is_indexable = True

    res.backlink_found = found
    res.found_destination_url = found_href
    res.found_anchor_text = anchor_text
    res.found_link_rel = rel
    res.matched_parent_backlink_id = matched_parent_id
    res.inferred_backlink_tier = inferred_tier

    if has_match_target:
        if found is True:
            res.backlink_verification_status = "verified"
        elif found is False:
            res.backlink_verification_status = "not_found"
        else:
            res.backlink_verification_status = "verification_failed"
    else:
        res.backlink_verification_status = "verified" if res.http_accessible else "inaccessible"

    visible_text = " ".join(soup.get_text(" ", strip=True).split())[:8000]
    fingerprint_input = (
        f"{res.http_status}|{res.html_canonical_url or ''}|{found_href or ''}|{visible_text}"
    )
    res.content_fingerprint = hashlib.sha256(fingerprint_input.encode("utf-8")).hexdigest()
    return res
