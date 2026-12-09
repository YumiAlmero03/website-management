from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from math import ceil
from typing import Any
from urllib.parse import urlparse

import httpx

from app.core.exceptions import ValidationAppError
from app.services.scanner.exceptions import ResponseTooLargeError, ScannerError, SSRFBlockedError
from app.services.scanner.security import SafeHttpFetcher, validate_outbound_url

INDEXNOW_DEFAULT_ENDPOINT = "https://api.indexnow.org/indexnow"
INDEXNOW_MAX_BATCH_URLS = 10_000
_KEY_PATTERN = re.compile(r"^[A-Za-z0-9-]{8,128}$")
_HOST_PATTERN = re.compile(
    r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$"
)


@dataclass(frozen=True)
class IndexNowVerificationResult:
    status: str  # verified | failed | mismatch | unreachable | ssrf_blocked
    hostname: str
    key_location: str
    http_status: int | None = None
    response_excerpt: str | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class IndexNowBatchResult:
    status: str  # accepted | key_verification_pending | rate_limited | failed
    http_status: int | None
    message: str
    retry_after_seconds: int | None = None
    response_body: dict[str, Any] | str | None = None
    submitted_urls: list[str] | None = None


def generate_indexnow_key() -> str:
    """Return a valid 32-char hexadecimal IndexNow verification token."""
    return secrets.token_hex(16)


def validate_indexnow_key(raw_key: str) -> str:
    key = raw_key.strip()
    if not _KEY_PATTERN.match(key):
        raise ValidationAppError(
            "IndexNow key must be 8-128 characters using letters, numbers, or hyphens."
        )
    return key


def normalize_hostname(raw_host_or_url: str) -> str:
    raw = raw_host_or_url.strip()
    if not raw:
        raise ValidationAppError("Provide a valid publishing hostname.")
    if "://" in raw:
        parsed = urlparse(raw)
        host = (parsed.hostname or "").strip().lower().rstrip(".")
    else:
        host = raw.split("/", 1)[0].split(":", 1)[0].strip().lower().rstrip(".")
    if not host or not _HOST_PATTERN.match(host):
        raise ValidationAppError(f"Invalid publishing hostname: '{raw}'.")
    return host


def default_key_location(hostname: str, key: str) -> str:
    host = normalize_hostname(hostname)
    valid_key = validate_indexnow_key(key)
    return f"https://{host}/{valid_key}.txt"


def validate_key_location(hostname: str, key_location: str) -> str:
    host = normalize_hostname(hostname)
    raw = key_location.strip()
    try:
        validated = validate_outbound_url(raw, resolve_dns=False)
    except SSRFBlockedError as exc:
        raise ValidationAppError(f"Key file location is unsafe: {exc}") from exc
    if validated.hostname != host:
        raise ValidationAppError(
            f"IndexNow keyLocation host '{validated.hostname}' must match '{host}'."
        )
    return raw


def validate_url_scope(hostname: str, url: str) -> bool:
    """Return True only when url belongs strictly to hostname (exact host match)."""
    try:
        expected = normalize_hostname(hostname)
    except ValidationAppError:
        return False
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() not in {"http", "https"}:
        return False
    actual = (parsed.hostname or "").strip().lower().rstrip(".")
    return actual == expected


def hosting_instructions(hostname: str, key: str, key_location: str) -> list[str]:
    return [
        f"Create a UTF-8 plain text file containing only: {key}",
        f"Upload or publish that file at: {key_location}",
        (
            f"Ensure HTTP GET returns 200 text/plain on host '{hostname}' "
            "without authentication or cross-host redirects."
        ),
        "Click Verify Host before enabling automated IndexNow submissions.",
    ]


def parse_retry_after(raw_header: str | None) -> int | None:
    raw = (raw_header or "").strip()
    if not raw:
        return None
    if raw.isascii() and raw.isdigit() and len(raw) <= 8:
        return max(30, min(86_400, int(raw)))
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is not None:
            return max(30, min(86_400, ceil((dt - datetime.now(UTC)).total_seconds())))
    except (TypeError, ValueError, OverflowError):
        return None
    return None


def verify_host_key_file(
    fetcher: SafeHttpFetcher,
    *,
    hostname: str,
    key: str,
    key_location: str,
) -> IndexNowVerificationResult:
    try:
        norm_host = normalize_hostname(hostname)
        norm_key = validate_indexnow_key(key)
        norm_loc = validate_key_location(norm_host, key_location)
    except ValidationAppError as exc:
        return IndexNowVerificationResult(
            status="mismatch",
            hostname=hostname.strip().lower(),
            key_location=key_location.strip(),
            error_message=exc.detail,
        )

    try:
        response = fetcher.fetch(
            norm_loc,
            accept="text/plain,*/*",
            max_bytes=65_536,
            timeout_seconds=12.0,
            max_retries=0,
            stop_on_redirect=False,
        )
    except SSRFBlockedError as exc:
        return IndexNowVerificationResult(
            status="ssrf_blocked",
            hostname=norm_host,
            key_location=norm_loc,
            error_message=str(exc)[:480],
        )
    except (ResponseTooLargeError, ScannerError, httpx.HTTPError) as exc:
        return IndexNowVerificationResult(
            status="unreachable",
            hostname=norm_host,
            key_location=norm_loc,
            error_message=str(exc)[:480],
        )

    final_host = (urlparse(response.final_url).hostname or "").strip().lower().rstrip(".")
    if final_host != norm_host:
        return IndexNowVerificationResult(
            status="mismatch",
            hostname=norm_host,
            key_location=norm_loc,
            http_status=response.status_code,
            error_message=f"Verification file redirected to another host ('{final_host}').",
        )

    body = response.text.lstrip("\ufeff").strip()
    excerpt = body[:240]
    if response.status_code != 200:
        return IndexNowVerificationResult(
            status="failed",
            hostname=norm_host,
            key_location=norm_loc,
            http_status=response.status_code,
            response_excerpt=excerpt or None,
            error_message=f"Expected HTTP 200 from key file, received HTTP {response.status_code}.",
        )

    if body != norm_key:
        return IndexNowVerificationResult(
            status="mismatch",
            hostname=norm_host,
            key_location=norm_loc,
            http_status=response.status_code,
            response_excerpt=excerpt or None,
            error_message="Verification file content does not match the configured IndexNow key.",
        )

    return IndexNowVerificationResult(
        status="verified",
        hostname=norm_host,
        key_location=norm_loc,
        http_status=200,
        response_excerpt=excerpt,
    )


def submit_indexnow_batch(
    *,
    api_endpoint: str,
    host: str,
    key: str,
    key_location: str,
    url_list: list[str],
    transport: httpx.BaseTransport | None = None,
    timeout_seconds: float = 20.0,
) -> IndexNowBatchResult:
    try:
        norm_host = normalize_hostname(host)
        norm_key = validate_indexnow_key(key)
        norm_loc = validate_key_location(norm_host, key_location)
        validate_outbound_url(api_endpoint, resolve_dns=transport is None)
    except (ValidationAppError, SSRFBlockedError) as exc:
        return IndexNowBatchResult(
            status="failed",
            http_status=None,
            message=str(exc)[:480],
            submitted_urls=[],
        )

    scoped_urls = [u.strip() for u in url_list if u and validate_url_scope(norm_host, u)]
    if not scoped_urls or len(scoped_urls) != len([u for u in url_list if u and u.strip()]):
        return IndexNowBatchResult(
            status="failed",
            http_status=422,
            message=f"All URLs in an IndexNow batch must belong strictly to host '{norm_host}'.",
            submitted_urls=[],
        )

    batch = scoped_urls[:INDEXNOW_MAX_BATCH_URLS]
    payload = {
        "host": norm_host,
        "key": norm_key,
        "keyLocation": norm_loc,
        "urlList": batch,
    }

    try:
        with httpx.Client(
            transport=transport,
            follow_redirects=False,
            timeout=timeout_seconds,
        ) as client:
            response = client.post(
                api_endpoint.strip(),
                headers={"Content-Type": "application/json; charset=utf-8"},
                json=payload,
            )
    except httpx.HTTPError as exc:
        return IndexNowBatchResult(
            status="failed",
            http_status=None,
            message=f"IndexNow request failed: {exc}"[:480],
            submitted_urls=batch,
        )

    code = response.status_code
    retry_after = parse_retry_after(response.headers.get("Retry-After"))
    raw_body: dict[str, Any] | str | None = None
    try:
        raw_body = response.json()
    except ValueError:
        text_body = response.text.strip()
        raw_body = text_body[:400] if text_body else None

    if code == 200:
        return IndexNowBatchResult(
            status="accepted",
            http_status=200,
            message="Submission accepted by IndexNow (HTTP 200).",
            response_body=raw_body,
            submitted_urls=batch,
        )
    if code == 202:
        return IndexNowBatchResult(
            status="key_verification_pending",
            http_status=202,
            message="IndexNow key validation is pending (HTTP 202).",
            response_body=raw_body,
            submitted_urls=batch,
        )
    if code == 429:
        return IndexNowBatchResult(
            status="rate_limited",
            http_status=429,
            message="IndexNow rate limit exceeded (HTTP 429).",
            retry_after_seconds=retry_after or 900,
            response_body=raw_body,
            submitted_urls=batch,
        )

    known_errors = {
        400: "IndexNow rejected the batch as an invalid request (HTTP 400).",
        403: "IndexNow key is invalid or inaccessible at keyLocation (HTTP 403).",
        422: "IndexNow rejected host, keyLocation, or URL scope mismatch (HTTP 422).",
    }
    return IndexNowBatchResult(
        status="failed",
        http_status=code,
        message=known_errors.get(code, f"IndexNow returned HTTP {code}."),
        retry_after_seconds=retry_after,
        response_body=raw_body,
        submitted_urls=batch,
    )
