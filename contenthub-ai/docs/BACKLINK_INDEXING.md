# Phase 6.2 · Backlink Indexing Manager

ContentHub AI's **Backlink Indexing Manager** coordinates discovery, technical verification, search engine notification, and indexing status tracking across published backlink URLs while keeping existing Content Library indexing intact.

## 1. Architecture Overview

Backlink indexing tracks independent status fields per published backlink URL.

| Axis | Possible Values | Meaning |
|---|---|---|
| `backlink_verification_status` | `not_checked`, `verified`, `not_found`, `inaccessible`, `removed`, `verification_failed` | Technical fetch result confirming HTTP accessibility and destination anchor/link presence. |
| `google_index_status` | `not_checked`, `checking`, `indexed`, `not_indexed`, `canonical_mismatch`, `not_verifiable`, `inspection_failed` | Search Console URL Inspection result for an authorized property only. |
| `google_request_status` | `not_requested`, `ready_to_request`, `requested`, `unsupported`, `failed` | Administrator workflow tracking manual **Request Indexing** inside Google Search Console. |
| `indexnow_status` | `not_configured`, `not_submitted`, `queued`, `accepted`, `key_verification_pending`, `unsupported`, `rate_limited`, `failed` | Official IndexNow batch protocol response (`https://api.indexnow.org/indexnow`). |
| `twoindex_status` | `not_submitted`, `submitting`, `accepted`, `already_submitted`, `rate_limited`, `verification_required`, `failed` | Submission or lookup outcome for the configured 2index project. |

**Strict semantic separation:**

- HTTP `200 OK` confirms accessibility, **never** Google indexing.
- IndexNow `200` / `202` confirms search engine ping acceptance, **never** Google indexing.
- A 2index receipt tracks the provider submission. Google indexing status still comes from the separate Google inspection workflow.
- `canonical_mismatch` (Google chose a different canonical than the submitted URL) is stored distinctly from `indexed`.
- Third-party hosts without property ownership (`telegra.ph`, `facebook.com`, `x.com`, `twitter.com`) are marked `not_verifiable` for Google indexing and `unsupported` for direct IndexNow submission rather than being misclassified as unindexed.

## 2. Website Backlink Bank & Multi-Tier Synchronisation

Backlinks are unified into `backlink_records` without duplicates across `(root_website_id, referring_url_hash)`:

- **Automatic Sync:** Pulls published backlinks from Editorial `ArticlePublicationRecord` (+ `EditorialArticleLink`), Social `PublicationRecord` / `SocialPost` (preserving post permalinks and rejecting profile URLs via `publication_permalink`), and manual `MediumReservation` records.
- **Manual & Multi-Tier Entries:** Administrators can add Tier 1, Tier 2 (pointing to a Tier 1 `parent_backlink_id`), or Tier 3 (pointing to a Tier 2 parent) backlinks directly inside **Websites → [Website] → Backlink Bank**.

## 3. UI Surfaces

1. **Sidebar → Backlink Indexing (`/backlink-indexing`):**
   - No manual URL selection checkboxes or raw URL entry boxes.
   - Summary counters across 8 metrics (Total Published Backlinks, Google Indexed, Google Not Indexed, Google Not Verifiable, Pending Verification, IndexNow Accepted, Failed Submissions, Non-Indexable Pages).
   - Filters for Website, Medium, Platform, Backlink Tier (`tier_1` / `tier_2` / `tier_3`), Google Indexing Status, and IndexNow Status.
   - Single **Run Indexing** button with live progress bar, Cancel, and Retry controls backed by MySQL jobs (`backlink_indexing_jobs`) and `python -m app.cli run-backlink-indexing-job --job-id <id>`.
   - Detailed inspection modal displaying HTTP status, redirect chain, robots directives, canonical comparison, extracted `<a href>` / anchor / `rel`, 10-field Search Console inspection report, official Search Console deep-link, manual **Record Google Request**, **Submit Website Sitemap**, and full submission history.
2. **Settings → Indexing Integrations (`/settings`):**
   - **IndexNow Configuration:** Multiple hosts, key generation, `.txt` download, live verification check, enable/disable toggle, and hosting guide.
   - **Google Search Console Configuration:** Multiple authorized properties via existing Website GSC Reuse, dedicated Service Account JSON upload, or OAuth 2.0 refresh token, all encrypted via Fernet and masked in UI/logs.
   - **General Settings:** `max_urls_per_run` (default `10`), `requests_per_day` (`200`), `background_concurrency` (`1–5`), `recheck_frequency_hours` (`24`), `max_monitoring_days` (`30`), `auto_processing_enabled` (`False`), `skip_already_indexed` (`True`), and `retry_limit` (`3`).

## 4. 12-Step Execution Workflow & Scheduling

When an indexing run starts:

1. Sync published backlinks into the Backlink Bank.
2. Normalize URLs and exclude duplicates or URLs in active jobs.
3. Exclude recently inspected URLs within the cooldown window and skip `indexed` URLs when `skip_already_indexed` is enabled.
4. Select up to `max_urls_per_run` eligible records (`last_checked_at IS NULL` prioritized).
5. Check Resource Guardian pressure before and during execution (`critical` defers safely).
6. Run SSRF-protected technical URL verification (HTTP status, redirect chain, login wall, `robots.txt`, meta robots, `X-Robots-Tag`, canonical, destination `<a href>`, anchor text, `rel`, SHA-256 content fingerprint), using Playwright fallback only when required and permitted.
7. Queue unchanged/newly accessible URLs on **verified** IndexNow hosts into host-scoped batches (skipping URLs whose `content_fingerprint` matches `indexnow_last_submitted_hash`).
8. Match authorized Google Search Console properties (`sc-domain:` or URL-prefix) and call the Search Console URL Inspection API within the daily quota.
9. Record exact Google verdicts or mark unauthorized third-party hosts `not_verifiable`.
10. Prepare unindexed ordinary pages with `ready_to_request` + Search Console deep link for manual review (never calling Google's restricted Indexing API on ordinary articles or backlinks).
11. Submit host-scoped IndexNow batches handling `200`, `202`, `400`, `403`, `422`, and `429` + `Retry-After`.
12. Schedule the ongoing monitoring cadence (`24h` → `3d` → `7d` → `recheck_frequency_hours`) up to `max_monitoring_days`, stopping routine checks once confirmed `indexed`.

## 5. Automation Engine Integration

Phase 6.2 registers five optional, default-disabled handlers in `HANDLER_CATALOG` (zero Gemini or LocalAI calls):

- `backlink_detect`: Sync new published backlinks into Backlink Bank.
- `backlink_verify`: Technical accessibility and backlink presence verification.
- `backlink_indexnow`: Submit verified-host IndexNow batches.
- `backlink_google_inspect`: Inspect URLs belonging to authorized Search Console properties.
- `backlink_index_recheck`: Recheck due monitored backlinks.

See also [IndexNow Setup](INDEXNOW_SETUP.md), [Google Search Console Setup](GOOGLE_INDEXING_SETUP.md), and [Phase 6.2 Verification](BACKLINK_INDEXING_VERIFICATION.md).

## 2index

Set `TWO_INDEX_ENABLED=true` and add `TWO_INDEX_API_TOKEN` to the backend environment. Set `TWO_INDEX_ENABLED=false` to disable provider calls. Restart the backend so it loads the updated environment. The flag defaults to off, and the token stays in the server environment.

In **Settings → Indexing Integrations → 2index**, save an existing indexing project ID that accepts external URLs and run **Test Connection**. The connection test reads the project. The provider account must have API access. [2index API documentation](https://2index.ninja/api-documentation)

In **Backlink Indexing**, run the existing verification workflow first. **Submit via 2index** sends verified, indexable referring URLs matching the current filters, up to the configured per-run limit. The action requires confirmation because submissions can use 2index account credits. The worker submits each URL for Google and records its outcome separately from IndexNow and Google Search Console.

For an uncertain receipt, use **Check 2index status** in the backlink details. The check reads the existing project record and can confirm a queued or sent URL without adding it again.
