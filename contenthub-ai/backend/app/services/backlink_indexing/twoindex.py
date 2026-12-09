from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

import httpx

from app.services.backlink_indexing.indexnow import parse_retry_after
from app.services.scanner.exceptions import SSRFBlockedError
from app.services.scanner.security import validate_outbound_url

TWOINDEX_BASE_URL = "https://2index.ninja/api/v1/"
_GOOGLE_STATUSES = {
    "new": "New",
    "sent": "Sent",
    "in the queue": "In the queue",
    "in the process": "In the process",
    "sent to reindexing": "Sent to reindexing",
    "error sending": "Error sending",
    "don't index": "Don't index",
}

TwoIndexStatus = Literal[
    "verified", "accepted", "already_submitted", "not_found", "rate_limited", "failed",
    "verification_required",
]


@dataclass(frozen=True)
class TwoIndexResult:
    status: TwoIndexStatus
    message: str
    http_status: int | None = None
    retry_after_seconds: int | None = None
    provider_link_id: int | None = None
    provider_status: str | None = None


def _provider_errors(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value.casefold()]
    if isinstance(value, list):
        return [message for item in value for message in _provider_errors(item)]
    if isinstance(value, dict):
        return [message for item in value.values() for message in _provider_errors(item)]
    return []


def _failure_message(payload: dict[str, Any], *, default: str) -> str:
    errors = _provider_errors(payload.get("errors"))
    known_errors = {
        "project not found": "The 2index project was not found for this token.",
        "not have enough tokens": "The 2index account has insufficient submission credits.",
        "only add internal links": "The 2index project or plan does not allow external URLs.",
        "deeply archived": "Choose an active 2index project for external URLs.",
        "tariff limit": "The 2index account reached its plan's project limit.",
        "invalid links": "2index rejected the backlink URL.",
    }
    return next(
        (message for key, message in known_errors.items() if any(key in error for error in errors)),
        default,
    )


def _positive_id(value: Any) -> int | None:
    if type(value) is int and value > 0:
        return value
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 19:
        return int(value) or None
    return None


def _safe_link(url: str) -> bool:
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in url):
        return False
    try:
        validate_outbound_url(url, resolve_dns=False)
    except (SSRFBlockedError, ValueError):
        return False
    return True


class TwoIndexClient:
    """Use existing projects on the fixed 2index API origin."""

    def __init__(
        self,
        *,
        api_token: str,
        transport: httpx.BaseTransport | None = None,
        timeout_seconds: float = 12.0,
    ) -> None:
        self._api_token = api_token.strip()
        self._transport = transport
        self._timeout_seconds = timeout_seconds

    def _request(
        self,
        method: Literal["GET", "POST"],
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        submitting: bool = False,
    ) -> tuple[int, dict[str, Any]] | TwoIndexResult:
        token = self._api_token
        if not token or any(not 33 <= ord(char) <= 126 for char in token):
            return TwoIndexResult("failed", "Configure a valid 2index API token.")
        unknown = "2index did not confirm receipt. Check the project before retrying."
        try:
            with httpx.Client(
                base_url=TWOINDEX_BASE_URL,
                transport=self._transport,
                timeout=self._timeout_seconds,
                follow_redirects=False,
                trust_env=False,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            ) as client:
                response = client.request(method, path, json=payload)
        except httpx.HTTPError:
            return (
                TwoIndexResult("verification_required", unknown)
                if submitting else TwoIndexResult("failed", "Could not reach the 2index API.")
            )

        code = response.status_code
        errors = {
            401: "2index rejected the API token.",
            403: "The 2index plan is inactive, lacks API access, or blocks this request.",
            404: "The 2index project or API resource was not found.",
        }
        if code == 429:
            return TwoIndexResult(
                "rate_limited", "2index rate limited the request.", code,
                retry_after_seconds=parse_retry_after(response.headers.get("Retry-After")) or 60,
            )
        if code != 200:
            if submitting and (code == 408 or code < 400 or code >= 500):
                return TwoIndexResult("verification_required", unknown, code)
            return TwoIndexResult("failed", errors.get(code, f"2index returned HTTP {code}."), code)

        try:
            data = response.json()
        except (ValueError, RecursionError):
            data = None
        if isinstance(data, dict) and type(data.get("success")) is bool:
            return code, data
        if submitting:
            return TwoIndexResult("verification_required", unknown, code)
        return TwoIndexResult("failed", "2index returned an invalid API response.", code)

    def verify_project(self, project_id: int) -> TwoIndexResult:
        """Confirm the token can access a ready project that accepts external URLs."""
        if not _positive_id(project_id):
            return TwoIndexResult("failed", "Provide a valid 2index project ID.")
        response = self._request("GET", f"project/{project_id}")
        if isinstance(response, TwoIndexResult):
            return response
        code, data = response
        if not data["success"]:
            message = _failure_message(data, default="2index could not verify this project.")
            return TwoIndexResult("failed", message, code)
        project = data.get("project")
        if not isinstance(project, dict) or _positive_id(project.get("id")) != project_id:
            return TwoIndexResult("failed", "2index returned unexpected project details.", code)
        if project.get("type") != "indexing":
            return TwoIndexResult("failed", "Choose an indexing project in 2index.", code)
        link_types = str(project.get("links_type") or "").casefold().split(",")
        if "external" not in {value.strip() for value in link_types}:
            return TwoIndexResult("failed", "Choose a 2index project for external URLs.", code)
        state = str(project.get("status") or "").casefold().strip()
        if state not in {"in progress", "stopped", "completed"}:
            return TwoIndexResult(
                "failed", "Choose an approved, non-archived 2index project.", code,
            )
        return TwoIndexResult(
            "verified", "2index verified the external indexing project.", code,
            provider_status=state,
        )

    def lookup(self, project_id: int, url: str) -> TwoIndexResult:
        """Check an exact URL in a project without adding or resending it."""
        if not _positive_id(project_id):
            return TwoIndexResult("failed", "Provide a valid 2index project ID.")
        clean_url = url.strip()
        if not _safe_link(clean_url):
            return TwoIndexResult("failed", "Provide a valid public HTTP or HTTPS backlink URL.")
        response = self._request(
            "POST", "link/status", payload={"project_id": project_id, "link": clean_url},
        )
        if isinstance(response, TwoIndexResult):
            return response
        code, data = response
        if not data["success"]:
            if "url not found" in _provider_errors(data.get("errors")):
                return TwoIndexResult("not_found", "2index has no record of this URL.", code)
            message = _failure_message(data, default="2index could not check this URL.")
            return TwoIndexResult("failed", message, code)
        link = data.get("link")
        if not isinstance(link, dict) or link.get("url") != clean_url:
            return TwoIndexResult("failed", "2index returned unexpected URL details.", code)
        provider_link_id = _positive_id(link.get("id"))
        google_status = _GOOGLE_STATUSES.get(str(link.get("google") or "").strip().casefold())
        if provider_link_id is None or google_status is None:
            return TwoIndexResult("failed", "2index returned an unknown Google status.", code)
        if google_status in {"Error sending", "Don't index"}:
            return TwoIndexResult(
                "failed", "Review this URL's Google status in the 2index project.", code,
                provider_link_id=provider_link_id, provider_status=google_status,
            )
        return TwoIndexResult(
            "already_submitted", "This URL already has a Google submission in 2index.", code,
            provider_link_id=provider_link_id, provider_status=google_status,
        )

    def submit(self, project_id: int, url: str) -> TwoIndexResult:
        """Check for an existing record, then submit a single URL for Google."""
        clean_url = url.strip()
        existing = self.lookup(project_id, clean_url)
        if existing.status != "not_found":
            return existing
        # Batch success omits how many URLs the account's remaining credits covered.
        response = self._request(
            "POST", "link/add", submitting=True,
            payload={
                "project_id": project_id, "links": [clean_url], "google": 1, "yandex": 0, "bing": 0,
            },
        )
        if isinstance(response, TwoIndexResult):
            return response
        code, data = response
        if not data["success"]:
            message = _failure_message(data, default="2index rejected the backlink submission.")
            return TwoIndexResult("failed", message, code)
        rejected = data.get("invalid_links")
        if _positive_id(data.get("project_id")) != project_id or not isinstance(rejected, list):
            return TwoIndexResult(
                "verification_required", "2index returned an unclear submission receipt.", code,
            )
        if rejected:
            return TwoIndexResult("failed", "2index rejected the backlink URL.", code)
        return TwoIndexResult("accepted", "2index accepted the URL into its Google queue.", code)
