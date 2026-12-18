# ContentHub AI — Centralized Web Fetch Service

The centralized **Web Fetch** service (`backend/app/services/web_fetch_service.py`) fetches, sanitizes, and extracts readable content from specific public HTTP/HTTPS URLs so LocalAI can analyze real webpage evidence without inventing information or consuming Gemini tokens.

> **Scope:** Web Fetch reads and extracts content from supplied URLs; it is **not** a general web search engine and does not require a paid web search API.

---

## 1. Execution Pipeline

1. **URL & Security Validation**: Validates scheme (`http`/`https` only), rejects embedded credentials, unauthorized ports, private/loopback/link-local/CGNAT IPs, cloud metadata endpoints (`169.254.169.254`, `100.100.100.200`, `fd00:ec2::254`, `metadata.google.internal`), and DNS rebinding via pinned resolved IPs.
2. **Robots Policy & Resource Guardian**: Checks `robots.txt` policy and defers when Resource Guardian reports `critical` host load.
3. **HTTPX Retrieval First**: Fetches via `SafeHttpFetcher` with strict redirect hop validation, size limits (`WEB_FETCH_MAX_CONTENT_SIZE`), and timeouts (`WEB_FETCH_TIMEOUT`).
4. **Anti-Bot & HTTP Status Handling**: Explicitly distinguishes HTTP `403`, `429` (respecting `Retry-After`), `4xx`/`5xx`, and anti-bot/CAPTCHA challenges (`cf-mitigated: challenge`, Cloudflare interstitials). ContentHub AI **never** attempts to bypass CAPTCHAs or anti-bot walls.
5. **Optional Playwright Fallback**: Uses `PlaywrightFallbackAdapter` (sandboxed headless Chromium with every browser subrequest routed back through `SafeHttpFetcher` for SSRF & robots enforcement) **only** when HTTPX returns a JavaScript shell or unrendered schedule page and `web_fetch.playwright_fallback` is enabled.
6. **Structured Extraction**: Strips boilerplate (`nav`, `footer`, `aside`, `script`, `style`, ads, cookie banners) and extracts:
   - Page `<title>` & meta description
   - `H1`, `H2`, `H3` headings
   - Clean main content Markdown (`markdownify` + `trafilatura`)
   - HTML `<table>` rows
   - Relevant resolved public links
   - JSON-LD structured data (`SportsEvent`, `Article`, etc.)
   - Schedule signals & publication dates (`article:published_time`, `<time datetime>`, JSON-LD `datePublished`)
   - Fails cleanly with `WEB_FETCH_NO_CONTENT` if no usable content is extracted so LocalAI is never asked to hallucinate.
7. **LocalAI Analysis (Zero Gemini Usage)**:
   - Wraps extracted evidence as explicitly untrusted external data (`sanitize_untrusted_text`) to mitigate webpage prompt injection.
   - Supports **Python-managed retrieval** (default: fetches real content before calling LocalAI) and optional bounded **OpenAI-compatible `web_fetch` tool calling** (`LocalAiProvider.chat_with_web_fetch_tools`) with automatic non-tool fallback when a model/backend does not support function calling.
   - Validates JSON responses in Python when `expect_json=True`.
   - Enforces concurrency limits via `resource_slot(..., "ai", LOCALAI_MAX_CONCURRENCY)`.
   - Logs every LocalAI invocation (success or failure) to **Prompt Logs** under `task_type="web_fetch_analysis"`.

---

## 2. Configuration & Precedence

Settings live in both `.env` (defaults) and **AI Management → AI Configuration → Web Fetch Settings** (MySQL database overrides). Database settings saved in AI Management take precedence over `.env`.

| Setting Key (DB) | `.env` Variable | Default | Range |
| --- | --- | --- | --- |
| `web_fetch.enabled` | `WEB_FETCH_ENABLED` | `true` | boolean |
| `web_fetch.playwright_fallback` | `WEB_FETCH_PLAYWRIGHT_FALLBACK` | `true` | boolean |
| `web_fetch.timeout_seconds` | `WEB_FETCH_TIMEOUT` | `20` | `3` – `120` sec |
| `web_fetch.cache_ttl_seconds` | `WEB_FETCH_CACHE_TTL` | `900` | `0` – `86400` sec |
| `web_fetch.max_content_size` | `WEB_FETCH_MAX_CONTENT_SIZE` | `2000000` | `64 KB` – `10 MB` |

---

## 3. API Endpoints (Admin + CSRF Protected)

- `GET /api/v1/ai/localai/health` — Checks LocalAI `/readyz` readiness, API key auth, installed models, latency, and active config source (`database` vs `environment`).
- `GET /api/v1/ai/web-fetch/settings` — Returns effective Web Fetch settings.
- `PUT /api/v1/ai/web-fetch/settings` — Updates Web Fetch settings in MySQL and invalidates Web Fetch caches.
- `POST /api/v1/ai/web-fetch/test` — Runs live Web Fetch (+ optional LocalAI extraction) and returns HTTP status, final URL, fetch method, cached status, extracted content preview, LocalAI response, formatted JSON output, execution durations, and structured error codes.

---

## 4. Module Integration

- **Content Sources (`Refresh Source`)**: Uses `get_effective_web_fetch_config`, SSRF-safe HTTPX + Playwright fallback, and `extract_with_localai` with the administrator's **AI Instructions for Record Fetching**. Consumes **zero Gemini tokens**, deduplicates records, refreshes shared sources once per cycle across websites, preserves previously valid records when a refresh fails, and keeps the Philippine-time sports eligibility rule (content scheduled for December 15 only uses matches on December 16 or later in `Asia/Manila`).
- **Blog Research & Sports Match Research (`BlogResearchService`)**: Automatically uses `fetch_url_evidence()` to retrieve live verified webpage content for administrator-attached reference URLs that do not yet have stored excerpts.
- **Website Scanner, Keyword Research, Blog Planner, Blog Generation, Editorial Planner & Internal Link Relevance**: Share the centralized `WebFetchService` / `fetch_url_evidence()` utilities and unified LocalAI internal endpoint (`http://localai:8080/v1`), while keeping Gemini strictly reserved for final complete article generation (one Gemini call per article under normal conditions).

---

## 5. Example: NBA Official Schedule Extraction

In **Content Sources** (or **AI Management → Test Web Fetch**):

- **Source Name**: `NBA Official Schedule`
- **Source URL**: `https://www.nba.com/schedule`
- **AI Instructions for Record Fetching**:
  > Read the supplied webpage content and extract upcoming NBA match schedules. Return a JSON array containing team names, confirmed match dates, match times, venue when available, and match status. Do not invent missing information.

When **Refresh Source** runs:
1. ContentHub fetches the official schedule page (and dated server-rendered NBA game pages when needed) via HTTPX.
2. Python extracts verified structured match candidates and passes clean untrusted evidence to LocalAI over `http://localai:8080/v1`.
3. LocalAI applies the extraction instructions and returns structured JSON.
4. Python validates every field against the fetched evidence, deduplicates fixtures, converts timestamps to `Asia/Manila` / UTC, and upserts Content Source records while keeping prior records intact if a future fetch fails.
