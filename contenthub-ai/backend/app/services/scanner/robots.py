from __future__ import annotations

from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

from app.services.scanner.exceptions import RobotsDisallowedError, ScannerError
from app.services.scanner.security import SafeHttpFetcher


class RobotsRateLimitedError(ScannerError):
    def __init__(self, retry_after: str | None) -> None:
        super().__init__("The provider rate-limited robots.txt retrieval.")
        self.retry_after = retry_after


class RobotsPolicyChecker:
    """Fetches and caches robots.txt rules per origin safely through SafeHttpFetcher."""

    def __init__(
        self,
        *,
        fetcher: SafeHttpFetcher,
        user_agent: str,
        respect_robots: bool = True,
        strict_errors: bool = False,
        timeout_seconds: float | None = None,
        max_retries: int = 1,
        cache_errors: bool = False,
    ) -> None:
        self.fetcher = fetcher
        self.user_agent = user_agent
        self.respect_robots = respect_robots
        self.strict_errors = strict_errors
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.cache_errors = cache_errors
        self._cache: dict[str, tuple[RobotFileParser | None, list[str]]] = {}
        self._failed_origins: dict[str, ScannerError] = {}

    def export_cache(
        self, *, max_entries: int = 64
    ) -> tuple[dict[str, tuple[RobotFileParser | None, list[str]]], dict[str, ScannerError]]:
        return (
            dict(list(self._cache.items())[:max_entries]),
            dict(list(self._failed_origins.items())[:max_entries]),
        )

    def seed_cache(
        self,
        cache: dict[str, tuple[RobotFileParser | None, list[str]]],
        failed_origins: dict[str, ScannerError],
    ) -> None:
        self._cache.update(cache)
        self._failed_origins.update(failed_origins)

    def _load(
        self, origin: str, *, timeout_seconds: float | None = None
    ) -> tuple[RobotFileParser | None, list[str]]:
        if origin in self._failed_origins:
            raise self._failed_origins[origin]
        if origin in self._cache:
            return self._cache[origin]

        robots_url = f"{origin}/robots.txt"
        sitemaps: list[str] = []
        effective_timeout = self.timeout_seconds if timeout_seconds is None else timeout_seconds
        try:
            if effective_timeout is not None:
                response = self.fetcher.fetch(
                    robots_url,
                    accept="text/plain,*/*",
                    timeout_seconds=effective_timeout,
                    max_retries=self.max_retries,
                )
            else:
                response = self.fetcher.fetch(
                    robots_url,
                    accept="text/plain,*/*",
                    max_retries=self.max_retries,
                )
        except ScannerError as exc:
            if self.strict_errors:
                if self.cache_errors:
                    self._failed_origins[origin] = exc
                raise
            self._cache[origin] = (None, [])
            return None, []

        if self.strict_errors:
            if response.status_code == 429:
                rate_err = RobotsRateLimitedError(response.headers.get("retry-after"))
                if self.cache_errors:
                    self._failed_origins[origin] = rate_err
                raise rate_err
            if response.status_code in {401, 403}:
                denied_err = RobotsDisallowedError("The provider restricted access to robots.txt.")
                if self.cache_errors:
                    self._failed_origins[origin] = denied_err
                raise denied_err

        if response.status_code != 200:
            self._cache[origin] = (None, [])
            return None, []

        lines = response.text.splitlines()
        for line in lines:
            stripped = line.strip()
            if stripped.lower().startswith("sitemap:"):
                candidate = stripped.split(":", 1)[1].strip()
                if candidate and candidate not in sitemaps:
                    sitemaps.append(candidate)

        parser = RobotFileParser()
        parser.set_url(robots_url)
        parser.parse(lines)
        self._cache[origin] = (parser, sitemaps)
        return parser, sitemaps

    def is_allowed(self, url: str, *, timeout_seconds: float | None = None) -> bool:
        if not self.respect_robots:
            return True
        parsed = urlparse(url)
        if not parsed.scheme or not parsed.netloc:
            return False
        origin = f"{parsed.scheme}://{parsed.netloc}"
        parser, _ = self._load(origin, timeout_seconds=timeout_seconds)
        if parser is None:
            return True
        return bool(parser.can_fetch(self.user_agent, url))

    def get_crawl_delay(self, url: str) -> float | None:
        if not self.respect_robots:
            return None
        parsed = urlparse(url)
        if not parsed.scheme or not parsed.netloc:
            return None
        origin = f"{parsed.scheme}://{parsed.netloc}"
        parser, _ = self._load(origin)
        if parser is None:
            return None
        delay = parser.crawl_delay(self.user_agent)
        return float(delay) if delay is not None else None

    def get_sitemap_urls(self, origin: str) -> list[str]:
        _, sitemaps = self._load(origin.rstrip("/"))
        return list(sitemaps)
