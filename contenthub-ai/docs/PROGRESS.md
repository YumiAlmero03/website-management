# ContentHub AI — Development Progress Tracker

## Current Phase
- **Active Phase:** Phase 6.1 — Medium Management, Content Sources, Docker LocalAI & Centralized Web Fetch
- **Status:** Docker LocalAI integration and centralized Web Fetch implemented and locally verified; production aaPanel deployment remains pending administrator setup.
- **Last Updated:** 2026-12-29
- **Phase 3 Formal QA Audit:** **PASS** — see [docs/PHASE_3_VERIFICATION.md](./PHASE_3_VERIFICATION.md) (verified live Gemini `gemini-3.5-flash-lite`, live LocalAI `:8081` reasoning-model keyword refinement fix + offline fallback, isolated MySQL `8.0.45` E2E cache/draft/Resource Guardian flow, `86` backend tests + `22` Vitest tests + authenticated headless Chrome walkthrough).

## Completed Tasks
### Planned publishing on approval (2026-12-29)

- Approving a finished social draft with a planned time saves the schedule and pins the approved revision. API profiles get a publishing job and manual profiles get a reminder. Subsequent edits cancel pending work and keep the planned date available for reapproval. Topic approval still controls draft generation.
- Medium Blogs queue the approved revision on the assigned, enabled editorial account. Weekly website blogs and dated Blog Planner articles use the website's selected, verified CMS profile. A CMS profile created without a medium stays website-scoped. Existing assignments are unchanged. Undated drafts and manual publishing retain separate controls.
- The dedicated publishing worker checks all three MySQL queues every poll. Due tasks respect the matching automation rule, emergency pause, retry delays, posting limits and revision checks. Individual overdue approvals can publish on the next eligible poll. No new schema migration is needed for this feature.
- Telegraph setup now distinguishes account creation from connection testing. MySQL schema and account problems have specific messages. API database logs record the route template, exception type and numeric error code without database values. The existing duplicate-name and account recovery tests passed.
- Verified the production Nuxt build locally with a signed-in Chrome session and an in-memory sample draft. Approval moved the post to Scheduled at its saved time. API health, unauthenticated access protection and the login page passed. The separate notification and task counters returned 503 without MySQL. A simulated Facebook worker test confirmed one send across two executions. No live account, post or deployment was used.
- Ruff, 615 backend tests, 111 frontend tests, Nuxt type checking and the production build passed. The isolated MySQL URL was unset, so 33 integration tests skipped. Alembic reports one head at `20261226_0043` and generated SQL for that revision. Full offline SQL generation still stops at the existing database read in `20261127_0003`.

### Facebook Pages in multiple business portfolios (2026-12-26)

- In **Connected Accounts → Connect OAuth**, **Include business portfolios** requests the optional `business_management` permission. Existing connections need a new Facebook authorization to grant it. The picker merges direct Pages with Pages owned by or shared with each authorized portfolio, follows pagination, and lists each Page ID once. Portfolio names, search and filtering help identify the Page. A warning indicates incomplete results.
- **Refresh Pages** uses the encrypted OAuth user token and keeps the current publishing destination. Selecting a Page requires a fresh Page token. Missing access leaves the previous target intact. The existing connection JSON stores Page details and portfolio labels. Tokens stay out of picker responses. No schema change is required.
- Ruff, 586 backend tests, 106 frontend tests, Nuxt type checking and the production build passed. The local Chrome walkthrough used simulated Graph responses to verify both portfolios, shared Pages, refresh, target selection, the OAuth checkbox and the mobile layout. No live Meta authorization, publication or deployment occurred.
- The 33 live MySQL tests skipped without an isolated database URL. The separate sidebar task count returned 503 in the in-memory walkthrough. The current migration produced offline SQL successfully. Full offline migration history still stops at the database query in `20261127_0003`.

### AI configuration by function (2026-12-26)

- In **AI Management → AI Functions**, search 25 functions grouped by website and content, blog planning, editorial planning, articles, social media and images. Choose a saved configuration for each function, then use **Save changes**. **Automatic** restores the existing selection rules. Choices apply to all websites.
- The API and workers share the function catalog. The existing application settings table stores the configuration IDs, so no migration is required. One-time provider choices take precedence. Queued article and social jobs keep their chosen provider ID. An unavailable assignment is flagged and a configuration must be unassigned before deletion.
- Research and planning support OpenRouter and LocalAI. Knowledge profiles, article writing and social captions also support Gemini. Social images, Blog Planner illustrations and Medium images each have a separate Gemini selection. The dropdown shows the effective image model. Changing services requires clearing or replacing an existing stored key. Weekly keyword audits record the provider for each new AI-prepared candidate.
- Ruff, 583 backend tests, 104 frontend tests, Nuxt type checking and the production build passed. In a local Chrome walkthrough with sample configurations, admin access controls, all 25 selectors, filtered batch saves, reload, independent image settings, Discard, Automatic, switching services and mobile width passed. Provider responses were simulated. No live AI calls or production changes were made.
- The 33 live MySQL tests skipped because no isolated test database URL was configured. In the in-memory walkthrough, the separate sidebar request to `/api/v1/tasks/stats` returned 503 without a database. All authenticated AI Management requests succeeded. Offline SQL generation passed for the current migration from `20261222_0039` to `20261222_0040`. The existing query in migration `20261127_0003` still blocks offline generation of the entire migration history.

### Social post review in Editorial Planner (2026-12-23)

- The weekly worker prepares a social topic for review. **Approve & generate** and **Approve Weekly Plan** queue generation for the reviewed sources. If a source changes, the planner asks for a new review. **Clear Plan** preserves approved social topics, their drafts and approved posts.
- Random posts use the configured image generator. Backlink posts use the reviewed URL and the page's saved or extracted featured image. When an image is unavailable, the caption remains available with a warning. Open the planner card to see the draft and choose **Approve post** before scheduling. Existing drafts open without regeneration.
- Migration `20261222_0040` adds the proposal and generation approval time to weekly reservations. Apply it after `20261222_0039` before starting the updated API and worker. Upgrade and downgrade SQL for the new revision passed. Generating the full offline history still stops at a database query in migration `20261127_0003`.
- Ruff, Nuxt type checking, the production build, 574 backend tests and 100 frontend tests passed. The 33 live MySQL tests skipped because no isolated test database URL was configured. A local FastAPI and Nuxt browser check with sample posts covered access control, single and weekly approval, live preview, final approval and Clear Plan protection. Worker tests simulated provider and image responses. No live generation or publication occurred.

### Social Media hashtags and account privacy (2026-12-22)

- New and regenerated drafts filter email hashtags from generated fields and configured defaults. The filter also recognizes compact tags derived from known account addresses. Social previews use the website name or a neutral label when the profile name contains an address. Existing drafts and publication history stay unchanged.
- The generation workers read the public [Mastodon trending tags](https://docs.joinmastodon.org/methods/trends/) and [Google Trends regional searches](https://support.google.com/trends/answer/3076011?hl=en-SG) through the existing safe HTTP client. They cache public results for 15 minutes and match terms locally against each post. Only a country code goes to Google, defaulting to PH when no target country is set. Search trends do not establish popularity on a specific social platform.
- A draft can include up to two matching trends alongside permitted model or default tags. Missing feeds leave those other tags available. Tag selection respects website restrictions, profile preferences and character limits. Weekly captions now accept optional tags per post, and random drafts use the writer's existing editorial service when checking image settings.
- A live read returned 20 public tags and 10 PH search terms. A local browser check verified authentication and the preview with an email-based profile. Ruff, Nuxt type checking, the production build, 99 frontend tests and 565 backend tests passed. The 33 MySQL tests skipped without an isolated test URL. Offline Alembic still stops at the existing database query in migration 0003. This change requires no schema update.

### Pending blog topics and approved weekly plans (2026-12-22)

- **Website Blogs** and **Medium Blogs** list pending topics across websites, with a separate **All articles** view. The admin API loads one summary per topic, filters by destination before pagination and fetches the full draft only when opened. The editor uses the article's website for profiles, keywords and changes.
- **Clear Plan** excludes approved topics and rechecks approval under a row lock before removing anything linked to the topic. Individual removal and the social and manual workflows are unchanged.
- Ruff, Nuxt type checking, the production build and 98 frontend tests passed. Local FastAPI and Nuxt checks verified health and access control. A browser run with fixtures reached topic 101, opened drafts from a different website, created an article under its owner and confirmed that Clear Plan stays disabled for an approved topic with a draft needing review.
- The backend suite passed 557 tests and skipped 33 MySQL tests. No isolated test URL was configured and the local test schema denied access. Offline Alembic generation stopped at the existing database query in migration 0003. These blog changes require no schema migration.

### Social weekly plans by website and account (2026-12-18)

- **Editorial Planner** reserves gaps per website, medium, social account, type and Manila date. It sends small batches to the shared MySQL worker and restores progress on reload. The calendar supports retrying one unfinished post. Editorial preparation runs in the worker and Manual limits are unchanged.
- Migration `20261218_0038` adds weekly plan records and links reservations to their generation jobs, evidence and drafts. Configured profiles can receive drafts. External publication requires a verified connection and the exact approved revision.
- Python checks capacity, URLs, content IDs, dates and duplicate captions. LocalAI checks backlink relevance and helps refresh shared source records. Gemini can write several final captions in one request. `WEEKLY_SOCIAL_BATCH_SIZE` defaults to five and model limits can reduce the request size.
- Backend suite passed 530 tests with 33 database-dependent skips. A separate MySQL 8.4 run passed all eight weekly planner tests with simulated model responses. The two-site test reserved 42 backlink and 28 random slots, a repeat added zero, and a third account added 35. Tests also covered existing approved work, shared page limits, partial retries, cached research, expired leases and publication safeguards. Frontend type checking, 93 tests, the Nuxt build, Ruff and Git whitespace checks passed.
- The development Docker stack uses the new migration. A read-only capacity check for December 21–27 returned 35 slots for each of two configured Facebook pages. No live weekly generation or publication was requested during verification.

To verify manually, open **Editorial Planner**, select an empty future week and **All websites**, then choose **Generate Weekly Plan**. Check the Social totals, reload the page and repeat generation. Existing slots should retain their IDs and content. Review one draft, and retry one waiting slot after its evidence becomes available. See [Medium management](MEDIUM_MANAGEMENT.md) and [Automation Engine](AUTOMATION_ENGINE.md).

### Docker CPU inference and keyword generation (2026-12-18)

- LocalAI generation uses the saved provider timeout or the configured environment fallback. Streaming chat completions keep the connection alive while data arrives. The client checks completion, captures token usage, and rejects interrupted streams.
- Structured schedule and listing selection sends common fields once and requests integer indices. Python maps selections to the original records and validates them.
- With managed schedules enabled, **Generate 10 Keywords** queues a single job in the existing worker. The page follows that job. Batch size accounts for the number of categories and a transient model outage stops further category calls.
- Planned keyword generation requests short lists of phrases from LocalAI. Python checks each normalized phrase against the website's current Keyword Bank, target keywords, planned keywords and this batch. It rechecks after each model call, rotates categories and requests replacements until the target is met. After 6–12 consecutive rounds without progress, it returns any new phrases with a warning. The provider receives no bank or rejection list for these requests.
- Category discovery keeps rejected categories out of the prompt and still protects existing rows in Python. A response can now reference all 30 source candidates. Both previously rejected category responses passed validation. A read-only Docker test with Qwen3 4B produced 10 distinct keywords in 28.5 seconds, with no matches in the existing bank. A separate schedule extraction completed in 132.5 seconds.
- Updated the [Docker guide](LOCALAI_DOCKER_SETUP.md) and [troubleshooting steps](LOCALAI_TROUBLESHOOTING.md). The installer preserves registered models, supports Qwen3 4B and Qwen2.5 3B, and checks JSON inference. Native aaPanel setup uses a loopback endpoint for a Docker-hosted model.

### Docker LocalAI Integration & Centralized Web Fetch (2026-12-16)

- Integrated pinned `localai/localai:v3.12.1` CPU service (with optional `docker-compose.localai-gpu.yml` overlay) into `contenthub-ai/docker-compose.yml` using internal Docker endpoint `http://localai:8080/v1`, API key auth, `/readyz` healthcheck, localhost-only admin binding (`127.0.0.1:8081:8080`), conservative limits (4 CPUs / 8 GB RAM / 4 threads / 8192 context / 1 concurrent job), persistent named volumes (`localai_models`, `localai_backends`, `localai_data`), and idempotent `deploy/docker/install-localai-model.sh` (`qwen2.5-3b-instruct` Q4_K_M).
- Implemented centralized SSRF-safe `WebFetchService` (`backend/app/services/web_fetch_service.py`) reusing `SafeHttpFetcher`, `RobotsPolicyChecker`, `PlaywrightFallbackAdapter`, `HealthService` Resource Guardian, and `resource_slot`; supports HTTPX-first + Playwright fallback, clean Markdown/tables/headings/links/JSON-LD/schedule extraction, bounded `web_fetch` tool calling + Python-managed retrieval, zero Gemini token consumption, Prompt Logs audit capture (`web_fetch_analysis`), and full error classification.
- Integrated Web Fetch settings/diagnostics across `ContentSourceService`, `content_source_ai.py`, `BlogResearchService`, and **AI Management** (`/api/v1/ai/localai/health`, `/api/v1/ai/web-fetch/settings`, `/api/v1/ai/web-fetch/test`, plus **Test Model** and LocalAI health banner in `/ai-management`).
- Added `docs/LOCALAI_DOCKER_SETUP.md`, `docs/WEB_FETCH.md`, and `docs/LOCALAI_TROUBLESHOOTING.md`, updated `README.md`, `.env.example`, `docs/DEPLOYMENT.md`, `docs/ARCHITECTURE.md`, and `deploy.sh`.

### Centralized Automation and shared MySQL queue (2026-12-16)

- [Automation](AUTOMATION_ENGINE.md) now lists each schedule once. Each run
  reads the active website registry. The dispatcher orders tasks before sites
  and checks dependencies separately for each site. Shared sources and medium
  accounts use resource IDs. Site settings, approvals and credentials remain
  with the owning website.
- One ordinary worker and a dedicated publishing consumer share the durable
  queue. The queue and history show timing, progress, position and reasons.
  MySQL locks, leases, bounded retries and Resource Guardian protect execution.
- Migration `20261216_0037` retains previous rules, scheduled jobs and history.
  Conflicting schedules stay disabled for administrator review. Follow the
  [aaPanel upgrade instructions](AAPANEL_SCHEDULER_SETUP.md) and restart the
  matching services. No production database or live provider was used.
- Ruff, 48 focused backend tests, 89 frontend tests, Nuxt typecheck and build
  passed. An isolated MySQL upgrade checked matching and conflicting schedules,
  Google submission times and job retention. Three MySQL tests passed,
  covering ordering, new sites, failure isolation, concurrency, publication
  during a scan and resource deferral. Authenticated Nuxt and FastAPI smoke
  checks covered health, access control, CSRF, rendering and queue dispatch.
- The broader backend run had 466 passes, 32 skips and six failures in medium
  settings, social publishing mocks and LocalAI logging. Those failures also
  reproduced without the automation changes. A later web-fetch test run had
  five Resource Guardian deferrals and one missing fixture. The web-fetch
  settings route needed the existing bulk update API for FastAPI to start.
  Local tests used the Dockerfile's Google SDK fallback (2.8.0) because of
  the pinned Pydantic conflict. Offline SQL generation passed from revision
  0036. Generating from scratch stops at the older online query in 0003.

### Phase 1 — Project Foundation
- Nuxt 4 + TypeScript + Tailwind CSS v4 + Nuxt UI v4 + Pinia + Lucide Icons, FastAPI + SQLAlchemy 2 + PyMySQL + Alembic (`20261126_0001`), Argon2id auth, SHA-256 sessions, CSRF, login rate limit, Fernet encryption, redaction, `check-db` & `init-admin` CLI, Dashboard/Health/Logs/Settings pages.

### Phase 2 & Phase 2.1 — Website-Centric Monitoring, Discovery & Universal Content Library
- **JavaScript page extraction (2026-12-14)** uses sandboxed Chromium for pages
  that return an empty HTML shell. Full Scan refreshes discovery endpoints and
  updates existing rows from the rendered title and main content. All 15
  affected Jade URLs rendered successfully with 12 titles and 13 content
  hashes. The site itself repeats the title across its blog archive and
  returns the same empty listing on three archive pages. Ruff passed, pytest
  reported 346 passed and 28 MySQL tests skipped, and Nuxt typecheck, build,
  and all 60 frontend tests passed.
- **Merged Brand into Website Management (`20261127_0003`):** Website-owned brand profile, custom `website_categories`, isolated per-source conditional ETag/Last-Modified discovery caching, two-phase resumable scanning, deterministic URL classification + manual overrides, and 7-tab Universal Content Library (`/content-library`).
- **Website workspace performance and Keyword Bank:** The overview loads independently from tab data, scan polling requests history, and content totals use SQL aggregates. The content list reuses keyword matches per website. The Keyword Bank combines manual and content keywords with search and paginated pills. Bygame's local 25-item content benchmark fell from about 15 seconds to under one second.
- **Scan History diagnostics (2026-12-12)** added View Logs for scan errors, failed discovery sources, and per-URL diagnostics. Discovery errors raised before URL extraction now preserve source details. Ruff, Nuxt typecheck, and the production build passed. Backend tests reported 328 passed and 28 live MySQL tests skipped. All 60 frontend tests passed. A browser check with fixtures covered the log panel and older scans with missing details. The rebuilt local Docker stack passed sign-in, API health, and scan diagnostics access checks.
- **Automatic sitemap discovery (2026-12-12)** skips guessed sitemap URLs that return malformed XML or another format. The Full Scan regression verified discovery and extraction through an alternate valid sitemap. A live discovery check skipped the HTML response at `/sitemap.xml` and found two other sitemaps after rebuilding the local Docker backend. Ruff passed and pytest reported 329 passed with 28 live MySQL tests skipped.

### Phase 3 — Gemini AI Engine, Social Profiles & SEO Content Approval
- **Incremental Schema & Seeds (`20261127_0004` + `20261127_0005`):**
  - `20261127_0004`: Added 12 InnoDB `utf8mb4` tables (`platforms`, `social_profiles`, `ai_providers`, `website_knowledge_profiles`, `website_knowledge_profile_revisions`, `prompt_templates`, `prompt_template_revisions`, `ai_response_cache`, `ai_generation_jobs`, `ai_generation_logs`, `social_posts`, `social_post_revisions`), seeded 8 default platforms & 9 baseline prompt templates, and added `auto_generate_require_published_at` and `auto_generate_context_mode` to `websites`.
  - `20261127_0005`: Added 4 InnoDB `utf8mb4` tables (`content_keywords`, `content_keyword_revisions`, `content_approvals`, `content_approval_history`) powering content review status (`awaiting_extraction`, `pending_review`, `needs_rereview`, `approved`, `rejected`), SEO keyword mapping, cannibalization checks, and single/bulk approval gating before AI auto-generation.
- **Website-Owned Social Profiles:** Multiple profiles per platform per website, manual vs API modes (`auto_publish_enabled` locked `false`), and per-platform Fernet-encrypted credentials masked in API responses (`Cache-Control: no-store`).
- **Gemini Provider & Quota Manager (`google-genai==3.6.1`):** Official Interactions API structured JSON generation, `client.models.list()` + `count_tokens()`, Flash/Flash-Lite preference sorting, Free-First daily request/token & RPM limits, and zero silent paid fallback or API key rotation.
- **Knowledge Profiles, Sandboxed Prompts & Caching:** Prioritized compact knowledge synthesis preserving admin overrides, versioned Jinja2 `SandboxedEnvironment` prompt templates with whitelist & offline zero-token preview, and website-scoped SHA-256 `ai_response_cache` storing only schema-validated responses (including `keyword_mapping_fingerprint`).
- **SEO Keyword Mapping & Content Approval (`/content-approval`):** Python-first focus/secondary/anchor/image-alt extraction, optional admin-triggered LocalAI secondary-keyword refinement using only the canonical page link plus the main keyword to exclude, Python deduplication/filtering of that main keyword, always-open inline `<textarea>` boxes and `game_page` classification editing right inside queue rows (plus modal/inspector editors), RapidFuzz focus cannibalization warnings, reusable `KeywordReuseService`, and scan-change re-review preserving locked approved keywords.
- **Automatic Destination Draft Generation & Background Queue:** Content Library **Generate Content** modal with automatic website destination lookup (zero platform checkboxes, friendly empty-profile guard), batched generation, transactional `FOR UPDATE` MySQL job claiming, retry/backoff/stale recovery, Resource Guardian deferral, `run-ai-job` / `run-pending-ai-jobs` CLI commands, and auto-generation strictly gated on approved post-baseline `blog_post` items.
- **Draft Review Queue & AI Console (`/social-media`, `/ai-management`, 7-Tab `/websites/[id]`):** Complete draft editing, approve/reject/archive/regenerate workflows, version history comparison modal, copy content & download media, plus 6-tab AI Management dashboard and CSV audit exports.

## Phase 5 — Editorial Planner & SEO Content Engine
- Added migration `20261128_0012` and SQLAlchemy models/repositories for editorial settings, Search Console metrics/cache, keyword opportunities, plans/topics, articles/revisions/sources/internal links, and publication records.
- Added protected Search Console analytics, deterministic keyword research, cannibalization and content-gap analysis, Google Trends RSS, editorial settings, plans/topics/articles, validation, sources, links, revisions, and publication APIs.
- Reused the verified per-website Search Console account and read-only OAuth flow; requests are bounded to 5,000 rows, cached, and throttled per website. Opportunity scores are application-generated, not Google metrics.
- Added website-scoped editorial controls, weekly/monthly plans, Tiptap editing, SEO checks, revision history, source/link workflows, and Markdown/HTML/JSON exports.
- Added queued Gemini article generation using the existing AI jobs, quota/cache/logging/Resource Guardian, retries, cancellation, and edit-snapshot protection. Generated articles remain drafts.
- Added encrypted WordPress/Blogger profiles, connection tests, approval-gated publishing jobs, duplicate prevention, retry handling, and actual permalink capture. CMS tests use mocks only; Hashnode remains disabled pending official API verification.
- Preserved Phase 4.1 and existing website/content/social/indexing records. Development MySQL was already at `20261128_0012`; no migration was applied by this work.

### Remaining Phase 5 Work
- Complete richer semantic keyword grouping/classification and remaining planner/calendar workflows against the approved Phase 5 criteria.
- Complete authenticated browser verification when an administrator can provide an authorized session; the local browser currently reaches the login page and no administrator credentials were supplied.
- Credentialed live Search Console, Gemini, WordPress, or Blogger checks remain administrator-dependent. No live publication was made; CMS adapter behavior is tested with mocks.
- Complete administrator manual QA and review Hashnode support after the deferred backlog is reopened.

## Known Bugs / Limitations
- **Phase 7 migration follow-up:** Historical offline Alembic SQL generation for migration `20261127_0003` can fail in an offline/no-MySQL environment; live upgrade/downgrade/re-upgrade verification remains the authoritative check and this limitation is tracked for Phase 7 hardening. Migration `20261128_0008` is included in the current live Alembic head chain.
- Scan discovery keeps new URLs in scan items until extraction; Cloudflare email-protection links and HTTP redirects are recorded as ignored rather than added to the normal Content Library. Existing entries are excluded when encountered again. Scanner regression tests: 31 passed; frontend typecheck passed. Live MySQL tests were blocked by sandbox network permissions.
- None in verified offline/mocked and live MySQL test coverage. Live Gemini connectivity was exercised against `generativelanguage.googleapis.com` where the workspace's placeholder `GEMINI_API_KEY` returned `400 INVALID_ARGUMENT (API_KEY_INVALID)` as handled cleanly by our error mapper; live Gemini text/draft generation outputs were verified using `FakeGeminiProviderClient` until a valid Gemini key is configured.

## Architectural Decisions
1. **Interactions API + Strict Validation Before Caching (`generation_service.py`):** Structured JSON output is schema-validated against website-owned `social_profile_id` values *before* writing into `ai_response_cache`, guaranteeing malformed or cross-website outputs are never cached.
2. **Self-Contained Destination Spec Header (`generation_service.py`):** Even single-platform prompt overrides automatically receive structured `social_profile_id=<id> | platform=<key>` destination specs so structured batch parsing stays deterministic.
3. **Approval Gate & Keyword Fingerprint Isolation (`content_approval_service.py`, `generation_service.py`):** Automatic social generation only enqueues after administrator content & keyword approval (`is_historical_baseline=false`, `blog_post`, first trigger), while `keyword_mapping_fingerprint` invalidates stale cached prompts when approved keywords change.
4. **Free-First Safeguard:** `allow_paid_fallback` is permanently `false` at both API validation and quota enforcement layers; exhausted quotas defer background jobs safely to MySQL rather than switching tiers or rotating keys.

## Testing & Verification Results (2026-11-27)
- **Backend Typecheck / Lint / Test Suite:** `.venv/bin/ruff check .` passed (`All checks passed!`, 0 errors); `.venv/bin/pytest -q` passed (**66 passed**, 3 warnings in 21.85s) — covers Phase 1–2.1 regressions including `/game/*` & `/games/*` `game_page` classifier rules, all 35 Phase 3 AI/Social scenarios (`tests/test_phase3_ai.py`), SEO Keyword Suggestion & Content Approval + `game_page` workflows (`tests/test_phase3_keywords_approvals.py`), and live MySQL `8.0.45` Phase 3 migrations/CRUD (`tests/test_phase3_mysql_live.py` on isolated `contenthub_ai_test`).
- **Frontend Typecheck (`cd frontend && npm run typecheck`):** Passed (`Type check passed in 3657ms.`, 0 TypeScript errors).
- **Frontend Unit Tests (`cd frontend && npx vitest run`):** Passed (**6 test files, 15 tests** — `approval-ui`, `phase3`, `navigation`, `format`, `ui-store`, `auth-store`).
- **Frontend Production Build (`cd frontend && npm run build`):** Passed (`✨ Build complete!` in 8.6s).
- **Isolated Runtime SSR & Nitro Proxy Check (`:8108` FastAPI + `:3108` Built Nuxt -> `contenthub_ai_test`):** Verified login + CSRF, SSR `GET /content-approval` (`200`), `PATCH /api/v1/content-approvals/{id}/keywords` + `POST .../approve` for `game_page`, `GET /api/v1/contents/stats` (`game_page_count`), and `GET /api/v1/contents?tab=game_pages`.

### Phase 5 Validation Evidence (2026-12-01)
- See [PHASE_5_VERIFICATION.md](./PHASE_5_VERIFICATION.md). Phase 5 was explicitly partial at that checkpoint. Phase 6 is now separately authorized.
- Backend Ruff and full pytest passed (**127 passed**, 3 dependency/deprecation warnings); frontend typecheck passed, Vitest passed (**8 files, 25 tests**), and the Nuxt production build succeeded.
- The database was already at `20261128_0012`; no migration was applied. Earlier read-only counts: 1 website, 1,037 contents, 1,036 keyword mappings, 1,036 approvals, 2 social profiles, 3 social posts, and no Phase 5 plans/topics/articles.
- The `0012` downgrade fix passed isolated MySQL tests. Browser navigation redirected to `/login`; no administrator credentials were supplied, so authenticated feature tests remain blocked. No live API checks or real publishing were performed.

### Phase 4 — Social Media Publishing, OAuth Connections & Calendar Scheduling
- **Migration & MySQL Schema (`20261128_0008` — Live MySQL 8.0.45 Verified):** Added `social_profile_connections`, `oauth_state_sessions`, `social_post_media`, `publishing_schedules`, `publishing_jobs`, `publishing_logs`, and `publication_records` (`InnoDB`, `utf8mb4`), plus publishing preference, eligibility, timezone, UTM, alternative caption, and status columns on `social_profiles` and `social_posts`.
- **Official Publishing Adapters & Manual Workflow:** Implemented Priority 1 (`facebook` Meta Graph `v27.0`, `instagram` Graph `v27.0`, `google_business_profile` `v1`/`v4`, manual fallback) and Priority 2/3 (`threads`, `linkedin` `/rest/posts`, `pinterest` `v5`, `twitter` `v2` with explicit pay-per-use opt-in `allow_paid_publishing=false` default) behind `TrustedPublisherHttpClient` (HTTPS host allowlist).
- **Preflight, Media Normalization & Durable Queue:** Implemented 11-point preflight verification (enforcing independent content, keyword, and draft revision approvals), material-edit approval invalidation + schedule cancellation, Pillow image resizing/conversion preserving original `media_assets` + 24-hour tokenized `/api/v1/public-media/{token}`, `SELECT ... FOR UPDATE` job claiming, ambiguous timeout `verification_required` reconciliation, permanent `publication_records` snapshots (`ON DELETE SET NULL`), CSV export, and CLI/cron workers (`run-publish-job`, `run-due-publishes`).
- **Frontend Phase 4 Views (`frontend/`):** Implemented Connected Accounts (`/connected-accounts`), Publishing Calendar (`/publishing-calendar` via FullCalendar Standard `@fullcalendar/*@6.1.22` + `luxon`), full Phase 4 Social Publishing Hub (`/social-media` with 9 views, Edit/UTM/Media picker, Gemini Imagen Generate Image action, Preflight Publish Confirm, Schedule/Cancel, Manual Checklist + Mark Published, Logs, Reconcile, and Publication History + CSV Export), updated `WebsiteSocialProfilesTab.vue`, and updated Dashboard KPIs (`phase4_metrics`).
- **Profile Test Post and credential guides:** Social Profiles and Connected Accounts can create an unpublished test draft for the selected profile and open it in the existing editor. Profile-specific guides show official credential instructions and the callback URI. Verified the draft endpoint's CSRF, revision, and approval behavior in the backend suite (83 passed excluding live MySQL tests). Frontend typecheck, 22 Vitest tests, and production build passed.
- **Prompt Logs:** Added the audit-style `/prompt-logs` page with Gemini and LocalAI model identity, task and status filters, estimated and provider-reported tokens, latency, cache indicators, and an on-demand view of the redacted prompt and result. Migration `20261128_0009` adds encrypted exchange storage. Older entries retain their metadata. Verified 84 backend tests excluding live MySQL tests, 22 frontend tests, typecheck and build, protected runtime routes, and a rolled-back encrypted write/read in local MySQL.

### Phase 4 Validation Evidence (Latest Run)
- **Backend Lint & Checks:** `.venv/bin/ruff check .` passed (`All checks passed!`), `alembic current` confirmed `20261128_0011 (head)`, and the encrypted service-account column exists in development MySQL.
- **Backend Automated Tests (`cd backend && .venv/bin/pytest -q`):** **106 passed** (`3` dependency deprecation/optional-dependency warnings, 0 failed). Publishing and connection tests use `httpx.MockTransport`; Imagen responses are mocked for image generation tests; indexing credential/token and account/property tests use generated test keys and mocked responses; no live Google requests, image-generation requests, or social posts were made.
- **Frontend Verification (`cd frontend`):** `npm run typecheck` passed (`0` errors), `npx vitest run` passed (**7 test files, 22 tests** — including `tests/phase4.test.ts`), and `npm run build` completed cleanly.
- **LocalAI Host Configuration:** The verified endpoint is `http://127.0.0.1:8081/v1` using `qwen3.5-4b-claude-4.6-opus-reasoning-distilled` (lightweight 4B). The reasoning-channel compatibility fix accepts `message.reasoning`/`reasoning_content` JSON and normalizes `primary_focus_keyphrase`; unavailable LocalAI cleanly falls back to Python keyword output. All code defaults now use port `8081`.
- **Database Preservation:** Development MySQL is at `20261128_0011 (head)`; migrations `20261128_0008` through `20261128_0010` remain applied in the live chain. Migration `20261128_0011` adds only a nullable encrypted credential column. Phase 4 record counts were preserved at verification: 1 website, 1037 website contents, 1036 content keywords, 1036 content approvals, 2 social profiles, and 0 created publishing jobs/logs/publication records.
- **Phase 4.1 One-Click Indexing:** Migration `20261128_0010` adds persistent indexing jobs/history, Google Index status fields, authorized Search Console property configuration, and published-post backlink state. The sole Run Indexing control and job states are in the selected website's Settings; the Content Library retains the status filter and Google Index column. No separate page, URL input, or selection checkboxes are used.
- **Indexing Startup Repair:** Reproduced MySQL syntax error from `NULLS LAST/FIRST` in the URL eligibility query and a worker call to nonexistent `HealthService.check_resources()`. The query now uses MySQL-native NULL ordering, and the worker uses `get_system_resources()`. Detached worker output is logged to `indexing-worker.log`; spawn failures mark the job failed and restore content statuses. The fixed eligibility query succeeds read-only against development MySQL.
- **Indexing Configuration Prerequisite:** Development website #1 (`bygame.ph`) now has the supplied Search Console property `https://bygame.ph/`; its verification timestamp remains unset. Indexing cannot start until an administrator explicitly tests account access.
- **Website Index Checker Settings:** Website Settings → “Google Index Checker — Articles & Posts” accepts the Search Console property and a `.json` service-account key. The key is validated and Fernet-encrypted at rest, can be removed or replaced, and is never returned by the API. A CSRF-protected Test Account action uses read-only `webmasters.readonly` OAuth and Search Console `sites.list`, verifies exact property access, and records the verification time. Changing the property or key clears that verification.
- **Indexing Account Test Safety:** The test only lists Search Console properties; it does not inspect URLs, submit indexing requests, or start a job. Tests mock OAuth and Google responses. No live Google API call was made by this verification.
- **Isolated Runtime Smoke Test:** Booted FastAPI (`127.0.0.1:18100`) and built Nitro SSR server (`127.0.0.1:13100`); confirmed `/api/v1/health` HTTP `200`, protected `/api/v1/platforms` HTTP `401`, `/login` SSR HTTP `200`, and auth-redirect HTTP `302` on `/`, `/connected-accounts`, `/publishing-calendar`, and `/social-media`.

### 2026-12-02 · Cron and scheduler monitoring

- Added the admin-only Cron & Scheduler page, the FastAPI indexing scheduler
  heartbeat, and persistent run history for scan, AI, publishing, and daily
  indexing commands. Run details contain status summaries without raw logs.
- Verified the local macOS cron daemon is running and the workspace's daily
  indexing cron entry is scheduled at 11:00 AM. Its December 2 log shows 10 URLs
  processed with zero failures. Production aaPanel cron remains unverified.
- Ruff, 12 targeted backend tests, Nuxt type checking, 25 frontend tests, and the
  production build passed. Local smoke checks returned HTTP 200 for API liveness,
  HTTP 401 for anonymous cron API access, and a login redirect for the Cron page.
- The full backend suite reported 123 passed and six failures across live MySQL,
  indexing, and activity-log tests. Offline Alembic generation stopped at the
  existing Phase 2.1 migration's data query. Cron monitoring adds no migration.

### 2026-12-02 · Daily URL inspection backlog

- The daily inspection worker shares a 200-URL budget across active websites.
  It prioritizes previously uninspected URLs, counts existing inspection history
  toward the app-local daily budget, and resumes deferred jobs at their saved
  checkpoint.
- Found 996 non-excluded uninspected URLs on Google-verified active sites in the
  local database and started the first catch-up batch. An excluded URL was
  outside the run. This uses Search Console URL Inspection.
- Ruff and 23 targeted backend tests passed, including shared daily budget and
  deferral checks.

### 2026-12-02 · Indexed filter URL attribution

- The Content Library links to the row URL and Search Console inspects that same
  URL. Distinct pages sharing a declared canonical each receive their own check.
- The local database had four blog posts with the homepage's Indexed result.
  Reset stale statuses backed by a different inspected URL and preserved the
  history. The valid homepage result remained Indexed. The daily worker also
  performs this repair so stale results from older workers are picked up.

### 2026-12-02 · Website indexing visibility

- Added the Website Overview count of all non-excluded Google-indexed URLs and
  linked it to the site's Indexed filter in the Content Library. Website Content
  now displays the actual inspected URL and Google's saved status on each row.
- Verified the local Overview and Content Library agree on 49 indexed URLs.
  The Blog Indexes tab returns one URL with Google's “Submitted and indexed”
  result. Ruff, 32 targeted backend tests, 25 frontend tests, Nuxt type checking,
  and the production build passed.

### 2026-12-02 · Phase 5 manual QA remediation

- Fixed article selection and rich-text persistence, revision-safe autosave,
  background Gemini job tracking, manual topic creation and approval, brief
  generation, editorial preferences, independent SEO research, editorial plans,
  and social permalink and backlink visibility.
- Authenticated Chrome exercised the workflow on two isolated MySQL websites.
  A fresh Gemini draft completed using `gemini-3.5-flash-lite` and recorded
  measured usage. Article edits and SEO metadata survived refresh, and HTML and
  Markdown exports contained the saved content.
- Verified live Search Console with the existing authorized connection in
  read-only mode. WordPress, Blogger, Facebook, and backlink integration checks
  used mocked responses. Hashnode's API mutations require a Pro publication and
  remain outside the free-only stack.
- Ruff, 152 non-MySQL backend tests, four isolated MySQL tests, 28 Vitest tests,
  typecheck, and the production build passed. The isolated schema was upgraded
  online to `20261128_0012`. See the ten-item evidence matrix in
  [PHASE_5_VERIFICATION.md](./PHASE_5_VERIFICATION.md) and retest steps in
  [PHASE_5_MANUAL_QA.md](./PHASE_5_MANUAL_QA.md). Administrator acceptance remains open.

### 2026-12-02 · Phase 6 Automation Engine

- Added per-website rules, the MySQL job queue, aaPanel dispatcher, private
  Supervisor worker, Resource Guardian deferrals, worker recovery, dry runs,
  emergency pause, and searchable execution history. New rules are disabled.
- Integrated the existing scanner, keyword and approval services, social draft
  generation, recorded URL rechecks, and database-backed daily activity. The
  earlier backlink, Search Console analytics, editorial, and scheduled
  publishing dependencies remain blocked pending administrator verification.
- Applied the additive `20261202_0013` migration on the isolated MySQL test
  schema and checked earlier record counts. Ruff, 169 non-MySQL backend tests,
  two isolated MySQL tests, 35 frontend tests, Nuxt type checking, the
  production build, and authenticated Chrome passed. See the [verification
  results](PHASE_6_VERIFICATION.md), [deferred issues](DEFERRED_ISSUES.md), and
  [aaPanel setup](AAPANEL_SCHEDULER_SETUP.md).
  Production deployment and administrator acceptance remain pending.

### 2026-12-03 · Phase 6.1 Mediums and Content Sources

- Linked existing Social profiles and Editorial publishing profiles to shared
  Medium accounts. Added Philippine posting limits, website allocations,
  reservations, and Manual posting tasks.
- Added Content Sources with reusable assignments, instructions, retrieval
  history, deduplicated items, and structured sports dates. PBA and NBA
  examples start disabled. Missing sports facts can be entered and verified by
  the administrator.
- Connected the registry to the Editorial Planner, Website Social Profiles,
  Social Media, and Automation. Added approval-gated Telegraph publishing and
  draft updates for WordPress and Blogger using the existing encrypted profile
  store. See the [verification report](PHASE_6_1_VERIFICATION.md).
- Verified the additive migrations through `20261203_0016` on the isolated
  MySQL schema. Ruff, 188 non-MySQL backend tests, seven isolated MySQL tests,
  43 frontend tests, type checking, a production build, and authenticated
  Chrome passed.
- On 2026-12-12, fixed a Medium editor crash caused by numeric posting-count input and stopped Enter in the count fields from submitting the form. Chrome verified that typing and pressing Enter keep the dialog open, the weekly total updates, and saving submits the new count. All 60 frontend tests, type checking, the production build, and the local Docker web smoke check passed.
- On 2026-12-15, repaired the WordPress.com OAuth callback for site-scoped
  grants. When the site index denies the grant, ContentHub checks access to
  editable posts with a read-only request. The selected site's identity must
  match the medium. If that request explicitly requires account-wide scope,
  Mediums shows a separate consent option. Ruff, 22 WordPress integration and
  publication tests, all 79 frontend tests, Nuxt typecheck, and the web build
  passed. The rebuilt local API and web served the fix on port 3100. A fresh
  WordPress.com consent is required to verify the connection with a live account.

### 2026-12-07 · Blog Planner internal links and single-pass generation

- Added title and keyword preflight, cached LocalAI link relevance, administrator replacement links, and required research for current and sports topics. Drafts and topics surface missing evidence in Articles and Keyword Research.
- Website articles now use one structured Gemini request after preflight. Python validates the complete Markdown response. Incomplete responses and writing rule violations go to Needs Review, where the administrator can edit or confirm Fix with AI.
- Added `20261207_0021` for generation selections, research provenance, and validation results. Applied it to the isolated MySQL test schema. Ruff, 244 non-MySQL backend tests, five selected MySQL regressions, 47 frontend tests, Nuxt type checking and build, and local smoke checks passed. See the [Blog Planner workflow](./BLOG_PLANNER.md) and [verification report](./PHASE_5_VERIFICATION.md#blog-planner-verification-december-7-2026).
- On 2026-12-12, reduced new website article drafts to two or three internal links, with the homepage first and unique anchor text. Added optional article word ranges to Editorial Mediums in migration `20261212_0026`. Generation validates the rendered word count when a range is set. Chrome fixture checks covered manual link selection and entering, saving, and clearing a Medium range. Ruff, 341 backend tests, all 60 frontend tests, type checking, and the frontend build passed. The backend suite skipped 28 live MySQL tests. Applied the migration and checked frontend, API health, and Medium API authorization in local Docker.

### 2026-12-15 · Weekly website blog generation

- Added a Monday–Sunday Blog Generation workspace with per-website posting
  targets, keyword and time reservations, five-link draft validation, and
  approval of exact article revisions. The existing editor handles review and
  revision, and Automation handles preparation and due CMS jobs. Automatic
  weekly drafting is disabled by default.
- Migration `20261214_0027` adds the settings, weeks, and reservation rows and
  extends Automation job parameters. An isolated MySQL test verified keyword
  scoping, cancellation, repeat planning, reapproval after edits, one
  confirmed mocked CMS publication, and Content Library synchronization.
- A browser smoke test with mocked API responses verified the weekly page,
  settings, approval controls, and editor preview. The isolated FastAPI
  smoke test verified authentication, CSRF, settings, and repeated queue
  requests. Ruff passed, the backend suite reported 380 passed and 31 MySQL
  tests skipped, and all 73 frontend tests, Nuxt typecheck, and the production
  build passed. The separate MySQL run exercised the weekly blog and
  Automation integration tests. [Blog Generation](BLOG_GENERATION.md)

### 2026-12-07 · Phase 6.2 Backlink Indexing Manager

- Added **Backlink Indexing** (`/backlink-indexing`), **Website → Backlink Bank** Tier 1/2/3 tracking (`backlink_records`), and **Settings → Indexing Integrations** supporting multi-host IndexNow verification/batching, multi-property Google Search Console reuse/service-account JSON/OAuth credentials, General Indexing Settings (`max_urls_per_run=10`), and five default-disabled Automation handlers (`backlink_detect`, `backlink_verify`, `backlink_indexnow`, `backlink_google_inspect`, `backlink_index_recheck`) with zero Gemini/LocalAI calls and preserved Content Library indexing.
- Added additive MySQL migration `20261207_0023`, verified upgrade/downgrade/upgrade on `contenthub_ai_test`, and upgraded local MySQL to `20261207_0023 (head)`.
- Ruff (`All checks passed!`), 276 backend tests (`pytest --ignore=tests/test_phase3_mysql_live.py --ignore=tests/test_phase4_mysql_live.py -q`, with mocked HTTP/Google/IndexNow providers), 52 Vitest tests (13 files), Nuxt `typecheck`, and `nuxt build` passed. Live credentialed Search Console, external IndexNow endpoints, and production aaPanel deployment remain open for administrator verification. See [Backlink Indexing Manager](./BACKLINK_INDEXING.md) and [verification report](./BACKLINK_INDEXING_VERIFICATION.md).

### 2026-12-09 · Global banned words and phrases

- Added an administrator-managed global MySQL list with search, single entry changes, and one-entry-per-line import. Blog Planner, Editorial, and Social use the same active list in their existing prompts and Python checks.
- Articles and social drafts show the phrase, section, and count. Primary keyword conflicts stop article generation before Gemini. Flagged drafts can be edited, and article corrections require explicit administrator authorization.
- Verified normalization, duplicate prevention, and persistent article and social violation details with rollback-protected fixtures on isolated MySQL. See [Blog Planner](./BLOG_PLANNER.md#banned-words-and-phrases) and [verification](./PHASE_5_VERIFICATION.md#banned-words-and-phrases-verification-december-9-2026).

### 2026-12-09 · Optional 2index backlink submission

- Added a default-off `TWO_INDEX_ENABLED` gate and environment-only API token. Indexing Integrations saves the external project ID and offers a read-only connection test.
- Added explicit 2index submissions for verified, indexable referring URLs through the existing backlink worker. A single-URL request gives each link its own receipt. Ambiguous receipts require reconciliation. The provider has its own status and history fields, backed by migration `20261209_0025`. See [2index setup](./BACKLINK_INDEXING.md#2index).
- Passed 295 non-MySQL backend tests, four isolated MySQL regressions, 58 frontend tests, Nuxt type checking and build, and local runtime smoke checks. See [2index verification](./BACKLINK_INDEXING_VERIFICATION.md#2index-verification-december-9-2026).

### 2026-12-09 · Full-scan Google index checks and daily submission eligibility

- Full Scan and Resume queue Search Console checks for extracted URLs on
  verified websites. New URLs and older results are checked within the daily
  quota. An inconclusive response stays out of the Not Indexed view.
- Daily URL submission requires a successful inspection of the exact URL
  confirming it is unindexed and eligible. A repeat submission requires newer
  inspection evidence. The separate sitemap option controls sitemap submission.
- The isolated MySQL regression verified refreshed statuses, same-day
  deduplication, and one eligible daily URL using mocked Google requests.
  Frontend tests, type checking, the production build, and Ruff on the changed
  Python files passed. The local smoke test verified login rendering, API
  health through Nuxt, and authentication on the indexing status route.

### 2026-12-10 · Exact primary-keyword cannibalization

- Content Approval, Content Library, and Keyword Research flag duplicate
  primary keywords across pages on a website. The comparison ignores case and
  extra whitespace.
- Regression tests cover the SG77 sports-betting phrase, both slot-game
  phrases, a repeated primary keyword, and Search Console evidence for the
  duplicate pages.
- Ruff, 327 non-MySQL tests, 60 frontend tests, type checking, the Nuxt
  build, and a local smoke test passed. The isolated migration check stopped
  at a duplicate `gsc_property_url` column in an older migration.

### 2026-12-15 · Blog Generation category-based LocalAI keyword research

- Added website-specific **Blog Categories** (`website_blog_categories`, migration
  `20261215_0035`) under **Websites → Settings & Brand Profile → Blog Generation**,
  supporting manual add/edit/remove/enable/disable plus automatic Website Scanner
  category discovery (Python 7-signal extraction from navigation, blog categories,
  archive pages, JSON-LD structured data, URL hierarchy, sitemaps, and page/game
  classifications + LocalAI classification and normalization into suggested
  categories pending admin approval). Rescanning preserves manual categories and
  never reintroduces rejected or disabled categories.
- Replaced Blog Generation keyword-reusing inventory with **category-based LocalAI
  keyword research** (`BlogKeywordResearchService` + `WeeklyBlogService`): random
  balanced category distribution with failover and bounded attempts, zero Gemini
  calls during keyword research, strict per-website unused keyword enforcement
  across all page/game/blog primary & secondary keywords, drafts, plans, reserved
  and published slots (NFKC/casefold/whitespace normalization, stemming, RapidFuzz,
  SEO title/H1/slug checks, and LocalAI semantic duplicate checks), transactional
  `SELECT ... FOR UPDATE` re-validation before reservation, incomplete content
  inventory warnings, and shortage reporting without reusing existing keywords.
- Updated **Blog Generation** (`/blog-generation`) with a **Category** filter,
  selected category column, incomplete inventory warning with scan link, detailed
  shortage reasons, and per-article & week-level **Keyword Research Audit** modals.
  See [Blog Generation](BLOG_GENERATION.md).



## 2026-12-26 — Centralized Social Media OAuth & Website Account Connections
- **Database & Migration (`20261226_0041`)**: Added `social_oauth_connections`, `social_oauth_state_sessions`, `social_businesses`, `social_publishing_accounts`, `social_account_authorizations`, and `website_social_account_assignments`, plus bridge columns on `social_profiles` and `medium_publication_reservations` and non-destructive legacy Facebook migration.
- **Backend Architecture**: Built reusable `app/services/social/` provider adapter layer (`FacebookSocialIntegrationAdapter` on Meta Graph API `v27.0` with paginated `/me`, `/me/accounts`, `/me/businesses`, `owned_pages`, `client_pages`, permission/task validation, and `SocialIntegrationService` with multi-OAuth failover and website connection sync). Exposed `/api/v1/social-integrations/*` and `/api/v1/websites/{id}/social-accounts*`.
- **Weekly Planning & Publishing**: Updated `WeeklyPlanning` to calculate posting limits once per unique publishing account and distribute backlink slots round-robin across assigned websites; wired `PublishingService.execute_job()` to resolve credentials via centralized multi-OAuth failover.
- **Frontend UI**: Added **Settings → Social Media Integrations** (`SocialMediaIntegrationsSettings.vue`), **Connect Accounts** modal (`ConnectSocialAccountsModal.vue`), and restructured **Websites → Social Profiles** (`WebsiteSocialProfilesTab.vue`) to remove website-specific Facebook OAuth forms while preserving Manual Mediums and Add Backlink.
- **Validation**: Ruff passed on all backend files; 49 backend pytest tests passed (`test_centralized_social_integrations.py`, `test_shared_social_mediums.py`, `test_medium_scheduling.py`, `test_phase4_publishing.py`, `test_phase6_automation.py`, `test_phase6_1_mediums.py`); all 107 frontend Vitest tests passed; Nuxt production build and Docker stack (`api`, `worker`, `scheduler`, `web`) rebuilt and verified healthy with live MySQL multi-account OAuth, failover, shared-Page multi-website connection, and unique-account quota checks.
- **Documentation**: Created `SOCIAL_MEDIA_INTEGRATIONS.md`, `FACEBOOK_OAUTH_SETUP.md`, and `SOCIAL_ACCOUNT_ARCHITECTURE.md`; updated `MEDIUM_MANAGEMENT.md`, `AUTOMATION_ENGINE.md`, `DATABASE.md`, `API.md`, and `PROGRESS.md`.
