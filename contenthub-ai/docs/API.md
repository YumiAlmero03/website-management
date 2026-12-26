# ContentHub AI — REST API Specification

## 1. Conventions

- **Base Path:** `/api/v1`
- **Format:** JSON (`application/json`), UTF-8.
- **Timestamps:** ISO 8601 UTC (`2026-11-27T10:30:00Z`).
- **Authentication:** Server-side HTTP-only session cookie (`contenthub_session` by default).
- **CSRF Protection:** All mutating authenticated requests (`POST`, `PUT`, `PATCH`, `DELETE`) require the `X-CSRF-Token` header matching the active session's `csrf_token` returned by `/api/v1/auth/login` or `/api/v1/auth/me`.
- **Public Registration:** Permanently disabled (`404 Not Found` — no registration route exists).
- **Error Envelope:**
  ```json
  {
    "detail": "Human-readable error message",
    "code": "ERROR_CODE"
  }
  ```
- **Honest Unimplemented Behavior:** Endpoints or capabilities scheduled for Phases 3–6 are never mocked with fake success responses.

## 2. Phase 1 Endpoints (Preserved)

### Health & System Diagnostics

| Method | Path | Auth | CSRF | Description |
|---|---|---|---|---|
| `GET` | `/api/v1/health` | Public | No | Lightweight liveness check (`status`, `app_name`, `version`, `environment`, `timestamp`). |
| `GET` | `/api/v1/health/db` | Admin | No | Live MySQL connectivity check, server version, InnoDB/`utf8mb4` verification, latency, and pool settings. |
| `GET` | `/api/v1/health/system` | Admin | No | Application health, MySQL diagnostics, `psutil` CPU/RAM/Load/Disk metrics, Resource Guardian status, and storage writability. |

### Administrator Authentication

| Method | Path | Auth | CSRF | Description |
|---|---|---|---|---|
| `GET` | `/api/v1/auth/status` | Public | No | Returns `{ "admin_initialized": bool, "authenticated": bool, "app_name": str }`. |
| `POST` | `/api/v1/auth/login` | Public (Rate-limited) | No | Validates Argon2id credentials, creates hashed MySQL session, sets `HttpOnly` cookie, returns `{ "user", "csrf_token", "expires_at" }`. |
| `GET` | `/api/v1/auth/me` | Admin | No | Returns current administrator, `csrf_token`, and session expiry. |
| `POST` | `/api/v1/auth/logout` | Admin | **Yes** | Revokes server-side session in MySQL, clears cookie, logs audit event. |

### Dashboard

| Method | Path | Auth | CSRF | Description |
|---|---|---|---|---|
| `GET` | `/api/v1/dashboard/summary` | Admin | No | Optional query params: `website_id`, `category_id`. Returns Phase 1 + Phase 2.1 counts (active websites, categories, total/extracted contents, homepage/page/game_page/blog_index/blog_post/other breakdown, failed/pending counts, completed/failed/incomplete scans), recent scans, infrastructure health, and explicit Phase 3–6 `not_implemented` modules. |

### Application Settings & Activity Logs

| Method | Path | Auth | CSRF | Description |
|---|---|---|---|---|
| `GET` | `/api/v1/settings` | Admin | No | Returns configurable settings grouped by category (`general`, `publishing`, `resource_guardian`, `seo`, `backups`), masking secrets (`has_value`). |
| `PUT` | `/api/v1/settings` | Admin | **Yes** | Validates and updates settings, Fernet-encrypts secrets, writes redacted audit event. |
| `GET` | `/api/v1/logs/activity` | Admin | No | Paginated (`page`, `page_size`), filterable (`category`, `level`, `search`) redacted audit log listing. |

## 3. Phase 2.1 Endpoints — Website-Centric Monitoring, Categories, Scanner & Content Library

All Phase 2.1 endpoints require an authenticated administrator session (`401` otherwise). All mutating endpoints enforce `X-CSRF-Token` validation (`403` otherwise). Legacy `/api/v1/brands` and `/api/v1/articles` namespaces have been removed cleanly in favor of website-centric `/websites` and `/contents`.

### Custom Website Categories (Managed under Settings)

| Method | Path | Auth | CSRF | Description |
|---|---|---|---|---|
| `GET` | `/api/v1/website-categories` | Admin | No | Lists administrator-defined categories (`include_archived=false` by default) with live `website_count` totals. |
| `POST` | `/api/v1/website-categories` | Admin | **Yes** | Create a custom website category (`name`, optional `slug`, `description`, `sort_order`). |
| `GET` | `/api/v1/website-categories/{category_id}` | Admin | No | Retrieve single category details. |
| `PATCH` | `/api/v1/website-categories/{category_id}` | Admin | **Yes** | Rename, edit description/sort order, or archive/restore (`is_archived`). |
| `DELETE` | `/api/v1/website-categories/{category_id}` | Admin | **Yes** | Delete an unused category (`409 Conflict` if websites are still assigned). |

### Website Management, Merged Brand Profile, Sources & URL Rules

| Method | Path | Auth | CSRF | Description |
|---|---|---|---|---|
| `GET` | `/api/v1/websites` | Admin | No | Paginated (`page`, `page_size`), filterable (`category_id`, `status`, `website_type`, `search`) list with merged brand profile & live content breakdown counts. |
| `POST` | `/api/v1/websites` | Admin | **Yes** | Register website directly without pre-creating a brand. Accepts full URL or bare domain, SSRF-validates, assigns optional `category_id`, and stores merged brand/language/SEO/crawl configuration (`crawl_batch_size`, `crawl_max_urls_per_run`, `single_source_only`). |
| `GET` | `/api/v1/websites/{website_id}` | Admin | No | Full website details, brand guidelines, schedule state, and content breakdown counts. |
| `GET` | `/api/v1/websites/{website_id}/keyword-bank` | Admin | No | Alphabetized, deduplicated array of manual entries and focus, secondary, and extracted keywords from the website's eligible content. |
| `PATCH` | `/api/v1/websites/{website_id}` | Admin | **Yes** | Partial update of website metadata, category assignment, brand guidelines, endpoints, crawl limits, or status. |
| `DELETE` | `/api/v1/websites/{website_id}` | Admin | **Yes** | Delete website (`409 Conflict` while discovered `website_contents` exist; set `status="archived"` instead). |
| `POST` | `/api/v1/websites/{website_id}/logo` | Admin | **Yes** | Multipart upload (`file`) for the website's brand logo (Pillow-validated, stored under `STORAGE_ROOT/images/`, saved as `website.logo_url`). |
| `POST` | `/api/v1/websites/{website_id}/test` | Admin | **Yes** | SSRF-hardened connectivity test returning HTTP status, final URL, page title, and detected CMS/framework (`website_type`). |
| `POST` | `/api/v1/websites/{website_id}/discover` | Admin | **Yes** | Multi-source auto-discovery across homepage links, `robots.txt` Sitemaps, RSS/Atom feeds, WordPress REST API, and `/llms.txt`. Pass `?apply=true` to persist discovered endpoints into `websites` & `website_discovery_sources`. |
| `GET` | `/api/v1/websites/{website_id}/sources` | Admin | No | Lists tracked discovery endpoints (`website_discovery_sources`) with per-endpoint ETag, Last-Modified, HTTP status, `last_urls_found`, and errors. |
| `PATCH` | `/api/v1/websites/{website_id}/sources/{source_id}` | Admin | **Yes** | Enable or disable an individual discovery endpoint (`is_enabled`). |
| `GET` | `/api/v1/websites/{website_id}/rules` | Admin | No | Lists website-specific URL classification/exclusion rules (`website_url_rules`). |
| `POST` | `/api/v1/websites/{website_id}/rules` | Admin | **Yes** | Add a custom URL classification rule (`pattern`, `match_mode` = `glob`/`prefix`/`exact`/`regex`, `target_content_type`, `priority`, `notes`). |
| `PATCH` | `/api/v1/websites/{website_id}/rules/{rule_id}` | Admin | **Yes** | Update an existing URL classification rule. |
| `DELETE` | `/api/v1/websites/{website_id}/rules/{rule_id}` | Admin | **Yes** | Delete a URL classification rule. |

### Website Scans & URL-Level Diagnostics

| Method | Path | Auth | CSRF | Description |
|---|---|---|---|---|
| `POST` | `/api/v1/websites/{website_id}/scan` | Admin | **Yes** | Enqueue non-blocking scan (`202 Accepted`). Optional JSON body `{ "scan_mode": "full" | "incremental" | "resume" | "retry_failed" | "discover_only", "max_urls", "batch_size" }`. |
| `GET` | `/api/v1/websites/{website_id}/scan-logs` | Admin | No | Paginated scan history with per-type counts (`homepage_count`, `page_count`, `blog_post_count`, `other_count`), `urls_pending_extraction`, `discovered_sitemaps`, and source completion/failure logs. |
| `GET` | `/api/v1/scans/{scan_id}` | Admin | No | Live scan progress (`status`: `pending`, `processing`, `completed`, `partially_completed`, `incomplete`, `paused`, `failed`, `cancelled`, plus `current_source` / `current_url`). |
| `GET` | `/api/v1/scans/{scan_id}/items` | Admin | No | Paginated per-URL discovery/extraction diagnostics (`status`, `failures_only=true`) showing exact HTTP status, failure reason, and error detail. |
| `POST` | `/api/v1/scans/{scan_id}/retry` | Admin | **Yes** | Enqueue a `resume` (when pending URLs remain) or `retry_failed` scan (`202 Accepted`). |

### Universal Content Library & Media Assets

| Method | Path | Auth | CSRF | Description |
|---|---|---|---|---|
| `GET` | `/api/v1/contents/stats` | Admin | No | Live database tab counts (`total_discovered`, `homepage_count`, `page_count`, `game_page_count`, `blog_post_count`, `blog_index_count`, `other_count`, `pending_count`, `failed_count`, `updated_count`, `excluded_count`) filterable by `website_id` and `category_id`. |
| `GET` | `/api/v1/contents` | Admin | No | Paginated (`page`, `page_size`), filterable (`website_id`, `category_id`, `tab`, `content_type`, `extraction_status`, `language`, `tag_or_category`, `status`, `change_filter`, `search`, `include_excluded`, `sort_by`, `sort_dir`) listing of `website_contents` alongside live `stats`. |
| `GET` | `/api/v1/contents/{content_id}` | Admin | No | Full content record (`original_content`, `extracted_content`, `markdown_content`, `optimized_context`, `structured_data_json`, `classification_method`, `manual_classification_override`, `http_status`, `extraction_error`, hashes, media, revisions). |
| `PATCH` | `/api/v1/contents/{content_id}` | Admin | **Yes** | Manually reclassify `content_type` (sets `manual_classification_override=true` so scans never overwrite it), toggle `is_excluded`, update status, tags, categories, or language. |
| `POST` | `/api/v1/contents/{content_id}/reprocess` | Admin | **Yes** | SSRF-validated single-URL re-fetch and content-type-aware extraction, preserving `manual_classification_override`, updating failure status or creating a `content_revisions` snapshot on changes. |
| `GET` | `/api/v1/contents/{content_id}/revisions` | Admin | No | Chronological revision history (`content_revisions`) whenever extracted `content_hash` changes. |
| `GET` | `/api/v1/media` | Admin | No | Paginated (`page`, `page_size`), filterable by `website_id` listing of `media_assets`. |
| `GET` | `/api/v1/media/{media_id}` | Admin | No | Single media asset metadata. |
| `GET` | `/api/v1/media/{media_id}/file` | Admin | No | Streams locally stored image asset with validated `Content-Type` and strict path confinement. |

## 4. Phase 3 Endpoints — Social Profiles, AI Engine & Draft Management

All Phase 3 endpoints require an authenticated administrator session (`401` otherwise) and CSRF validation on mutations (`403` otherwise).

### Platforms & Website-Owned Social Profiles

| Method | Path | Auth | CSRF | Description |
|---|---|---|---|---|
| `GET` | `/api/v1/platforms` | Admin | No | Lists enabled platform capabilities (char limits, X 23-char URL counting rule, credential field definitions). |
| `GET` | `/api/v1/social-profiles` | Admin | No | Lists all social destination profiles, optionally filtered by `website_id`. Returns masked credentials (`Cache-Control: no-store`). |
| `GET` | `/api/v1/websites/{website_id}/social-profiles` | Admin | No | Lists all configured social profiles belonging to a website (multiple per platform supported). |
| `POST` | `/api/v1/websites/{website_id}/social-profiles` | Admin | **Yes** | Create a manual or API-ready social profile under a website (`201 Created`; `auto_publish_enabled=true` rejected `422`). |
| `GET` | `/api/v1/social-profiles/{profile_id}` | Admin | No | Fetch single social profile with masked credential status. |
| `PATCH` | `/api/v1/social-profiles/{profile_id}` | Admin | **Yes** | Update profile rules, language, hashtags/CTA/instructions, or selectively update/clear Fernet credentials. |
| `DELETE` | `/api/v1/social-profiles/{profile_id}` | Admin | **Yes** | Delete a social profile (`409` if blocked or cascades cleanup per constraints). |

### AI Functions

| Method | Path | Auth | CSRF | Description |
|---|---|---|---|---|
| `GET` | `/api/v1/ai/functions` | Admin | No | List functions by group with their purpose, automatic behavior, current provider ID and compatible configurations. Each option includes the effective model. |
| `PATCH` | `/api/v1/ai/functions` | Admin | **Yes** | Update the supplied assignments across all websites and return the refreshed list. Unknown keys and incompatible providers reject the whole change with `422`. |

For example, `{"assignments":{"social_generation":7,"blog_research":null}}` selects saved configuration 7 for social drafts and restores Automatic for research verification. Omitted keys keep their previous choices. Requests that accept a one-time `provider_id` give it priority over the saved assignment. Article corrections and social draft regeneration inherit the corresponding writer when set to Automatic. Both endpoints return `Cache-Control: no-store`.

### AI Provider Configuration, Testing & Models

| Method | Path | Auth | CSRF | Description |
|---|---|---|---|---|
| `GET` | `/api/v1/ai/providers` | Admin | No | List saved Gemini, OpenRouter and LocalAI configurations with masked API keys (`Cache-Control: no-store`). |
| `POST` | `/api/v1/ai/providers` | Admin | **Yes** | Create a configuration (`201 Created`). Fernet encrypts stored keys. The API enforces `allow_paid_fallback=false`. |
| `PATCH` | `/api/v1/ai/providers/{provider_id}` | Admin | **Yes** | Update selected model, temperature, quotas, toggles, default status, or replace/clear API key. |
| `DELETE` | `/api/v1/ai/providers/{provider_id}` | Admin | **Yes** | Remove a configuration. Reassign any functions using it first or the API returns `409`. |
| `POST` | `/api/v1/ai/providers/{provider_id}/test` | Admin | **Yes** | Test connectivity for this configuration and run an optional live probe if `verify_generation=true`. |
| `GET` | `/api/v1/ai/providers/{provider_id}/models` | Admin | No | List or refresh (`refresh=true`) the provider’s models. Gemini lists Flash-Lite and Flash first. |

### Website Knowledge Profiles & Sandboxed Prompt Manager

| Method | Path | Auth | CSRF | Description |
|---|---|---|---|---|
| `GET` | `/api/v1/websites/{website_id}/knowledge-profile` | Admin | No | Retrieve website knowledge profile, per-field provenance, manual overrides, and live `is_outdated` status. |
| `PATCH` | `/api/v1/websites/{website_id}/knowledge-profile` | Admin | **Yes** | Save manual overrides (`admin` provenance) and optionally approve (`approve=true`), creating a version snapshot. |
| `POST` | `/api/v1/websites/{website_id}/knowledge-profile/generate` | Admin | **Yes** | Synthesize a compact knowledge profile using the selected provider (`preserve_manual_overrides=true` by default). |
| `GET` | `/api/v1/websites/{website_id}/knowledge-profile/revisions` | Admin | No | Version history snapshots for a website knowledge profile. |
| `GET` | `/api/v1/ai/prompts` | Admin | No | List Jinja2 prompt templates (filterable by `task_type`, `website_id`, `social_profile_id`). |
| `POST` | `/api/v1/ai/prompts` | Admin | **Yes** | Create custom scoped prompt template (`201 Created`; validates against `ALLOWED_PROMPT_VARIABLES` & dunder rules). |
| `PATCH` | `/api/v1/ai/prompts/{prompt_id}` | Admin | **Yes** | Update prompt instructions/body cleanly, incrementing version & appending a revision snapshot. |
| `POST` | `/api/v1/ai/prompts/{prompt_id}/preview` | Admin | **Yes** | Render prompt offline against real/sample website content with ZERO Gemini API calls (`estimated_input_tokens`). |
| `GET` | `/api/v1/ai/prompts/{prompt_id}/revisions` | Admin | No | Prompt revision history. |

### Content Destination Resolution, Generation Jobs, Usage, Cache & Draft Queue

| Method | Path | Auth | CSRF | Description |
|---|---|---|---|---|
| `GET` | `/api/v1/contents/{content_id}/social-destinations` | Admin | No | Preview automatically selected active, generation-enabled social profiles (or friendly empty-profile guard message). |
| `POST` | `/api/v1/contents/{content_id}/generate-social` | Admin | **Yes** | Enqueue background social generation job (`202 Accepted`; zero platform selection parameters needed). |
| `GET` | `/api/v1/contents/{content_id}/social-posts` | Admin | No | List social drafts generated from a specific `website_contents` item. |
| `GET` | `/api/v1/ai/jobs` / `GET /api/v1/ai/jobs/{job_id}` | Admin | No | Inspect MySQL AI background generation jobs (`queued`, `processing`, `deferred`, `completed`, `partially_completed`, `failed`, `cancelled`). |
| `POST` | `/api/v1/ai/jobs/{job_id}/retry` / `.../cancel` | Admin | **Yes** | Re-queue failed/deferred job (`202`) or cancel an active/deferred job. |
| `GET` | `/api/v1/ai/usage` | Admin | No | Daily/monthly usage, measured vs `unknown` tokens, cache hit rate, quota status, and website/model/task breakdowns (`estimated_cost_usd_month` remains `null`). |
| `GET` | `/api/v1/ai/history` / `GET /api/v1/ai/history/export` | Admin | No | Paginated invocation metadata and UTF-8 CSV download. List filters include website, provider, task, status and `model_search`. |
| `GET` | `/api/v1/ai/prompt-logs/{log_id}` | Admin | No | `Cache-Control: no-store`. Reads the redacted system instruction, user prompt, and provider response for a history entry. `capture_status` is `captured`, `not_captured`, or `unavailable`. Missing IDs return `404`. |
| `GET` | `/api/v1/ai/cache/stats` / `POST /api/v1/ai/cache/invalidate` | Admin | No / **Yes** | Inspect cached SHA-256 responses and selectively invalidate expired, website-scoped, or selected entries. |
| `GET` | `/api/v1/social-posts` / `GET /api/v1/social-posts/{post_id}` | Admin | No | Filterable (`website_id`, `social_profile_id`, `platform_id`, `status`, `website_content_id`) draft queue with live status tab totals. |
| `PATCH` | `/api/v1/social-posts/{post_id}` | Admin | **Yes** | Manually edit caption/title/hashtags/CTA, recalculate `assembled_content` & platform-aware char count, mark `is_manually_edited=true`, and add a revision. |
| `POST` | `/api/v1/social-posts/{post_id}/{approve|reject|archive}` | Admin | **Yes** | Review status transitions (note: live external `/publish` remains unimplemented until Phase 4). |
| `POST` | `/api/v1/social-posts/{post_id}/regenerate` | Admin | **Yes** | Enqueue targeted single-draft regeneration (`202 Accepted`) preserving prior manual/AI revisions. |
| `GET` | `/api/v1/social-posts/{post_id}/revisions` | Admin | No | Draft version history snapshots. |

### Content Approval, Inline SEO Keyword Mapping & Reusable Keyword Map

| Method | Path | Auth | CSRF | Description |
|---|---|---|---|---|
| `GET` | `/api/v1/content-approvals` | Admin | No | Paginated review queue (`awaiting_extraction`, `pending_review`, `needs_rereview`, `approved`, `rejected`) with stats & cannibalization counts. |
| `GET` | `/api/v1/content-approvals/stats` | Admin | No | Queue totals (website/category filterable) used for Dashboard & Sidebar live notification badge. |
| `GET` | `/api/v1/content-approvals/{content_id}` | Admin | No | Full review detail with extracted content, YAKE terms, cannibalization warnings, keyword revisions & approval audit history. |
| `PATCH` | `/api/v1/content-approvals/{content_id}/keywords` | Admin | **Yes** | Edit focus keyphrase, secondary keywords, anchor variations, image alt suggestions & content classification; increments keyword version & locks from scan overwrite. |
| `POST` | `/api/v1/content-approvals/{content_id}/keywords/suggest-ai` | Admin | **Yes** | Refine secondary keywords with OpenRouter or LocalAI using the canonical page link and main-keyword exclusion. Python removes duplicate main keywords. Full scans have a separate assignment. |
| `POST` | `/api/v1/content-approvals/{content_id}/approve` | Admin | **Yes** | Approve extracted content + keywords, accepting inline keyword & content-type edits in the same action; triggers auto social draft generation **once** for newly published non-baseline blog posts. |
| `POST` | `/api/v1/content-approvals/bulk-approve` | Admin | **Yes** | Bulk approve selected extracted records with optional per-item inline overrides. |
| `POST` | `/api/v1/content-approvals/{content_id}/reject` | Admin | **Yes** | Reject content cleanly (blocks AI generation and prevents repeated approval prompts on unchanged rescans). |
| `POST` | `/api/v1/content-approvals/{content_id}/reopen` | Admin | **Yes** | Return item to `needs_rereview`. |
| `GET` | `/api/v1/content-approvals/keyword-map` | Admin | No | Website/type/search filterable Keyword Map overview with cannibalization conflict counts. |
| `GET` | `/api/v1/content-approvals/websites/{website_id}/approved-keywords` | Admin | No | Reusable `KeywordReuseService` endpoint returning approved `{website_id, content_id, canonical_url, title, content_type, focus_keyphrase, secondary_keywords, anchor_text_variations, approval_status}`. |

## 5. Phase 5 Editorial APIs

All routes below require an administrator session. Mutating requests require `X-CSRF-Token`.

| Method | Path | Description |
|---|---|---|
| `GET`, `PUT` | `/api/v1/editorial/websites/{website_id}/settings` | Read/update website-specific editorial preferences and inherited profile values. |
| `GET`, `POST` | `/api/v1/editorial/websites/{website_id}/plans` | List plans or create a plan from saved Search Console opportunities. |
| `GET`, `POST` | `/api/v1/editorial/websites/{website_id}/topics` | List/create website-scoped editorial topics. |
| `PATCH` | `/api/v1/editorial/websites/{website_id}/topics/{topic_id}` | Update topic fields/status using guarded transitions. |
| `GET` | `/api/v1/editorial/websites/{website_id}/articles` | Paginate article workspaces. |
| `POST` | `/api/v1/editorial/websites/{website_id}/topics/{topic_id}/article` | Create or reuse an article workspace only after the topic is approved. |
| `GET`, `PUT` | `/api/v1/editorial/websites/{website_id}/articles/{article_id}` | Read/save sanitized article content with revision tracking. |
| `POST` | `/api/v1/editorial/websites/{website_id}/articles/{article_id}/approve` | Explicitly approve a non-empty article draft. |
| `GET` | `/api/v1/editorial/websites/{website_id}/articles/{article_id}/validation` | Return deterministic SEO checklist warnings; score is not a Google ranking metric. |
| `GET`, `POST` | `/api/v1/editorial/websites/{website_id}/articles/{article_id}/sources` | List/add safely fetched research references or notes. |
| `GET`, `POST` | `/api/v1/editorial/websites/{website_id}/articles/{article_id}/links` | List/recommend internal links based on approved keyword mappings. |
| `GET` | `/api/v1/editorial/websites/{website_id}/articles/{article_id}/revisions` | List immutable article revisions. |
| `GET` | `/api/v1/editorial/websites/{website_id}/articles/{article_id}/publications` | List publication records. Manual records are not API-verified. |
| `POST` | `/api/v1/editorial/websites/{website_id}/articles/{article_id}/manual-publication` | Record an administrator-reported published URL. |
| `GET`, `POST` | `/api/v1/editorial/websites/{website_id}/publishing-profiles` | List or create encrypted WordPress/Blogger profiles. |
| `PATCH` | `/api/v1/editorial/websites/{website_id}/publishing-profiles/{profile_id}` | Update an article publishing profile. |
| `POST` | `/api/v1/editorial/websites/{website_id}/publishing-profiles/{profile_id}/test` | Test the configured CMS credentials without publishing an article. |
| `POST` | `/api/v1/editorial/websites/{website_id}/articles/{article_id}/generate` | Queue article generation with the selected writer through the existing AI generation jobs. The linked topic must be approved. |
| `POST` | `/api/v1/editorial/websites/{website_id}/articles/{article_id}/publish/{profile_id}` | Queue an approval-gated WordPress/Blogger publication job. |
| `GET` | `/api/v1/editorial/publication-jobs/{job_id}` | Read article publication job status. |
| `POST` | `/api/v1/editorial/publication-jobs/{job_id}/retry` | Retry an eligible failed publication job. |
| `GET` | `/api/v1/seo/websites/{website_id}/search-console` | Read cached Search Analytics. |
| `POST` | `/api/v1/seo/websites/{website_id}/search-console/refresh` | Explicitly refresh analytics subject to the per-website quota cooldown. |
| `GET` | `/api/v1/seo/websites/{website_id}/opportunities` | List application-scored opportunities. |
| `POST` | `/api/v1/seo/websites/{website_id}/opportunities/recompute` | Recompute opportunities from stored Search Console metrics. |
| `PATCH` | `/api/v1/seo/websites/{website_id}/opportunities/{opportunity_id}` | Save/accept/dismiss an opportunity. |
| `POST` | `/api/v1/seo/websites/{website_id}/keyword-research` | Normalize/classify entered and already approved website keywords without inventing volume. |
| `GET` | `/api/v1/seo/websites/{website_id}/trends?geo=US` | Read regional Google Trends RSS query titles; these are not search-volume metrics. |
| `GET` | `/api/v1/seo/websites/{website_id}/cannibalization` | Return possible keyword/topic conflicts with evidence. |
| `GET` | `/api/v1/seo/websites/{website_id}/content-gaps` | Return observed Search Console query/content gaps. |

WordPress and Blogger use queued background jobs and mocked integration tests; this is not a claim of live credential verification. Hashnode automation remains disabled pending verification of its official API contract.


---

## Phase 4 Social Publishing API Reference

All mutating endpoints require an authenticated session cookie plus `X-CSRF-Token`, except `/api/v1/public-media/{token}` which serves strictly token-scoped prepared images over GET.

### Social Profile Connections & OAuth 2.0 / PKCE
- `GET /api/v1/publishing/connections` — List connection status, scopes, target resource, and platform capabilities (`?website_id=`).
- `GET /api/v1/social-profiles/{profile_id}/connection-status` — Inspect single profile connection state & API restrictions.
- `POST /api/v1/social-profiles/{profile_id}/connect` — Start OAuth (`mode="oauth"`), validate direct tokens (`mode="credentials"`), or activate `mode="manual"`.
- `POST /api/v1/social-profiles/{profile_id}/oauth/complete` — Exchange OAuth authorization `code` + verify single-use hashed `state` & PKCE verifier.
- `POST /api/v1/social-profiles/{profile_id}/refresh-targets` — Reload the Facebook Page picker using the encrypted OAuth user token. Requires administrator authentication and CSRF. The existing destination stays selected. For portfolio discovery pass `"scopes": ["business_management"]` when starting Facebook OAuth. The adapter also requests its base Page permissions. The response includes portfolio names and any partial discovery warnings in `metadata` and each Page’s portfolio names in `available_targets[].metadata.business_portfolios`.
- `POST /api/v1/social-profiles/{profile_id}/select-target` — Select discovered Facebook Page, Instagram Business account, GBP Location, LinkedIn Org, or Pinterest Board.
- `POST /api/v1/social-profiles/{profile_id}/verify` — Run live read-only verification against platform API.
- `POST /api/v1/social-profiles/{profile_id}/refresh` — Refresh OAuth access token when supported (`Google`, `Threads`, `LinkedIn`, `Pinterest`, `X`).
- `POST /api/v1/social-profiles/{profile_id}/paid-policy` — Toggle explicit pay-per-use opt-in (`allow_paid_publishing` for X/Twitter).
- `POST /api/v1/social-profiles/{profile_id}/disconnect` — Clear Fernet-encrypted tokens cleanly or switch to manual fallback.

### Publishing Hub, Preflight, Scheduling & Manual Workflow
- `GET /api/v1/social-posts` — Supports Phase 4 `view` (`drafts`, `pending_review`, `approved`, `scheduled`, `publishing`, `published`, `failed`, `manual_publishing`, `archived`), `publishing_status`, `date_from`, `date_to`, `search`.
- `POST /api/v1/social-profiles/{profile_id}/test-post` — Admin session and `X-CSRF-Token` required. Body `{"caption": "Test post from ContentHub AI."}`. Returns `201` with an unpublished `SocialPostResponse` in `pending_review` and its initial revision saved. No source content, AI generation, or publishing job is created. Empty captions return `422` and unknown profiles return `404`.
- `PATCH /api/v1/social-posts/{post_id}` — Supports `title`, `caption`, `cta_text`, `hashtags`, `alternative_captions`, `utm_params`, and automatic material-edit approval invalidation + schedule cancellation.
- `GET /api/v1/social-posts/{post_id}/preflight` — Run 11-point preflight validation (`?confirm_paid_api=true|false`).
- `GET /api/v1/social-posts/{post_id}/media` & `PUT /api/v1/social-posts/{post_id}/media` — Attach/reorder media assets (`PUT` invalidates prior approval if modified).
- `POST /api/v1/social-posts/{post_id}/publish` — Requires `{"confirm": true}`; creates durable MySQL `PublishingJob` and dispatches worker (`202 Accepted`).
- `POST /api/v1/social-posts/{post_id}/schedule` — Schedule or reschedule post (`scheduled_at` + `display_timezone`).
- `POST /api/v1/social-posts/{post_id}/cancel-schedule` — Cancel pending schedule cleanly.
- `POST /api/v1/social-posts/{post_id}/mark-published` — Record manual live URL (`published_url`, optional `external_post_id` & `notes`) -> `manually_published`.
- `GET /api/v1/social-posts/{post_id}/logs` — List redacted publishing attempt logs.

### Jobs, Reconciliation, Calendar, History & Public Media
- `GET /api/v1/publishing/jobs` & `GET /api/v1/publishing/jobs/{job_id}` — Inspect durable publishing queue state.
- `POST /api/v1/publishing/jobs/{job_id}/retry` — Explicit retry for failed/deferred jobs (blocks auto-retry of `verification_required`).
- `POST /api/v1/publishing/jobs/{job_id}/reconcile` — Resolve ambiguous timeout outcomes (`resolution`: `auto` | `confirm_published` | `confirm_missing`).
- `GET /api/v1/publishing/calendar` — Date-window events for FullCalendar (`start`, `end`, `website_id`, `social_profile_id`, `platform_key`, `status`).
- `GET /api/v1/publishing/history` & `GET /api/v1/publishing/history/export` — Query permanent `publication_records` snapshots or export UTF-8 CSV.
- `GET /api/v1/publishing/statistics` — Phase 4 queue, success, attention, and expiration metrics (`phase4_metrics` also surfaced in `GET /api/v1/dashboard/summary`).
- `GET /api/v1/public-media/{token}` — Serve token-scoped prepared image files (`STORAGE_ROOT/prepared_media/`) before expiration.

## Phase 6 automation endpoints

All routes require an administrator session. Mutations also require
`X-CSRF-Token`.

| Method | Route | Operation |
|---|---|---|
| GET | `/api/v1/automation/settings` | Managed mode, pause state, and worker and dispatcher health |
| PUT | `/api/v1/automation/settings` | Set the `paused` flag |
| GET | `/api/v1/automation/websites/{id}/rules` | Available site rules, status, and readiness |
| PUT | `/api/v1/automation/websites/{id}/rules/{kind}` | Update schedule and enabled state |
| POST | `/api/v1/automation/websites/{id}/rules/{kind}/run` | Queue a live action or preview with `{"dry_run":true}` |
| GET | `/api/v1/automation/jobs` | Filtered paginated history |
| GET | `/api/v1/automation/jobs/{id}` | Job detail, progress, result, and error |
| POST | `/api/v1/automation/jobs/{id}/actions/{action}` | Pause, resume, cancel, or retry |
| GET | `/api/v1/dashboard/daily-activity` | App-local daily counts, optionally scoped by `website_id` or `category_id` |
| POST | `/api/v1/indexing/websites/{id}/requests` | Record a pre-existing request using `content_id` and optional `requested_at` |

See [Automation Engine](AUTOMATION_ENGINE.md) for eligibility and recovery.

## Phase 6.1 medium and source endpoints

All routes below use `/api/v1`, an administrator session, and the normal
CSRF requirement for mutations.

| Route | Methods and purpose |
|---|---|
| `/mediums` | `GET`, `POST` for filtered accounts and creation |
| `/mediums/platforms` | `GET`, `POST` and `PATCH /{platform_id}` for categories and platform options |
| `/mediums/{id}` | `GET`, `PATCH` and `POST /archive` for account management |
| `/mediums/{id}/websites/{website_id}` | `PUT`, `DELETE` for assignment, `PUT /allocation` for website limits, and `POST /social-profile` for linking a legacy profile |
| `/mediums/{id}/posting-targets` | `GET` for Philippine day and month totals, with optional `day` and `website_id` |
| `/mediums/{id}/reservations` | `GET`, `POST` for shared posting capacity |
| `/mediums/{id}/manual-tasks` | `GET`, `POST` for prepared posting tasks |
| `/mediums/manual-tasks/{task_id}` | `PATCH` for editing and `POST /complete` or `/cancel` for outcomes |
| `/content-sources` | `GET`, `POST` for registered sources |
| `/content-sources/{id}` | `GET`, `PATCH` and `POST /archive`, `/restore`, or `/refresh` |
| `/content-sources/{id}/items` | `GET` for cached evidence and `POST /manual` for a manual reference |
| `/content-sources/{id}/sports` | `GET` for matches and `POST /manual` for verified fixtures |

Editorial plan and topic creation accept `medium_id` and `post_type`.
Topic creation accepts `target_content_id` for backlinks and `content_source_id`
for random posts. `POST /api/v1/editorial/weekly-plans/reschedule` accepts
`source_kind` (`editorial_topic`, `social_post`, `manual_task`), `source_id`,
`target_date`, and optional `display_timezone` to move unpublished calendar
cards while enforcing medium capacity quotas. Editorial, social, and manual
backlink planning enforce at most one backlink per canonical platform family
per page across mediums on that platform. Existing Editorial publishing profiles
accept `medium_id`.
Their provider-specific routes expose `GET /blogger-blogs` and
`POST /telegraph-account` with `{"confirmed":true}`. Credentials stay encrypted.

Medium account updates accept `backlink_post_count`,
`backlink_post_frequency`, `random_post_count`, and `random_post_frequency`.
Send both fields for each post type being changed. Counts are nonnegative
integers, and frequencies are `daily`, `weekly`, or `monthly`. The account
response marks ambiguous legacy settings with `backlink_post_limits_need_review`
or `random_post_limits_need_review`. Omit the pair to preserve that type's limits.

## Phase 6.2 Backlink Indexing Manager endpoints

All routes below use `/api/v1`, require an administrator session, and require `X-CSRF-Token` on mutations. Existing Content Library indexing routes under `/api/v1/indexing/*` are preserved unchanged.

| Route | Methods and purpose |
|---|---|
| `/backlink-indexing` | `GET` paginated table with 6 filters (`website_id`, `medium_id`, `platform_key`, `backlink_tier`, `google_index_status`, `indexnow_status`), 8 summary metrics, and active job progress |
| `/backlink-indexing/run` | `POST` queue a 12-step background run (`max_urls_per_run` default `10`) |
| `/backlink-indexing/jobs/{job_id}` | `GET` job status, counters, deferral, and progress |
| `/backlink-indexing/jobs/{job_id}/cancel` | `POST` cancel queued/deferred/processing job |
| `/backlink-indexing/jobs/{job_id}/retry` | `POST` retry failed, deferred, or cancelled job |
| `/backlink-indexing/{backlink_id}` | `GET` full technical check, 10-field Search Console report, and submission history |
| `/backlink-indexing/{backlink_id}/record-google-request` | `POST` mark manual Search Console request submitted and schedule rechecks |
| `/backlink-indexing/submit-sitemap` | `POST` submit website `sitemap_url` to authorized Search Console Sitemaps API |
| `/websites/{website_id}/backlink-bank` | `GET`, `POST` list or add Tier 1 / Tier 2 / Tier 3 backlinks for a root website |
| `/indexing-integrations` | `GET` masked IndexNow configs, Google Search Console properties, website reuse options, and General Settings |
| `/indexing-integrations/general` | `PUT` update global limits (`max_urls_per_run`, `requests_per_day`, concurrency, recheck cadence, `auto_processing_enabled`, etc.) |
| `/indexing-integrations/indexnow` | `POST` add host configuration; `PATCH /{id}`, `DELETE /{id}` |
| `/indexing-integrations/indexnow/{config_id}/generate-key` | `POST` regenerate verification key and default `keyLocation` |
| `/indexing-integrations/indexnow/{config_id}/key-file` | `GET` download `<key>.txt` (`text/plain; charset=utf-8`) |
| `/indexing-integrations/indexnow/{config_id}/verify` | `POST` fetch and verify host key ownership |
| `/indexing-integrations/google` | `POST` add Search Console property config (`website_reuse`, `service_account`, `oauth`); `PATCH /{id}`, `DELETE /{id}` |
| `/indexing-integrations/google/{config_id}/upload-service-account` | `POST` multipart JSON upload (Fernet-encrypted, masked in responses) |
| `/indexing-integrations/google/{config_id}/test` | `POST` test credentials and load accessible Search Console properties |

## Weekly website blog generation

All routes use `/api/v1/blog-generation`. Reads require administrator
authentication. Writes also require the session CSRF token.

| Method and path | Purpose |
| --- | --- |
| `GET /{website_id}/settings` | Saved website blog settings or defaults in Asia/Manila |
| `PUT /{website_id}/settings` | Save posting targets, weekly timing, language, writing guidance, and an optional verified publishing profile |
| `GET /{website_id}/weeks/{monday}` | Monday–Sunday plan, counters, per-article workflow status, public links, and indexing status |
| `POST /{website_id}/weeks/{monday}/generate` | Queue the week in Automation and return the job ID and status with HTTP 202 |
| `POST /{website_id}/weeks/{monday}/approve-all` | Approve eligible drafts individually and return approved and skipped counts |
| `POST /{website_id}/articles/{article_id}/approve` | Pin an approved revision and use its future planned time or a supplied `scheduled_at` |
| `POST /{website_id}/articles/{article_id}/reschedule` | Reserve a new future `scheduled_at` without changing the approved revision |
| `POST /{website_id}/articles/{article_id}/reject` | Remove the unpublished draft and release its reservations |
| `POST /{website_id}/articles/{article_id}/cancel` | Cancel pending publication and release its reservations |
| `GET /{website_id}/articles/{article_id}/export` | Download approved Markdown for manual posting |

Supply a Monday as `YYYY-MM-DD`. Send publication timestamps with an explicit
UTC offset. Existing Editorial routes retain article editing, generation,
validation, revision history, and manual publication confirmation. Managed
article responses include a `website_blog` object. The generic immediate
publishing endpoint blocks managed articles so publication goes through the
approved schedule. [Blog Generation](BLOG_GENERATION.md)


## Centralized Social Media Integrations & Website Account Connections (`/api/v1`)

All `GET` routes require admin session authentication (`require_admin`); all `POST`/`PUT`/`PATCH`/`DELETE` routes require `X-CSRF-Token` (`require_csrf`). Responses include `Cache-Control: no-store` and never return decrypted tokens or secrets.

### Settings → Social Media Integrations
- `GET /api/v1/social-integrations/overview` — Provider catalog (Facebook active; future platforms marked unimplemented), masked Meta App credentials status, connected OAuth accounts, discovered Business Portfolios, and centralized publishing accounts.
- `PUT /api/v1/social-integrations/facebook/app` — Save encrypted Meta App ID / App Secret in `application_settings`.
- `POST /api/v1/social-integrations/oauth/start` — Create single-use OAuth state and return Meta authorization URL (`Connect Facebook Account`, `Connect Additional Account`, or `reconnect_connection_id`).
- `POST /api/v1/social-integrations/oauth/complete` — Validate state, exchange code for long-lived user token, discover Businesses & Pages (`me/accounts`, `me/businesses`, `owned_pages`, `client_pages`), deduplicate Pages, and store authorizations.
- `POST /api/v1/social-integrations/oauth-connections/{connection_id}/refresh` — Re-sync Businesses, Pages, permissions, and tokens for an OAuth connection.
- `POST /api/v1/social-integrations/oauth-connections/{connection_id}/test` — Verify token validity, expiration, and permissions via `/me`, `/me/permissions`, and `/debug_token`.
- `POST /api/v1/social-integrations/oauth-connections/{connection_id}/disconnect` — Clear OAuth tokens, fail over shared Pages to remaining active OAuth accounts, and preserve website assignments and publication history.
- `PATCH /api/v1/social-integrations/accounts/{account_id}` — Toggle `is_active` or assign/clear the account's Social `medium_id`.

### Websites → Select Website → Social Profiles → Connect Accounts
- `GET /api/v1/websites/{website_id}/social-accounts/available` — List centralized publishing accounts (filterable by `platform_key` and `search`), pre-marked with `is_assigned_to_current_website` and `assigned_websites` (accounts used by other websites remain selectable).
- `GET /api/v1/websites/{website_id}/social-accounts` — List only the social publishing accounts assigned to `website_id`.
- `PUT /api/v1/websites/{website_id}/social-accounts` — Bulk-save selected `publishing_account_ids` for `website_id` (no OAuth login; flags unpublished posts on removed assignments as `needs_review`).
- `PATCH /api/v1/websites/{website_id}/social-accounts/{assignment_id}` — Update `website_instructions` or `is_active` for this website's assignment.
- `DELETE /api/v1/websites/{website_id}/social-accounts/{assignment_id}` — Detach ONLY this website's assignment while preserving OAuth, other websites, and historical publication records.
