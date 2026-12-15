# ContentHub AI — Development Roadmap

Development proceeds strictly one phase at a time. Each phase ends with validation and Engineering Lead review before advancing.

---

## Phase 1 — Project Foundation *(Completed)*
- Monorepo documentation (`AGENTS.md`, `README.md`, `docs/*`), `.gitignore`, `.env.example`
- Nuxt 4 + TypeScript + Tailwind CSS v4 + Nuxt UI v4 + Pinia + Lucide Icons
- FastAPI + SQLAlchemy 2 + PyMySQL + Alembic + Argon2id + Fernet + `psutil`
- Initial MySQL migration (`20261126_0001`: `users`, `sessions`, `application_settings`, `activity_logs`)
- Single-administrator CLI initializer (`init-admin`) and DB checker (`check-db`)
- Secure login/logout, session cookies, CSRF protection, login rate limiting, protected routes

## Phase 2.1 — Website-Centric Refinement, Aggregated Discovery & Classifier *(Completed — Ready for Review)*
- Merged Brand identity & guidelines directly into Website Management (`websites` table; removed separate `/brands` sidebar/routes/API; kept global website selector; moved `media_assets` ownership to `website_id`)
- Administrator-defined Custom Website Categories under Settings (`website_categories` CRUD, archive, delete-when-unused guard, inline category creation)
- Simplified 5-field Register Website flow with expandable Advanced Settings (`website_type`, brand voice, custom endpoints, `crawl_batch_size`, `crawl_max_urls_per_run`, `single_source_only`)
- Fixed scanner bugs: replaced first-success-only discovery with true multi-source aggregation (`WebsiteDiscoveryManager`), isolated per-endpoint `ETag`/`Last-Modified` in `website_discovery_sources` (304 no longer drops items or halts sitemaps), supported recursive/custom `.php`/`.xml.gz` sitemaps detected by XML body, lifted 100-URL truncation via two-phase discovery (`website_scan_items`) + resumable batched extraction (`Discover URLs`, `Full Scan`, `Check New Content`, `Retry Failed URLs`, `Resume Incomplete Scan`)
- Deterministic URL classifier (`website_url_rules` + `classifier.py`) supporting `homepage`, `page`, `game_page`, `blog_index`, `blog_post`, `category`, `tag`, `archive`, `custom` + manual override pinning
- Redesigned Universal Content Library (`/content-library` -> `/api/v1/contents`) with 7 live-count tabs, per-URL failure inspection/retry, and 5-tab Website Detail Workspace (`/websites/[id]`)

## Phase 3 — Gemini AI Engine and Social Profile Management *(Completed — Ready for Review)*
- Official `google-genai` SDK integration (`ai_providers`) with Fernet-encrypted API keys, connection/probe tests, dynamic model refresh ranked Flash/Flash-Lite first, and zero silent paid fallback
- Website-owned Social Profiles (`platforms`, `social_profiles`) supporting multiple profiles per platform per website, manual vs API readiness modes (`auto_publish_enabled` locked `false`), and dynamic Fernet-encrypted credentials
- Reusable Website Knowledge Profiles (`website_knowledge_profiles` + revisions) synthesized from compact prioritized core pages with admin override preservation, field provenance, and stale fingerprinting
- Prompt Manager (`prompt_templates` + revisions) using restricted Jinja2 `SandboxedEnvironment`, explicit `ALLOWED_PROMPT_VARIABLES`, offline prompt preview without Gemini calls, and multi-tier scope precedence
- Python-first Token Optimization (`metadata_only` / `optimized` / `full`) and website-scoped SHA-256 `ai_response_cache`, paired with `ai_generation_jobs`, `ai_generation_logs`, CLI workers (`run-ai-job`, `run-pending-ai-jobs`), Resource Guardian protection, and post-baseline `blog_post` auto-scan generation hooks
- Multi-profile Social Draft Management (`social_posts`, `social_post_revisions`, `/social-media`, `/ai-management`, and 7-tab `/websites/[id]`) with zero manual platform checkboxes during generation, platform-aware length checks (X 23-char URL counting), edit/approve/reject/archive/regenerate workflows, and copy/download media helpers
- SEO Keyword Mapping & Content Approval Gate (`20261127_0005` — `content_keywords`, `content_approvals`, `/content-approval`, Keyword Map, `KeywordReuseService`, cannibalization detection): Python-first focus/secondary/anchor/image-alt suggestions, inline keyword editing during approval, single & bulk approve/reject/reopen workflows preserving approved keywords across scans, and automatic social generation strictly gated on approved post-baseline content & keywords

### Phase 3 Acceptance Criteria
- Newly discovered homepages, pages, game pages, and blog posts automatically enter the Content Approval queue (`awaiting_extraction` → `pending_review`) with Python-extracted focus keyphrase, secondary keywords, clickable link anchor variations, and factual image alt suggestions (never auto-approved; zero Gemini calls required per URL; zero fabricated search metrics).
- Administrators can review URL, extracted content preview, meta description, publication/discovery dates, and edit content classification, focus keyphrase, secondary keywords, anchors, and image alt text inline via always-open text boxes in `/content-approval` (without an Edit toggle) and `/content-library/[id]`.
- Approved keywords remain locked (`is_admin_locked`) across subsequent website scans, unchanged duplicates do not create duplicate approval requests, rejected URLs stay excluded from AI generation & unchanged rescans, and meaningful content updates transition to `needs_rereview`.
- Non-blocking cannibalization warnings highlight same-website focus keyphrase overlaps without auto-deleting/merging; `KeywordReuseService` serves approved mappings (`website_id`, `content_id`, `canonical_url`, `title`, `content_type`, `focus_keyphrase`, `secondary_keywords`, `anchor_text_variations`, `approval_status`).
- Automatic social draft generation runs **once** only when website auto-generation is active, social profiles are eligible, and newly published non-baseline `blog_post` content and keywords are both approved, injecting approved keywords/links into prompts & cache fingerprints while preserving already approved drafts.

## Phase 4 — Social Media Publishing *(Completed — Ready for Review)*
- Social Post editor (captions, variants, hashtags, UTM builder, character limits, language & brand guidelines)
- Modular Publisher Adapter interface + Priority 1 integrations: Facebook Pages Graph API & Manual Publishing fallback
- Post approval workflow (Manual / Semi-automatic default / Automatic rules)
- FullCalendar Standard Publishing Calendar (Month/Week/Day, drag-and-drop rescheduling, UTC storage -> `Asia/Manila` display)
- Publishing history & status verification

## Phase 4.1 — One-Click Google Indexing *(Completed — Ready for Review)*
- One Run Indexing button in the existing Content Library with a 10-URL maximum.
- Automatic Google Index status column and retained status filter; no URL selection, URL input, checkboxes, or separate indexing page.
- Persistent MySQL indexing jobs, existing CLI/Resource Guardian worker patterns, overlap prevention, and page-leaving-safe background progress.
- New-published and not-yet-inspected URLs prioritized, confirmed indexed URLs excluded, and active/pending URLs skipped.
- Google URL Inspection API verification limited to authorized Search Console properties.
- Python/optional browser technical checks, supported request-readiness preparation, and explicit "never confirmed" inspection/request history.
- Published social permalink capture and background backlink verification retained in the Phase 4 publishing workflow.

### Phase 4.1 Acceptance Criteria
- Clicking Run Indexing selects up to 10 distinct eligible database URLs for the selected website; no manual URL selection is required.
- Repeated runs advance through unattempted eligible records and never resubmit URLs already confirmed indexed.
- Button states cover queued/processing progress, completed counts, and deferred/overlap protection.
- Completion notification reports processed, indexed, skipped, ready-to-request, and failed counts.
- Ordinary pages do not use the restricted Google Indexing API; only supported Search Console inspection/request workflows are used.
- A successful inspection verdict plus indexed coverage state is the only condition recorded as confirmed indexed.

## Phase 5 — Editorial Planner & Article Editor *(In Progress — Not Ready for Review)*
- Implemented Search Console analytics/cache, deterministic keyword opportunities and content-gap analysis, Google Trends RSS display, website-scoped editorial settings/topics/weekly and monthly plans, protected APIs, Tiptap editing, SEO checklist validation, revisions, source/link workflows, and export.
- Implemented persistent Gemini article generation through the existing AI job service and approval-gated WordPress/Blogger background publishing with encrypted credentials, duplicate prevention, permalink capture, and mocked integration tests.
- Development DB was already at migration `20261128_0012`; no migration was applied during this work. Isolated MySQL migration/CRUD tests validate the schema and the fixed downgrade.
- Phase 5 remains incomplete: authenticated browser verification, credentialed live Search Console/Gemini checks, remaining richer planner/semantic grouping requirements, Hashnode API-contract verification, and administrator review remain outstanding.
- Keyword research & Google Search Console / Google Trends RSS integration
- Content gap analysis, topic clustering, content pillars, weekly/monthly editorial plans
- Topic-first approval workflow before outline or full article generation
- Tiptap free/open-source Article Editor with configurable non-blocking SEO guideline warnings, revisions, and Markdown/HTML/JSON export
- Priority 1 article publishers: WordPress REST API & Blogger API (+ manual fallback); Hashnode is blocked pending official API verification.

## Phase 6 — Automation, Resource Guardian & Analytics *(Authorized, in progress)*

The administrator approved Phase 6 while continuing to evaluate Phase 5. The
initial manual QA results and affected dependencies remain in
[Deferred Issues](./DEFERRED_ISSUES.md). Phase 6 engine readiness is assessed
separately from individual integration readiness.
- MySQL persistent job queue (`publishing_jobs`, `scheduled_tasks`) with transactional claiming, idempotency keys, retries, backoff, heartbeats, stale job recovery, and ambiguous publish verification
- Separate Python background worker (`backend/workers/`) supervised by Supervisor
- Active Resource Guardian enforcement via `psutil`
- Automated daily database backups with retention policy
- Analytics module (distinguishing measured data from estimates/unavailable metrics) and Chart.js visualizations

## Phase 6.1 — Medium Management and Content Sources

- Centralized Editorial, Social, and Manual accounts with website assignments,
  website-level allocations, and shared daily and monthly posting limits.
- Editorial Planner destinations, approved backlink targets, random topics
  based on cached source items, and manual posting tasks.
- WordPress, Blogger, and Telegraph integration options using existing
  credential storage and article approval. Existing Social integrations keep
  their capabilities and account history.
- Public source retrieval, sports schedule verification, and new disabled
  Automation rules. Phase 5 dependencies remain deferred.

## Phase 6.2 — Backlink Indexing Manager *(Implemented — Ready for Review)*

- Unified **Backlink Bank** (`backlink_records`) synchronizing published WordPress,
  WordPress.com, Blogger, Telegraph, Facebook, Twitter/X, and manual medium URLs with
  Tier 1 / Tier 2 / Tier 3 support and profile-permalink rejection.
- Sidebar **Backlink Indexing** page (`/backlink-indexing`) with single **Run Indexing**
  action, live job progress, 8 summary metrics, 6 filters, 13-column paginated table,
  and full inspection/history modal (no manual URL checkboxes).
- Centralized **Settings → Indexing Integrations** supporting multi-host IndexNow
  (key generation, `.txt` download, live ownership verification, strict host-scoped batch
  submission), multi-property Google Search Console (Website credential reuse, Service
  Account JSON, OAuth refresh tokens, URL Inspection API, Sitemaps API, Search Console
  deep-links, and manual Request Indexing tracking), and General Indexing Settings.
- Background CLI worker (`run-backlink-indexing-job`), Resource Guardian pressure
  deferrals, and 5 default-disabled Automation Engine handlers (`backlink_detect`,
  `backlink_verify`, `backlink_indexnow`, `backlink_google_inspect`,
  `backlink_index_recheck`) with zero Gemini/LocalAI calls. See [Backlink Indexing](BACKLINK_INDEXING.md).

## Phase 7 — QA, Security and Deployment
- Expanded automated, security, SSRF, and resource-pressure test suites
- Production `deploy/` configs (`nginx.conf`, `supervisor.conf`, `ecosystem.config.cjs`)
- Non-destructive `scripts/` (`setup.sh`, `deploy.sh`, `cron.sh`, `backup.sh`, `restore.sh`, `health-check.sh`)
- End-to-end backup/recovery drills and aaPanel rollout verification

## Weekly website blog generation

- Website-specific keyword selection, Monday–Sunday planning, and background
  article generation reuse the Blog Planner and Content Library.
- Explicit approval binds a revision to its publishing schedule. Verified CMS
  profiles use Automation, and websites without a supported integration can
  export approved drafts for manual posting.
- The weekly workspace reports confirmed publication and Search Console
  inspection progress. [Blog Generation](BLOG_GENERATION.md)
