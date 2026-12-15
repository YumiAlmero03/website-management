# Automation Engine

**Automation** shows website rules, their next and last executions, dependency
readiness, searchable jobs, and the dispatcher and worker heartbeats. Rules
default to disabled. A manual **Run Now** starts an eligible action for the
selected website. **Dry Run** previews the intent and dependency state using
local data and records the preview in automation history.

| Handler | Readiness |
|---|---|
| Website scanning | Uses the existing incremental and resumable scanner for active sites |
| Keyword extraction | Uses deterministic Python with optional LocalAI refinement |
| Approval preparation | Prepares existing extracted content for human review |
| Social draft generation | Requires a verified Gemini configuration, a completed initial scan, enabled profiles, a fresh approval and keyword mapping, and an eligible non-baseline blog post |
| Google index rechecks | Requires verified Search Console access and explicit request evidence for each exact URL |
| Daily activity report | Reads recorded counts and stores them on the job |
| Backlink verification, Search Console refresh, editorial plans, content gaps, keyword opportunities, article generation, article SEO, and article publishing | Dependency-blocked pending administrator verification |
| Scheduled social publishing | Dependency-blocked pending per-run exact revision and connection verification |

The manual Content Library check retains its 10-URL cap. On a Content Library
detail page, **Record indexing request** records a previously made request. The
same operation is available through the API. The worker calls the Google URL
Inspection API only for eligible monitored URLs. It stops on a confirmed
indexed result or when the monitoring window closes. The scheduled recheck
budget applies to each authorized property over a rolling 24-hour period.
Each attempt revalidates the exact URL and its request evidence.

## Scheduling and execution

Hourly, daily, weekly, monthly, interval, and specific weekday rules store
their execution timestamps in UTC. Calendar rules use their configured time
zone (default Asia/Manila). Weekly rules take one weekday. Specific-days rules
take one or more weekdays. Monthly rules allow day 1 through 28 to give every
month a valid occurrence. Intervals run from the last dispatcher evaluation.

Each restart coalesces missed slots into at most one job per due rule and
advances the rule to its next future occurrence. Rules for the same website
retain independent due jobs. They share resource execution locks where their
work could overlap.

A worker claims a job transactionally, records its attempt and worker identity,
and refreshes its lease while the handler is active. A recovered, replay-safe
job uses the domain job and idempotency key already associated with that
attempt. An interrupted job whose side effects cannot be safely replayed moves
to **Needs Verification**. The engine does not automatically retry publication
with an unknown external outcome.

Temporary failures defer with bounded exponential backoff and any supported
provider retry time. Permanent validation or permission failures have a clear
error and no automatic retry. Resource pressure creates a deferred event with
the recheck reason. The app enforces one AI job and one Playwright browser slot
by default using process-shared locks under persistent storage.

The emergency pause stops new live work from starting. Work already executing
can finish its current operation, and dry-run previews and separate manual
domain features remain available. An administrator can pause queued work,
resume a paused job, cancel work before execution, and retry eligible failures.

```mermaid
flowchart LR
  Rules[Website rules] --> Cron[aaPanel Cron dispatcher]
  Cron --> Queue[(MySQL jobs)]
  Admin[Automation page] --> Queue
  Queue --> Claim[Supervisor worker claims and renews lease]
  Claim --> Gate{Pause, dependencies, resources}
  Gate -->|Ready| Service[Existing domain service]
  Gate -->|Unavailable| Events[(Execution events)]
  Service --> Events
  Service --> Domain[(Existing scanner, content, AI and indexing records)]
  Events --> Dashboard[Dashboard daily activity]
  Domain --> Dashboard
```

## Daily activity

The dashboard counts records in the application-local day. Content and
publication counts come from discovery, revisions, approvals, generation, and
publication records. Distinct exact URLs with a saved Google result count as
inspected. The first confirmed indexing result counts as newly indexed.
Recorded indexing requests and provider errors are excluded. Gemini request
counts use non-cache Gemini log entries, and token totals use measured fields.
Failure, deferral, blocked dependency, and Guardian totals come from durable
engine events. Pending approvals are current inventory. The report can be
filtered by website or website category.

Automation history retention applies to resolved engine history only. Keep
unresolved jobs and domain records through backups and recovery.

## Phase 6.1 rules

Content source refresh and sports schedule synchronization use cached data,
public source restrictions, shared execution locks, and durable provider
backoff. Dry runs show the intended activity and dependency readiness.

Backlink and random content preparation create draft Editorial topics and
reserve capacity. Backlink targets must have current approval. Random
preparation uses assigned references and excludes outdated or cancelled
fixtures. Manual task creation stages source links and posting instructions
for administrator review. Posting target calculation reads the account ledger.

Each post type uses the Medium's selected Manila day, Monday-to-Sunday week,
or calendar month. The scheduler spreads slots within the period and reads
existing plans, reservations, and publications before proposing new ones.
The account lock applies the capacity check again when a planner reserves a slot.

New rules start disabled. The separate unattended Editorial medium planning
rule remains dependency-blocked pending administrator verification of the
deferred Editorial Planner workflows. [Medium management](MEDIUM_MANAGEMENT.md) ·
[Content Sources](CONTENT_SOURCES.md)

## Phase 6.2 Backlink Indexing rules

Five optional, default-disabled replay-safe handlers integrate Backlink Indexing
with Automation schedules (`AI_KINDS` and `PUBLISH_KINDS` are excluded — zero
Gemini or LocalAI calls are made):

- `backlink_detect`: Synchronizes newly published Editorial, Social, and Manual
  medium URLs into `backlink_records`.
- `backlink_verify`: Runs SSRF-safe technical URL checks (HTTP status, redirects,
  robots, canonical, destination `<a href>`, anchor, and `rel`).
- `backlink_indexnow`: Submits unchanged-guarded batches only to enabled and
  verified IndexNow host integrations.
- `backlink_google_inspect`: Calls Google Search Console URL Inspection API on
  authorized properties (marks third-party URLs `not_verifiable`).
- `backlink_index_recheck`: Rechecks due monitored backlinks according to the
  `24h → 3d → 7d → periodic` cadence within `max_monitoring_days`.

All execution handlers (except `backlink_detect` DB sync) enforce the Settings
toggle `indexing.auto_processing_enabled`, respect Resource Guardian overload
deferrals, and honour daily quota limits. See [Backlink Indexing Manager](BACKLINK_INDEXING.md).

## Weekly website blogs

The `website_blog_prepare` handler reserves eligible keyword and time slots
and hands each draft to the existing article generation service. Manual
preparation specifies the selected Monday. Scheduled preparation reads the
website's Manila weekday and time. It starts disabled. The website settings
own both Blog Generation rules. The Automation workspace shows their state and
history.

The `website_blog_publish` handler only claims due approved website blog jobs
for its website. A connected same-site publishing profile enables its
five-minute due check. Manual-posting websites can export approved drafts.
Each managed publishing job pins an article revision. The worker rechecks
approval, due time, publication capacity, and sourcing before using the
existing CMS adapter. The publication ledger retains the confirmed URL,
failure details, and ambiguous outcomes. No worker automatically approves a
weekly article. [Blog Generation](BLOG_GENERATION.md)
