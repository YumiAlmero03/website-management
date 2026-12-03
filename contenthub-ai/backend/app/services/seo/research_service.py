from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import feedparser
import httpx

from app.config import Settings
from app.core.exceptions import (
    AppError,
    AuthorizationError,
    ConfigurationError,
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
    ValidationAppError,
)
from app.core.security import decrypt_secret
from app.models.base import utc_now_naive
from app.models.website import Website
from app.repositories.content_repo import ContentRepositoryProtocol
from app.repositories.editorial_repo import EditorialRepositoryProtocol
from app.repositories.keyword_approval_repo import KeywordApprovalRepositoryProtocol
from app.repositories.website_repo import WebsiteRepositoryProtocol
from app.schemas.common import PaginationMeta
from app.services.seo.analysis import (
    build_content_opportunities,
    build_keyword_opportunities,
    classify_search_intent,
    detect_keyword_competition,
    find_content_gaps,
    normalize_keyword,
)

SEARCH_ANALYTICS_URL = "https://www.googleapis.com/webmasters/v3/sites/{site}/searchAnalytics/query"
GOOGLE_TRENDS_RSS_URL = "https://trends.google.com/trending/rss"
MIN_REFRESH_INTERVAL = timedelta(minutes=15)
MAX_ROWS_PER_REFRESH = 5_000
MAX_OPPORTUNITIES_PER_REFRESH = 300


class SearchConsoleResearchService:
    def __init__(
        self,
        *,
        settings: Settings,
        website_repo: WebsiteRepositoryProtocol,
        content_repo: ContentRepositoryProtocol,
        keyword_repo: KeywordApprovalRepositoryProtocol,
        editorial_repo: EditorialRepositoryProtocol,
        access_token_getter: Callable[[str], str],
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self.website_repo = website_repo
        self.content_repo = content_repo
        self.keyword_repo = keyword_repo
        self.editorial_repo = editorial_repo
        self.access_token_getter = access_token_getter
        self.transport = transport

    @staticmethod
    def _range(
        range_key: str, *, start_date: date | None, end_date: date | None
    ) -> tuple[date, date, str]:
        today_pt = datetime.now(ZoneInfo("America/Los_Angeles")).date()
        if range_key == "custom":
            if start_date is None or end_date is None:
                raise ValidationAppError(
                    "Custom Search Console ranges require start and end dates."
                )
            if end_date < start_date:
                raise ValidationAppError("Search Console end date must not precede the start date.")
            if (end_date - start_date).days > 365:
                raise ValidationAppError("Custom Search Console ranges are limited to 366 days.")
            if end_date >= today_pt:
                raise ValidationAppError(
                    "Search Console end date must be before today in Pacific Time."
                )
            return start_date, end_date, f"custom:{start_date.isoformat()}:{end_date.isoformat()}"

        days = {"7d": 7, "28d": 28, "90d": 90, "6m": 183, "12m": 365}.get(range_key)
        if days is None:
            raise ValidationAppError(
                "Unsupported Search Console range. Choose 7d, 28d, 90d, 6m, 12m, or custom."
            )
        end = today_pt - timedelta(days=3)
        start = end - timedelta(days=days - 1)
        return start, end, range_key

    def _authorized_website(self, website_id: int) -> Website:
        website = self.website_repo.get_by_id(website_id)
        if website is None:
            raise NotFoundError(f"Website #{website_id} not found.")
        if not (website.gsc_property_url or "").strip():
            raise ConflictError("Configure a Search Console property in Website Settings first.")
        if not (
            website.encrypted_gsc_service_account_json or self.settings.google_service_account_json
        ):
            raise ConflictError("Upload a Google service-account key in Website Settings first.")
        if not website.gsc_property_verified_at:
            raise ConflictError(
                "Test the Search Console account before retrieving analytics.",
                code="SEARCH_CONSOLE_ACCOUNT_UNVERIFIED",
            )
        return website

    def _fetch_rows(
        self, website: Website, start: date, end: date
    ) -> tuple[list[dict[str, Any]], bool]:
        encrypted = website.encrypted_gsc_service_account_json
        try:
            service_account_json = (
                decrypt_secret(encrypted, self.settings.app_encryption_key)
                if encrypted
                else self.settings.google_service_account_json
            )
            token = self.access_token_getter(service_account_json)
        except httpx.TransportError as exc:
            raise ServiceUnavailableError(
                "Could not reach Google to authenticate. Check network access and try again.",
                code="SEARCH_CONSOLE_NETWORK_ERROR",
            ) from exc
        except httpx.HTTPStatusError as exc:
            self._raise_quota_error(exc.response)
            raise ServiceUnavailableError(
                "Google authentication failed. Re-test the Search Console account and retry.",
                code="SEARCH_CONSOLE_AUTH_FAILED",
            ) from exc
        except (ConfigurationError, RuntimeError, TypeError, ValueError) as exc:
            raise ServiceUnavailableError(
                "Google authentication failed. Re-test the Search Console account and retry.",
                code="SEARCH_CONSOLE_AUTH_FAILED",
            ) from exc

        property_url = (website.gsc_property_url or "").strip()
        endpoint = SEARCH_ANALYTICS_URL.format(site=quote(property_url, safe=""))
        try:
            with httpx.Client(
                timeout=self.settings.publishing_request_timeout_seconds,
                follow_redirects=False,
                transport=self.transport,
            ) as client:
                response = client.post(
                    endpoint,
                    headers={"Authorization": f"Bearer {token}"},
                    json={
                        "startDate": start.isoformat(),
                        "endDate": end.isoformat(),
                        "dimensions": ["date", "query", "page", "country", "device"],
                        "type": "web",
                        "rowLimit": MAX_ROWS_PER_REFRESH,
                    },
                )
                response.raise_for_status()
                payload = response.json()
                rows = payload.get("rows", []) if isinstance(payload, dict) else None
                if not isinstance(rows, list):
                    raise ValueError("Search Console returned an invalid rows field.")
        except httpx.HTTPStatusError as exc:
            self._raise_quota_error(exc.response)
            status_code = exc.response.status_code
            if status_code == 401:
                raise ServiceUnavailableError(
                    "Google rejected the Search Console token. Re-test the account and retry.",
                    code="SEARCH_CONSOLE_AUTH_FAILED",
                ) from exc
            if status_code == 403:
                raise AuthorizationError(
                    "Google denied Search Console analytics access. Check property permissions.",
                    code="SEARCH_CONSOLE_ACCESS_DENIED",
                ) from exc
            raise ServiceUnavailableError(
                f"Search Console analytics request failed with HTTP {status_code}.",
                code="SEARCH_CONSOLE_REQUEST_FAILED",
            ) from exc
        except httpx.TransportError as exc:
            raise ServiceUnavailableError(
                "Could not reach Search Console. Check network access and try again.",
                code="SEARCH_CONSOLE_NETWORK_ERROR",
            ) from exc
        except ValueError as exc:
            raise ServiceUnavailableError(
                "Search Console returned an invalid analytics response.",
                code="SEARCH_CONSOLE_INVALID_RESPONSE",
            ) from exc

        metrics: list[dict[str, Any]] = []
        retrieved_at = utc_now_naive()
        seen: set[str] = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            dimensions = row.get("keys")
            if not isinstance(dimensions, list) or len(dimensions) != 5:
                continue
            try:
                metric_date = date.fromisoformat(str(dimensions[0]))
                clicks = int(row["clicks"])
                impressions = int(row["impressions"])
                ctr = float(row["ctr"])
                position = float(row["position"])
            except (KeyError, OverflowError, TypeError, ValueError):
                continue
            if not (
                start <= metric_date <= end
                and clicks >= 0
                and impressions >= 0
                and 0 <= ctr <= 1
                and math.isfinite(position)
                and position >= 0
            ):
                continue
            row_keys = [str(value or "") for value in dimensions]
            row_hash = hashlib.sha256(
                json.dumps(row_keys, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            if row_hash in seen:
                continue
            seen.add(row_hash)
            metrics.append(
                {
                    "metric_date": metric_date,
                    "row_hash": row_hash,
                    "query": row_keys[1] or None,
                    "page_url": row_keys[2] or None,
                    "country": row_keys[3] or None,
                    "device": row_keys[4] or None,
                    "clicks": clicks,
                    "impressions": impressions,
                    "ctr": ctr,
                    "average_position": position,
                    "retrieved_at": retrieved_at,
                }
            )
        if rows and not metrics:
            raise ServiceUnavailableError(
                "Search Console returned analytics rows without usable measurements.",
                code="SEARCH_CONSOLE_INVALID_RESPONSE",
            )
        return metrics, len(rows) >= MAX_ROWS_PER_REFRESH

    @staticmethod
    def _raise_quota_error(response: httpx.Response) -> None:
        if response.status_code == 429 or (
            response.status_code == 403
            and any(
                marker in response.text.lower()
                for marker in ("quota", "ratelimit", "rate limit", "resource_exhausted")
            )
        ):
            raise AppError(
                "Google Search Console quota was exceeded. Wait and try again.",
                status_code=429,
                code="SEARCH_CONSOLE_QUOTA_EXCEEDED",
                headers={
                    name: value
                    for name in ("Retry-After",)
                    if (value := response.headers.get(name)) and value.isdigit()
                },
            )

    def get_performance(
        self,
        website_id: int,
        *,
        range_key: str = "28d",
        start_date: date | None = None,
        end_date: date | None = None,
        refresh: bool = False,
        page: int = 1,
        page_size: int = 100,
    ) -> dict[str, Any]:
        website = self._authorized_website(website_id)
        start, end, cache_key = self._range(range_key, start_date=start_date, end_date=end_date)
        now = utc_now_naive()
        cached = self.editorial_repo.get_metric_cache(website_id, cache_key)
        latest_refresh = self.editorial_repo.latest_metric_cache_retrieved_at(website_id)
        refresh_throttled = latest_refresh and now - latest_refresh < MIN_REFRESH_INTERVAL
        cache_matches = bool(cached and cached.retrieved_at == latest_refresh)
        is_cached = cache_matches and (not refresh or bool(refresh_throttled))
        if refresh and not is_cached:
            if refresh_throttled:
                raise AppError(
                    "Search Console was refreshed recently. Try again after the quota cooldown.",
                    status_code=429,
                    code="SEARCH_CONSOLE_REFRESH_THROTTLED",
                )
            metrics, truncated = self._fetch_rows(website, start, end)
            cached = self.editorial_repo.store_metric_snapshot(
                website_id,
                cache_key,
                start,
                end,
                utc_now_naive(),
                metrics,
                truncated,
            )
        elif not is_cached:
            cached = None

        # A rolling range remains viewable after midnight until it is explicitly refreshed.
        if cached:
            start, end = cached.start_date, cached.end_date
        rows = self.editorial_repo.list_metrics(website_id, start, end) if cached else []
        total = len(rows)
        first = (page - 1) * page_size
        return {
            "website_id": website_id,
            "property_url": website.gsc_property_url,
            "date_range": cache_key,
            "start_date": start,
            "end_date": end,
            "cached": is_cached,
            "state": ("not_loaded" if cached is None else "data" if total else "no_data"),
            "retrieved_at": cached.retrieved_at if cached else None,
            "incomplete_data_note": (
                "Search Console data can omit low-volume rows and recent days may be incomplete. "
                "At most 5,000 rows are requested per refresh."
                if (cached and cached.truncated)
                else (
                    "Search Console reports observed performance, not search volume or all "
                    "possible queries."
                )
            ),
            "items": rows[first : first + page_size],
            "meta": PaginationMeta(
                page=page,
                page_size=page_size,
                total_items=total,
                total_pages=(total + page_size - 1) // page_size if total else 0,
            ),
        }

    def compute_opportunities(
        self, website_id: int, *, range_key: str = "90d", page: int = 1, page_size: int = 50
    ) -> dict[str, Any]:
        website = self.website_repo.get_by_id(website_id)
        if website is None:
            raise NotFoundError(f"Website #{website_id} not found.")
        start, end, _ = self._range(range_key, start_date=None, end_date=None)
        metrics = self.editorial_repo.list_metrics(website_id, start, end)
        approved = self._approved_entries(website_id)
        approved_terms = {
            term
            for entry in approved
            for term in [
                str(getattr(entry[1], "focus_keyphrase", "") or ""),
                *(getattr(entry[1], "secondary_keywords_json", None) or []),
            ]
            if normalize_keyword(term)
        }
        results = build_keyword_opportunities(metrics, approved_terms)
        measured = {result["keyword_hash"] for result in results}
        results.extend(
            result
            for result in build_content_opportunities(
                website.keyword_bank or [],
                approved,
                self.content_repo.list_for_website(website_id, limit=5000),
            )
            if result["keyword_hash"] not in measured
        )
        self.editorial_repo.save_opportunities(
            website_id, results[:MAX_OPPORTUNITIES_PER_REFRESH], utc_now_naive()
        )
        opportunities = self.editorial_repo.list_opportunities(website_id, limit=1000)
        total = len(opportunities)
        first = (page - 1) * page_size
        return {
            "items": opportunities[first : first + page_size],
            "meta": PaginationMeta(
                page=page,
                page_size=page_size,
                total_items=total,
                total_pages=(total + page_size - 1) // page_size if total else 0,
            ),
            "score_disclaimer": (
                "The opportunity score is application-generated prioritization, not a Google "
                "metric."
            ),
        }

    def list_opportunities(
        self,
        website_id: int,
        *,
        status: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, Any]:
        if self.website_repo.get_by_id(website_id) is None:
            raise NotFoundError(f"Website #{website_id} not found.")
        if status is not None and status not in {
            "new",
            "suggested",
            "accepted",
            "saved",
            "dismissed",
        }:
            raise ValidationAppError("Unsupported keyword opportunity status.")
        opportunities = self.editorial_repo.list_opportunities(
            website_id, status="suggested" if status == "new" else status, limit=1000
        )
        total = len(opportunities)
        first = (page - 1) * page_size
        return {
            "items": opportunities[first : first + page_size],
            "meta": PaginationMeta(
                page=page,
                page_size=page_size,
                total_items=total,
                total_pages=(total + page_size - 1) // page_size if total else 0,
            ),
            "score_disclaimer": (
                "The opportunity score is application-generated prioritization, not a Google "
                "metric."
            ),
        }

    def update_opportunity_status(self, website_id: int, opportunity_id: int, status: str) -> Any:
        if status not in {"accepted", "saved", "dismissed"}:
            raise ValidationAppError("Opportunity status must be accepted, saved, or dismissed.")
        row = self.editorial_repo.update_opportunity_status(website_id, opportunity_id, status)
        if row is None:
            raise NotFoundError(f"Keyword opportunity #{opportunity_id} not found.")
        return row

    def _approved_entries(self, website_id: int) -> list[tuple[Any, Any, Any]]:
        entries: list[tuple[Any, Any, Any]] = []
        page = 1
        while page <= 100:
            rows, total = self.keyword_repo.list_approved_keyword_entries(
                page=page,
                page_size=100,
                website_id=website_id,
                approved_only=True,
            )
            entries.extend(rows)
            if not rows or len(entries) >= total:
                break
            page += 1
        return entries

    def research_keyword(self, website_id: int, keyword: str) -> dict[str, Any]:
        website = self.website_repo.get_by_id(website_id)
        if website is None:
            raise NotFoundError(f"Website #{website_id} not found.")
        normalized = normalize_keyword(keyword)
        if not normalized:
            raise ValidationAppError("Enter a keyword with at least one letter or number.")
        terms = {
            normalized: {"keyword": keyword.strip(), "source": "administrator", "target_url": None}
        }
        for entry in self._approved_entries(website_id):
            content, mapping, _approval = entry
            for term in [mapping.focus_keyphrase, *(mapping.secondary_keywords_json or [])]:
                candidate = normalize_keyword(term)
                if candidate and candidate not in terms:
                    terms[candidate] = {
                        "keyword": term,
                        "source": "approved_keyword_mapping",
                        "target_url": content.canonical_url,
                    }
        for term in website.keyword_bank or []:
            candidate = normalize_keyword(str(term))
            if candidate and candidate not in terms:
                terms[candidate] = {
                    "keyword": str(term),
                    "source": "website_keyword_bank",
                    "target_url": None,
                }
        items = []
        for candidate, item in terms.items():
            if candidate != normalized and len(items) >= 100:
                break
            items.append(
                {
                    **item,
                    "normalized_keyword": candidate,
                    "search_intent": classify_search_intent(item["keyword"]),
                    "evidence": {},
                }
            )
        return {
            "website_id": website_id,
            "items": items,
            "provider": "python",
            "notice": (
                "Suggestions come only from the administrator input and this website's approved "
                "keyword mappings/keyword bank. Search volume and CPC are not available here."
            ),
        }

    def google_trends(self, website_id: int, geo: str = "US") -> dict[str, Any]:
        if self.website_repo.get_by_id(website_id) is None:
            raise NotFoundError(f"Website #{website_id} not found.")
        normalized_geo = geo.strip().upper()
        if not re.fullmatch(r"[A-Z]{2}", normalized_geo):
            raise ValidationAppError("Google Trends region must be a two-letter country code.")

        try:
            with httpx.Client(
                timeout=10.0,
                follow_redirects=False,
                transport=self.transport,
                headers={"User-Agent": self.settings.scanner_user_agent},
            ) as client:
                response = client.get(GOOGLE_TRENDS_RSS_URL, params={"geo": normalized_geo})
                response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise ServiceUnavailableError(
                f"Google Trends RSS returned HTTP {exc.response.status_code}.",
                code="GOOGLE_TRENDS_REQUEST_FAILED",
            ) from exc
        except httpx.TimeoutException as exc:
            raise ServiceUnavailableError(
                "Google Trends RSS request timed out.",
                code="GOOGLE_TRENDS_TIMEOUT",
            ) from exc
        except httpx.TransportError as exc:
            raise ServiceUnavailableError(
                "Google Trends RSS could not be reached.",
                code="GOOGLE_TRENDS_UNAVAILABLE",
            ) from exc

        parsed_feed = feedparser.parse(response.content)
        if parsed_feed.bozo and not parsed_feed.entries:
            raise ServiceUnavailableError(
                "Google Trends RSS returned an invalid feed.",
                code="GOOGLE_TRENDS_INVALID_FEED",
            )
        items = []
        seen: set[str] = set()
        for entry in parsed_feed.entries:
            keyword = str(entry.get("title") or "").strip()
            normalized = normalize_keyword(keyword)
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            items.append(
                {
                    "keyword": keyword,
                    "published_at": str(entry.get("published") or "") or None,
                }
            )
            if len(items) == 25:
                break

        return {
            "website_id": website_id,
            "geo": normalized_geo,
            "items": items,
            "source": "Google Trends RSS",
            "notice": (
                "Trending searches are regional trend signals, not measured search volume, "
                "keyword difficulty, or a recommendation to publish without editorial review."
            ),
        }

    def cannibalization(self, website_id: int) -> dict[str, Any]:
        website = self.website_repo.get_by_id(website_id)
        if website is None:
            raise NotFoundError(f"Website #{website_id} not found.")
        entries = []
        for content, mapping, _approval in self._approved_entries(website_id):
            entries.append(
                {
                    "url": content.url,
                    "title": content.title,
                    "focus_keyphrase": mapping.focus_keyphrase,
                    "secondary_keywords": mapping.secondary_keywords_json or [],
                    "search_intent": classify_search_intent(mapping.focus_keyphrase),
                }
            )
        start, end, _ = self._range("90d", start_date=None, end_date=None)
        items = detect_keyword_competition(
            entries, self.editorial_repo.list_metrics(website_id, start, end)
        )
        return {
            "website_id": website_id,
            "items": items,
            "notice": (
                "These are possible topic/search-intent conflicts, not proof of harmful "
                "cannibalization. No URLs, redirects, or canonicals are changed automatically."
            ),
        }

    def content_gaps(self, website_id: int) -> dict[str, Any]:
        website = self.website_repo.get_by_id(website_id)
        if website is None:
            raise NotFoundError(f"Website #{website_id} not found.")
        start, end, _ = self._range("90d", start_date=None, end_date=None)
        approved_entries = self._approved_entries(website_id)
        approved = {
            term
            for _content, mapping, _approval in approved_entries
            for term in [
                mapping.focus_keyphrase,
                *(mapping.secondary_keywords_json or []),
            ]
            if normalize_keyword(term)
        }
        content_rows = self.content_repo.list_for_website(website_id, limit=5000)
        titles = [row.title for row in content_rows if not row.is_excluded]
        items = find_content_gaps(
            self.editorial_repo.list_metrics(website_id, start, end), approved, titles
        )
        return {
            "website_id": website_id,
            "items": items,
            "notice": (
                "Gaps are inferred from observed Search Console queries and current approved "
                "mappings/content; they do not represent total search demand."
            ),
        }
