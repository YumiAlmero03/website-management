"""Mocked unit and API tests for Docker LocalAI diagnostics and centralized Web Fetch."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.config import Settings
from app.core.security import encrypt_secret
from app.services.ai.exceptions import AiPermanentError, AiTransientError
from app.services.ai.localai import LocalAiProvider
from app.services.ai.prompt_log import resolve_prompt_log_source_page
from app.services.monitoring.health_service import HealthService
from app.services.scanner.exceptions import BrowserUnavailableError
from app.services.scanner.security import FetchedResponse, SafeHttpFetcher
from app.services.web_fetch_service import (
    WebFetchError,
    WebFetchService,
    clear_web_fetch_caches,
    extract_webpage_content,
    resolve_localai_runtime_config,
)


class _MemoryAiRepo:
    def __init__(self, providers: list[Any] | None = None) -> None:
        self.providers = list(providers or [])
        self.logs: list[dict[str, Any]] = []

    def list_providers(self) -> list[Any]:
        return list(self.providers)

    def create_log(self, data: dict[str, Any], *, commit: bool = True) -> SimpleNamespace:
        row = {**data, "_commit": commit}
        self.logs.append(row)
        return SimpleNamespace(id=len(self.logs), **data)


@pytest.fixture(autouse=True)
def _reset_caches(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_web_fetch_caches()
    # Control the host sample while testing mock transports. The deferral test
    # explicitly overrides this with a critical sample.
    monkeypatch.setattr(
        HealthService,
        "get_system_resources",
        lambda self, **kwargs: SimpleNamespace(guardian_status="normal", guardian_reasons=[]),
    )


def _make_settings(**overrides: Any) -> Settings:
    key = Fernet.generate_key().decode()
    base: dict[str, Any] = {
        "app_url": "http://127.0.0.1:3100",
        "app_secret_key": "0" * 64,
        "app_encryption_key": key,
        "db_password": "test-password",
        "openrouter_enabled": False,
        "localai_enabled": True,
        "localai_base_url": "http://localai:8080/v1",
        "localai_api_key": "test-localai-token",
        "localai_model": "qwen2.5-3b-instruct",
        "web_fetch_enabled": True,
        "web_fetch_playwright_fallback": True,
        "web_fetch_timeout": 15.0,
        "web_fetch_cache_ttl": 300,
        "web_fetch_max_content_size": 1_000_000,
        "scanner_respect_robots_txt": False,
    }
    base.update(overrides)
    return Settings(**base)


def _public_dns(_host: str, _port: int) -> list[str]:
    return ["93.184.216.34"]


# ==============================================================================
# 1. LocalAI Error Classification, Health, Model Probe & Tool Calling (Mocked)
# ==============================================================================
@pytest.mark.parametrize(
    ("exc", "expected_code"),
    [
        (httpx.ReadTimeout("timed out"), "LOCALAI_TIMEOUT"),
        (
            httpx.ConnectError("[Errno -2] Name or service not known"),
            "LOCALAI_DNS_ERROR",
        ),
        (
            httpx.ConnectError("[Errno 111] Connection refused"),
            "LOCALAI_CONNECTION_REFUSED",
        ),
    ],
)
def test_localai_transport_error_classification(
    monkeypatch: pytest.MonkeyPatch, exc: Exception, expected_code: str
) -> None:
    provider = LocalAiProvider()
    monkeypatch.setattr(provider, "_request", Mock(side_effect=exc))
    with pytest.raises(AiTransientError) as raised:
        provider.list_models(base_url="http://localai:8080/v1", api_key="secret")
    assert raised.value.code == expected_code


@pytest.mark.parametrize(
    ("status_code", "body", "expected_code"),
    [
        (401, {"error": {"message": "Invalid API key"}}, "LOCALAI_INVALID_API_KEY"),
        (403, {"error": {"message": "Forbidden"}}, "LOCALAI_INVALID_API_KEY"),
        (404, {"error": {"message": "model not found"}}, "LOCALAI_MODEL_NOT_INSTALLED"),
        (
            500,
            {"error": {"message": "failed to load model: rpc error: code = Canceled"}},
            "LOCALAI_MODEL_LOAD_FAILED",
        ),
        (
            400,
            {"error": {"message": "prompt exceeds the context size (8192)"}},
            "LOCALAI_CONTEXT_LIMIT_EXCEEDED",
        ),
    ],
)
def test_localai_http_error_classification(
    monkeypatch: pytest.MonkeyPatch, status_code: int, body: dict[str, Any], expected_code: str
) -> None:
    req = httpx.Request("POST", "http://localai:8080/v1/chat/completions")
    resp = httpx.Response(status_code, json=body, request=req)
    provider = LocalAiProvider()
    monkeypatch.setattr(
        provider,
        "_request",
        Mock(side_effect=httpx.HTTPStatusError("err", request=req, response=resp)),
    )
    with pytest.raises(AiPermanentError) as raised:
        provider._chat_json_with_result(
            base_url="http://localai:8080/v1",
            api_key="secret",
            model_name="qwen2.5-3b-instruct",
            system_instruction="sys",
            user_prompt="usr",
        )
    assert raised.value.code == expected_code


def test_localai_test_connection_runs_json_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = LocalAiProvider()

    def _fake_request(_base: str, method: str, path: str, **_kwargs: Any) -> httpx.Response:
        if method == "GET" and path == "/models":
            return httpx.Response(200, json={"data": [{"id": "qwen2.5-3b-instruct"}]})
        assert _kwargs["timeout_seconds"] == 240
        return httpx.Response(
            200,
            json={
                "model": "qwen2.5-3b-instruct",
                "choices": [{"message": {"content": '{"status":"ok"}'}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 6, "total_tokens": 18},
            },
        )

    monkeypatch.setattr(provider, "_request", _fake_request)
    res = provider.test_connection(
        base_url="http://localai:8080/v1",
        api_key="secret",
        selected_model="qwen2.5-3b-instruct",
        timeout_seconds=240,
        verify_generation=True,
    )
    assert res.connected is True
    assert res.model_available is True
    assert res.generation_probe_tokens == 18
    assert res.generation_result is not None
    assert res.generation_result.raw_text == '{"status":"ok"}'


def test_localai_tool_calling_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = LocalAiProvider()
    calls: list[dict[str, Any]] = []
    responses = [
        httpx.Response(
            200,
            json={
                "model": "qwen2.5-3b-instruct",
                "choices": [
                    {
                        "message": {
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "web_fetch",
                                        "arguments": '{"url":"https://example.com/schedule"}',
                                    },
                                }
                            ],
                        }
                    }
                ],
                "usage": {"prompt_tokens": 30, "completion_tokens": 15},
            },
        ),
        httpx.Response(
            200,
            json={
                "model": "qwen2.5-3b-instruct",
                "choices": [{"message": {"content": '{"matches":[{"team":"Lakers"}]}'}}],
                "usage": {"prompt_tokens": 60, "completion_tokens": 20},
            },
        ),
    ]

    def _fake_request(_base: str, _method: str, _path: str, **kwargs: Any) -> httpx.Response:
        calls.append(kwargs["json"])
        return responses.pop(0)

    monkeypatch.setattr(provider, "_request", _fake_request)
    fetched_urls: list[str] = []

    def _exec(url: str) -> str:
        fetched_urls.append(url)
        return "Lakers vs Celtics Dec 16"

    raw, gen, tool_count = provider.chat_with_web_fetch_tools(
        base_url="http://localai:8080/v1",
        api_key="secret",
        model_name="qwen2.5-3b-instruct",
        system_instruction="Extract matches",
        user_prompt="Check schedule",
        tool_executor=_exec,
        expect_json=True,
        max_tool_calls=2,
    )
    assert tool_count == 1
    assert fetched_urls == ["https://example.com/schedule"]
    assert json.loads(raw) == {"matches": [{"team": "Lakers"}]}
    assert gen.total_measured_tokens == 125

    # Now verify graceful fallback when backend rejects `tools` with HTTP 400.
    req = httpx.Request("POST", "http://localai:8080/v1/chat/completions")
    fallback_seq = [
        httpx.HTTPStatusError(
            "no tools",
            request=req,
            response=httpx.Response(400, json={"error": "tools unsupported"}, request=req),
        ),
        httpx.Response(
            200,
            json={
                "model": "qwen2.5-3b-instruct",
                "choices": [{"message": {"content": '{"ok":true}'}}],
            },
        ),
    ]

    def _fallback_request(_base: str, _method: str, _path: str, **_kwargs: Any) -> httpx.Response:
        nxt = fallback_seq.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    monkeypatch.setattr(provider, "_request", _fallback_request)
    raw2, _, used2 = provider.chat_with_web_fetch_tools(
        base_url="http://localai:8080/v1",
        api_key="secret",
        model_name="qwen2.5-3b-instruct",
        system_instruction="sys",
        user_prompt="usr",
        tool_executor=_exec,
        expect_json=True,
    )
    assert used2 == 0
    assert json.loads(raw2) == {"ok": True}


# ==============================================================================
# 2. Web Fetch SSRF, Extraction, Playwright Fallback, Cache & LocalAI Analysis
# ==============================================================================
@pytest.mark.parametrize(
    "blocked_url",
    [
        "http://127.0.0.1:8080/v1/models",
        "http://localhost:3100/settings",
        "http://10.0.0.5/internal",
        "http://192.168.1.10/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "file:///etc/passwd",
        "https://user:pass@example.com/secret",
    ],
)
def test_web_fetch_blocks_ssrf_and_metadata(blocked_url: str) -> None:
    settings = _make_settings()
    service = WebFetchService(db=None, settings=settings, resolver=_public_dns)
    try:
        with pytest.raises(WebFetchError) as exc:
            service.fetch_url(blocked_url, bypass_cache=True)
        assert exc.value.code == "WEB_FETCH_SSRF_BLOCKED"
    finally:
        service.close()


def test_web_fetch_blocks_redirect_to_private_network() -> None:
    settings = _make_settings()

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "example.com":
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data"})
        return httpx.Response(200, text="should never reach")

    fetcher = SafeHttpFetcher(
        settings=settings.model_copy(update={"scanner_trusted_internal_hosts": ""}),
        transport=httpx.MockTransport(_handler),
        resolver=_public_dns,
    )
    service = WebFetchService(db=None, settings=settings, fetcher=fetcher, resolver=_public_dns)
    with pytest.raises(WebFetchError) as exc:
        service.fetch_url("https://example.com/start", bypass_cache=True)
    assert exc.value.code == "WEB_FETCH_SSRF_BLOCKED"


def test_web_fetch_extracts_clean_markdown_tables_jsonld_and_caches() -> None:
    settings = _make_settings()
    html = """
    <html>
      <head>
        <title>NBA Schedule Hub</title>
        <meta name="description" content="Official upcoming NBA basketball games." />
        <meta property="article:published_time" content="2026-12-15T08:00:00Z" />
        <script type="application/ld+json">
          {
            "@type": "SportsEvent",
            "name": "Lakers vs Celtics",
            "startDate": "2026-12-16T19:00:00-05:00"
          }
        </script>
      </head>
      <body>
        <nav>Skip Navigation Menu</nav>
        <main>
          <h1>Upcoming NBA Matches</h1>
          <h2>December 16 Games</h2>
          <p>Lakers face Celtics at Crypto.com Arena.</p>
          <table>
            <tr><th>Match</th><th>Venue</th><th>Status</th></tr>
            <tr><td>Lakers vs Celtics</td><td>Crypto.com Arena</td><td>Scheduled</td></tr>
          </table>
          <a href="/games/123">Game Details</a>
        </main>
        <footer>Copyright Footer Junk</footer>
      </body>
    </html>
    """
    fetch_count = 0

    def _handler(_req: httpx.Request) -> httpx.Response:
        nonlocal fetch_count
        fetch_count += 1
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, text=html)

    fetcher = SafeHttpFetcher(
        settings=settings.model_copy(update={"scanner_trusted_internal_hosts": ""}),
        transport=httpx.MockTransport(_handler),
        resolver=_public_dns,
    )
    service = WebFetchService(db=None, settings=settings, fetcher=fetcher, resolver=_public_dns)
    page1 = service.fetch_url("https://example.com/nba-schedule", bypass_cache=False)
    assert page1.http_status == 200
    assert page1.fetch_method == "httpx"
    assert page1.cached is False
    assert page1.title == "NBA Schedule Hub"
    assert page1.meta_description == "Official upcoming NBA basketball games."
    assert page1.headings["h1"] == ["Upcoming NBA Matches"]
    assert page1.headings["h2"] == ["December 16 Games"]
    assert len(page1.tables) == 1
    assert "Crypto.com Arena" in page1.main_content_markdown
    assert "Skip Navigation Menu" not in page1.main_content_markdown
    assert page1.publication_dates == ["2026-12-15T08:00:00Z", "2026-12-16T19:00:00-05:00"]
    assert page1.links == [{"text": "Game Details", "url": "https://example.com/games/123"}]
    assert len(page1.json_ld) == 1

    # Second fetch hits cache (0 extra HTTP calls)
    page2 = service.fetch_url("https://example.com/nba-schedule", bypass_cache=False)
    assert page2.cached is True
    assert fetch_count == 1


def test_web_fetch_playwright_fallback_and_error_classification() -> None:
    shell_html = (
        '<html><head><script src="/bundle.js"></script></head>'
        '<body><div id="app"></div></body></html>'
    )
    rendered_html = (
        "<html><head><title>Rendered SPA</title></head>"
        "<body><main><h1>Live Schedule</h1><p>Ginebra vs SMB</p></main></body></html>"
    )

    def _handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/html"}, text=shell_html)

    # 1. Playwright enabled -> uses browser adapter
    settings = _make_settings(web_fetch_playwright_fallback=True)
    fetcher = SafeHttpFetcher(
        settings=settings.model_copy(update={"scanner_trusted_internal_hosts": ""}),
        transport=httpx.MockTransport(_handler),
        resolver=_public_dns,
    )
    fake_browser = Mock()
    fake_browser.render_html.return_value = rendered_html
    service = WebFetchService(
        db=None,
        settings=settings,
        fetcher=fetcher,
        browser_adapter=fake_browser,
        resolver=_public_dns,
    )
    page = service.fetch_url("https://example.com/spa", bypass_cache=True)
    assert page.fetch_method == "playwright"
    assert page.title == "Rendered SPA"
    assert "Ginebra vs SMB" in page.main_content_markdown

    # 2. Playwright disabled -> raises WEB_FETCH_JS_REQUIRED
    settings_no_pw = _make_settings(web_fetch_playwright_fallback=False)
    service_no_pw = WebFetchService(
        db=None, settings=settings_no_pw, fetcher=fetcher, resolver=_public_dns
    )
    with pytest.raises(WebFetchError) as js_exc:
        service_no_pw.fetch_url("https://example.com/spa", bypass_cache=True)
    assert js_exc.value.code == "WEB_FETCH_JS_REQUIRED"

    # 3. Chromium binary missing -> raises WEB_FETCH_CHROMIUM_MISSING
    missing_browser = Mock()
    missing_browser.render_html.side_effect = BrowserUnavailableError(
        "Executable doesn't exist at /ms-playwright/chromium"
    )
    service_missing = WebFetchService(
        db=None,
        settings=settings,
        fetcher=fetcher,
        browser_adapter=missing_browser,
        resolver=_public_dns,
    )
    with pytest.raises(WebFetchError) as bin_exc:
        service_missing.fetch_url("https://example.com/spa", bypass_cache=True)
    assert bin_exc.value.code == "WEB_FETCH_CHROMIUM_MISSING"


def test_web_fetch_antibot_403_429_and_empty_content_rejections() -> None:
    settings = _make_settings()
    # Anti-bot Cloudflare challenge must never be bypassed
    cf_fetcher = SafeHttpFetcher(
        settings=settings.model_copy(update={"scanner_trusted_internal_hosts": ""}),
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                403,
                headers={"content-type": "text/html", "cf-mitigated": "challenge"},
                text="Just a moment...",
            )
        ),
        resolver=_public_dns,
    )
    service_cf = WebFetchService(
        db=None, settings=settings, fetcher=cf_fetcher, resolver=_public_dns
    )
    with pytest.raises(WebFetchError) as cf_exc:
        service_cf.fetch_url(
            "https://example.com/protected", bypass_cache=True, check_resources=False
        )
    assert cf_exc.value.code == "WEB_FETCH_HTTP_FORBIDDEN"

    # HTTP 429 rate limited
    rl_fetcher = SafeHttpFetcher(
        settings=settings.model_copy(update={"scanner_trusted_internal_hosts": ""}),
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(429, headers={"Retry-After": "120"}, text="Slow down")
        ),
        resolver=_public_dns,
    )
    service_rl = WebFetchService(
        db=None, settings=settings, fetcher=rl_fetcher, resolver=_public_dns
    )
    with pytest.raises(WebFetchError) as rl_exc:
        service_rl.fetch_url(
            "https://example.com/limited", bypass_cache=True, check_resources=False
        )
    assert rl_exc.value.code == "WEB_FETCH_RATE_LIMITED"
    assert rl_exc.value.retry_after_seconds == 120

    # Empty HTML raises WEB_FETCH_NO_CONTENT
    empty_resp = FetchedResponse(
        url="https://example.com/empty",
        final_url="https://example.com/empty",
        status_code=200,
        headers={"content-type": "text/html"},
        content=b"<html><body>   </body></html>",
    )
    with pytest.raises(WebFetchError) as empty_exc:
        extract_webpage_content(
            empty_resp,
            requested_url="https://example.com/empty",
            fetch_method="httpx",
            duration_ms=5,
        )
    assert empty_exc.value.code == "WEB_FETCH_NO_CONTENT"


def test_web_fetch_localai_analysis_logs_prompt_and_uses_zero_gemini(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _make_settings()
    ai_repo = _MemoryAiRepo(
        providers=[
            SimpleNamespace(
                id=9,
                provider_type="localai",
                is_active=True,
                generation_enabled=True,
                base_url="http://localai:8080/v1",
                selected_model="qwen2.5-3b-instruct",
                encrypted_api_key=encrypt_secret("localai-secret", settings.app_encryption_key),
                request_timeout_seconds=45,
                max_output_tokens=1024,
            )
        ]
    )
    fetcher = SafeHttpFetcher(
        settings=settings.model_copy(update={"scanner_trusted_internal_hosts": ""}),
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text=(
                    "<html><head><title>NBA Games</title></head>"
                    "<body><main><h1>Schedule</h1>"
                    "<p>Lakers vs Celtics on Dec 16, 2026 at 8:00 PM ET</p>"
                    "</main></body></html>"
                ),
            )
        ),
        resolver=_public_dns,
    )
    localai = LocalAiProvider()
    nba_json = json.dumps(
        [
            {
                "team_a": "Lakers",
                "team_b": "Celtics",
                "match_date": "2026-12-16",
                "match_status": "scheduled",
            }
        ]
    )
    monkeypatch.setattr(
        localai,
        "_request",
        Mock(
            return_value=httpx.Response(
                200,
                json={
                    "model": "qwen2.5-3b-instruct",
                    "choices": [{"message": {"content": nba_json}}],
                    "usage": {"prompt_tokens": 110, "completion_tokens": 42, "total_tokens": 152},
                },
            )
        ),
    )

    service = WebFetchService(
        db=None,
        settings=settings,
        fetcher=fetcher,
        localai_provider=localai,
        resolver=_public_dns,
        ai_repo=ai_repo,
    )
    result = service.fetch_and_analyze(
        "https://example.com/nba",
        instructions="Return a JSON array of NBA matches.",
        expect_json=True,
        bypass_cache=True,
        website_id=7,
    )
    assert result.error_code is None
    assert isinstance(result.json_output, list)
    assert result.json_output[0]["team_a"] == "Lakers"
    assert len(ai_repo.logs) == 1
    assert ai_repo.logs[0]["task_type"] == "web_fetch_analysis"
    assert ai_repo.logs[0]["status"] == "succeeded"
    assert ai_repo.logs[0]["ai_provider_id"] == 9
    assert resolve_prompt_log_source_page("web_fetch_analysis", website_id=7) == "/websites/7"
    assert resolve_prompt_log_source_page("web_fetch_analysis") == "/ai-management"


def test_web_fetch_defers_when_resource_guardian_critical(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _make_settings()
    monkeypatch.setattr(
        HealthService,
        "get_system_resources",
        lambda self, **kwargs: SimpleNamespace(
            guardian_status="critical",
            guardian_reasons=["CPU usage (96%) reached critical threshold."],
        ),
    )
    service = WebFetchService(db=None, settings=settings, resolver=_public_dns)
    try:
        with pytest.raises(WebFetchError) as exc:
            service.fetch_url("https://example.com/page", bypass_cache=True)
        assert exc.value.code == "WEB_FETCH_RESOURCE_BUSY"
    finally:
        service.close()


def test_resolve_localai_precedence_db_over_env() -> None:
    settings = _make_settings(
        localai_base_url="http://localai:8080/v1",
        localai_model="env-model",
        localai_api_key="env-key",
    )
    # Without DB provider -> uses .env
    cfg_env = resolve_localai_runtime_config(None, settings, ai_repo=_MemoryAiRepo([]))
    assert cfg_env["source"] == "environment"
    assert cfg_env["model_name"] == "env-model"

    # With active DB LocalAI provider -> DB wins (and Gemini providers are ignored)
    repo = _MemoryAiRepo(
        [
            SimpleNamespace(
                id=1,
                provider_type="gemini",
                is_active=True,
                generation_enabled=True,
                selected_model="gemini-2.5-flash",
            ),
            SimpleNamespace(
                id=2,
                provider_type="localai",
                is_active=True,
                generation_enabled=True,
                base_url="http://localai:8080/v1",
                selected_model="db-model",
                encrypted_api_key=encrypt_secret("db-key", settings.app_encryption_key),
                request_timeout_seconds=60,
                max_output_tokens=2048,
            ),
        ]
    )
    cfg_db = resolve_localai_runtime_config(None, settings, ai_repo=repo)
    assert cfg_db["source"] == "database"
    assert cfg_db["model_name"] == "db-model"
    assert cfg_db["api_key"] == "db-key"


# ==============================================================================
# 3. AI Management API Routes (Health, Web Fetch Settings, Web Fetch Test)
# ==============================================================================
def test_ai_management_localai_health_and_web_fetch_routes(
    auth_client: tuple[TestClient, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, csrf_token = auth_client
    csrf_headers = {"X-CSRF-Token": csrf_token}

    # 1. LocalAI Health endpoint
    monkeypatch.setattr(
        LocalAiProvider,
        "check_health",
        lambda self, **kwargs: {
            "reachable": True,
            "ready": True,
            "authenticated": True,
            "base_url": "http://localai:8080/v1",
            "latency_ms": 14,
            "models": ["qwen2.5-3b-instruct"],
            "error_code": None,
            "error_detail": None,
        },
    )
    health_res = client.get("/api/v1/ai/localai/health")
    assert health_res.status_code == 200
    health_data = health_res.json()
    assert "enabled" in health_data and "source" in health_data

    # 2. Web Fetch Settings GET + PUT
    get_res = client.get("/api/v1/ai/web-fetch/settings")
    assert get_res.status_code == 200
    assert get_res.json()["enabled"] is True

    put_res = client.put(
        "/api/v1/ai/web-fetch/settings",
        headers=csrf_headers,
        json={
            "enabled": True,
            "playwright_fallback": False,
            "timeout_seconds": 30,
            "cache_ttl_seconds": 600,
            "max_content_size": 1500000,
        },
    )
    assert put_res.status_code == 200
    updated = put_res.json()
    assert updated["playwright_fallback"] is False
    assert updated["timeout_seconds"] == 30.0
    assert updated["cache_ttl_seconds"] == 600
    assert updated["max_content_size"] == 1500000

    # 3. Web Fetch Test endpoint blocks SSRF cleanly in JSON response
    ssrf_res = client.post(
        "/api/v1/ai/web-fetch/test",
        headers=csrf_headers,
        json={"url": "http://169.254.169.254/latest/meta-data/"},
    )
    assert ssrf_res.status_code == 200
    ssrf_body = ssrf_res.json()
    assert ssrf_body["ok"] is False
    assert ssrf_body["error_code"] == "WEB_FETCH_SSRF_BLOCKED"
