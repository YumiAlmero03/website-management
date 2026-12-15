from __future__ import annotations

import os
from collections.abc import Callable
from contextlib import suppress
from time import monotonic
from typing import TYPE_CHECKING
from urllib.robotparser import RobotFileParser

from app.config import Settings
from app.core.logging import get_logger
from app.services.monitoring.resource_slots import resource_slot
from app.services.scanner.exceptions import BrowserUnavailableError, ScannerError
from app.services.scanner.robots import RobotsPolicyChecker
from app.services.scanner.security import (
    DNSResolver,
    FetchedResponse,
    SafeHttpFetcher,
    validate_outbound_url,
)
from app.services.scanner.url_normalizer import normalize_url

if TYPE_CHECKING:
    from playwright.sync_api import Route, WebSocketRoute


_RENDER_RESOURCE_TYPES = frozenset({"script", "stylesheet", "fetch", "xhr"})
_MAX_RENDER_REQUESTS = 64
_ROBOTS_TIMEOUT_SECONDS = 2.0
_RESOURCE_TIMEOUT_SECONDS = 3.0
_NETWORK_IDLE_SETTLE_SECONDS = 6.0
_MAX_CACHED_ROBOTS_ORIGINS = 64
_STRIPPED_HEADERS = frozenset(
    {"content-encoding", "content-length", "transfer-encoding", "set-cookie"}
)
_BROWSER_ENVIRONMENT = ("HOME", "LANG", "LC_ALL", "PATH", "TMPDIR", "XDG_CACHE_HOME")
logger = get_logger("scanner.browser")


def _close_websocket(socket: WebSocketRoute) -> None:
    socket.close()


class PlaywrightFallbackAdapter:
    """Run optional Chromium against public, robots-allowed page resources."""

    method_name = "playwright"

    def __init__(
        self,
        *,
        settings: Settings,
        resolver: DNSResolver | None = None,
        fetcher: SafeHttpFetcher | None = None,
    ) -> None:
        self.settings = settings
        self.resolver = fetcher.resolver if fetcher is not None else resolver
        self.transport = fetcher.transport if fetcher is not None else None
        self._robots_cache_by_scope: dict[
            str,
            tuple[dict[str, tuple[RobotFileParser | None, list[str]]], dict[str, ScannerError]],
        ] = {}

    def is_available(self) -> bool:
        if not self.settings.scanner_enable_playwright:
            return False
        try:
            import playwright.sync_api  # noqa: F401
        except ImportError:
            return False
        return True

    def render_html(
        self,
        url: str,
        *,
        initial_response: FetchedResponse | None = None,
        robots: RobotsPolicyChecker | None = None,
    ) -> str:
        if not self.settings.scanner_enable_playwright:
            raise BrowserUnavailableError(
                "Playwright browser fallback is disabled "
                "(set SCANNER_ENABLE_PLAYWRIGHT=true to enable)."
            )

        try:
            from playwright.sync_api import Error, TimeoutError, sync_playwright
        except ImportError as exc:
            raise BrowserUnavailableError(
                "Playwright is not installed. "
                "Install the optional playwright package to use browser fallback."
            ) from exc

        target = validate_outbound_url(
            url,
            trusted_internal_hosts=self.settings.trusted_internal_host_set,
            resolver=self.resolver,
        )
        # A public page cannot inherit trusted host access from the main scanner.
        trust_scope = target.hostname if target.is_trusted_internal else ""
        scoped_settings = self.settings.model_copy(
            update={"scanner_trusted_internal_hosts": trust_scope}
        )
        fetcher = SafeHttpFetcher(
            settings=scoped_settings, resolver=self.resolver, transport=self.transport
        )
        resource_robots = RobotsPolicyChecker(
            fetcher=fetcher,
            user_agent=self.settings.scanner_user_agent,
            respect_robots=self.settings.scanner_respect_robots_txt,
            strict_errors=True,
            timeout_seconds=min(
                _ROBOTS_TIMEOUT_SECONDS, self.settings.scanner_request_timeout_seconds
            ),
            max_retries=0,
            cache_errors=True,
        )
        if cached_robots := self._robots_cache_by_scope.get(trust_scope):
            resource_robots.seed_cache(*cached_robots)

        limit = min(
            self.settings.resource_max_concurrent_browsers,
            self.settings.automation_max_playwright_jobs,
        )
        try:
            page_robots = robots or resource_robots
            page_allowed = (
                page_robots.is_allowed(
                    url,
                    timeout_seconds=self.settings.scanner_request_timeout_seconds,
                )
                if robots is None
                else page_robots.is_allowed(url)
            )
            if not page_allowed:
                raise BrowserUnavailableError("Browser rendering is blocked by robots.txt.")
            response = initial_response or fetcher.fetch(url, stop_on_redirect=True)
            if (
                response.status_code != 200
                or normalize_url(response.final_url) != normalize_url(url)
                or response.headers.get("cf-mitigated", "").lower() == "challenge"
            ):
                raise BrowserUnavailableError("Browser rendering requires an accessible page.")

            with resource_slot(
                self.settings.resolved_storage_root, "playwright", limit
            ) as acquired:
                if not acquired:
                    raise BrowserUnavailableError(
                        "All configured Playwright browser slots are busy."
                    )

                timeout_seconds = self.settings.scanner_request_timeout_seconds
                timeout_ms = int(timeout_seconds * 1000)
                with sync_playwright() as playwright:
                    # All page traffic is fulfilled by SafeHttpFetcher. Keep unrouted browser
                    # traffic behind an unusable proxy, including Chromium's loopback bypass.
                    try:
                        browser = playwright.chromium.launch(
                            headless=True,
                            chromium_sandbox=True,
                            timeout=timeout_ms,
                            proxy={"server": "http://127.0.0.1:1", "bypass": "<-loopback>"},
                            env={
                                name: os.environ[name]
                                for name in _BROWSER_ENVIRONMENT
                                if name in os.environ
                            },
                            args=[
                                "--disable-quic",
                                "--dns-prefetch-disable",
                                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                            ],
                        )
                    except Error as exc:
                        raise BrowserUnavailableError(
                            "Chromium could not start. Check the Playwright browser installation "
                            "and system dependencies."
                        ) from exc
                    try:
                        context = browser.new_context(
                            user_agent=self.settings.scanner_user_agent,
                            service_workers="block",
                            accept_downloads=False,
                        )
                        context.route_web_socket("**/*", _close_websocket)
                        deadline = monotonic() + timeout_seconds
                        context.route(
                            "**/*",
                            self._route_handler(url, response, fetcher, resource_robots, deadline),
                        )
                        page = context.new_page()
                        page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                        settle_ms = int(
                            min(deadline - monotonic(), _NETWORK_IDLE_SETTLE_SECONDS) * 1000
                        )
                        if settle_ms > 0:
                            with suppress(TimeoutError):
                                page.wait_for_load_state("networkidle", timeout=settle_ms)
                        if normalize_url(page.url) != normalize_url(url):
                            raise BrowserUnavailableError("The rendered page changed URLs.")
                        html = page.content()
                        if len(html.encode("utf-8")) > self.settings.scanner_max_response_bytes:
                            raise BrowserUnavailableError(
                                "The rendered HTML exceeded the size limit."
                            )
                        return html
                    finally:
                        browser.close()
        except BrowserUnavailableError:
            raise
        except TimeoutError as exc:
            logger.warning("Playwright timed out rendering %s", url)
            raise BrowserUnavailableError(
                "Chromium timed out while rendering this page."
            ) from exc
        except (Error, OSError, ScannerError, ValueError) as exc:
            logger.warning("Playwright failed rendering %s (%s)", url, type(exc).__name__)
            raise BrowserUnavailableError("Chromium could not render this page.") from exc
        finally:
            self._robots_cache_by_scope[trust_scope] = resource_robots.export_cache(
                max_entries=_MAX_CACHED_ROBOTS_ORIGINS
            )
            fetcher.close()

    def _route_handler(
        self,
        page_url: str,
        initial_response: FetchedResponse,
        fetcher: SafeHttpFetcher,
        robots: RobotsPolicyChecker,
        deadline: float,
    ) -> Callable[[Route], None]:
        document_served = False
        remaining_requests = _MAX_RENDER_REQUESTS
        remaining_bytes = self.settings.scanner_max_decompressed_bytes

        def route_request(route: Route) -> None:
            nonlocal document_served, remaining_requests, remaining_bytes
            request = route.request

            if request.method != "GET":
                route.abort()
                return
            if request.resource_type == "document":
                if document_served or normalize_url(request.url) != normalize_url(page_url):
                    route.abort()
                    return
                document_served = True
                response = initial_response
            elif (
                request.resource_type in _RENDER_RESOURCE_TYPES
                and remaining_requests > 0
                and remaining_bytes > 0
            ):
                remaining_requests -= 1
                try:
                    response = self._fetch_resource(
                        request.url, fetcher, robots, remaining_bytes, deadline
                    )
                except (ScannerError, ValueError):
                    route.abort()
                    return
            else:
                route.abort()
                return

            remaining_bytes -= len(response.content)
            headers = {
                name: value
                for name, value in response.headers.items()
                if name.lower() not in _STRIPPED_HEADERS
            }
            route.fulfill(status=response.status_code, headers=headers, body=response.content)

        return route_request

    @staticmethod
    def _is_resource_allowed(
        robots: RobotsPolicyChecker, url: str, *, timeout_seconds: float
    ) -> bool:
        if isinstance(robots, RobotsPolicyChecker):
            return robots.is_allowed(url, timeout_seconds=timeout_seconds)
        return robots.is_allowed(url)

    def _fetch_resource(
        self,
        url: str,
        fetcher: SafeHttpFetcher,
        robots: RobotsPolicyChecker,
        remaining_bytes: int,
        deadline: float,
    ) -> FetchedResponse:
        for _ in range(self.settings.scanner_max_redirects + 1):
            remaining_seconds = deadline - monotonic()
            if remaining_seconds <= 0:
                raise BrowserUnavailableError("The browser rendering deadline expired.")
            if not self._is_resource_allowed(
                robots, url, timeout_seconds=min(remaining_seconds, _ROBOTS_TIMEOUT_SECONDS)
            ):
                raise BrowserUnavailableError("A page resource was blocked or timed out.")

            remaining_seconds = deadline - monotonic()
            if remaining_seconds <= 0:
                raise BrowserUnavailableError("The browser rendering deadline expired.")

            response = fetcher.fetch(
                url,
                timeout_seconds=min(remaining_seconds, _RESOURCE_TIMEOUT_SECONDS),
                max_bytes=min(remaining_bytes, self.settings.scanner_max_response_bytes),
                max_retries=0,
                stop_on_redirect=True,
            )
            if response.status_code not in {301, 302, 303, 307, 308}:
                return response
            url = response.final_url

        raise BrowserUnavailableError("A page resource exceeded the redirect limit.")
