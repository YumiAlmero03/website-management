# Automation Engine

**Automation** has one schedule for each task. The dispatcher reads the active
website registry whenever it prepares a run. Registering or activating a
website makes it eligible for the next run without creating another schedule.

## Operating the queue

- **Edit** sets frequency, timezone, execution order, retry limit and notes.
  The switch enables or disables the rule. New rules start disabled.
- **Run All Due Tasks** uses the same due checks as cron. **Run Now** requests
  an enabled task immediately. If its current slot is already due, this consumes
  that slot. A future slot stays unchanged. **Dry Run** records a preview using
  local evidence and makes no provider requests.
- **Pause Automation** prevents new live claims and scheduled dispatch.
  Executing operations can finish. **Resume Automation** releases the pause.
  A preview is available during a pause.
- **View Execution Queue** shows the shared queue in claim order, including
  running jobs, pending work and deferred retries. Position is calculated
  before pagination and filtering. **View Execution History** shows finished
  work, including skips, blocks, failures, cancellations and outcomes needing
  verification. Search by website, task, worker, job number or error.
- Open **Details** for the reason, worker, attempts, timing, progress and
  recorded result. Pause, resume or cancel waiting jobs. Retry a failed or
  blocked job after correcting the cause. Reconcile an unknown publication
  outcome in its publishing module before another attempt.

A disabled integration can have a separate readiness warning. Enabling
unattended social publication, weekly or monthly editorial planning, or shared
editorial medium planning requires explicit administrator verification.
Unverified Social Media backlink checks, Search Console research, content gaps,
keyword opportunities and article SEO checks remain blocked. Backlink Bank
verification and Google URL inspection are separate supported operations.

## Scheduling and dependencies

Schedules store UTC timestamps. Calendar occurrences use the rule timezone
(default Asia/Manila). Hourly schedules use the selected minute. Weekly
schedules take one weekday, specific days take one or more, and monthly
schedules take a day from 1 to 28. Intervals count from evaluation time.
Missed occurrences coalesce into a single due slot. A daily run cannot bring
a future weekly or monthly task forward.

Lower order numbers go first among ready tasks. The default sequence is
website scanning, keyword extraction, shared source refresh, keyword research,
website blogs, editorial planning, social generation, Google indexing,
backlink indexing and the daily summary. Related tasks may share an order
number. Ties use the default group and task key.

The dispatcher takes the MySQL control row lock and inserts jobs in dependency
order, then in website ID order. For example, with two active websites, the
queue contains scan A, scan B, extract A, extract B. Jobs retain that order
across restarts. Pending administrator pauses and safely deferred jobs yield
their turn. Ordinary scheduled batches wait for queued and running work to
drain. Publishing is independent.

Each website job records prerequisite job IDs. A task can use the most recent
result of an enabled prerequisite, including when that prerequisite runs less
often. A waiting prerequisite defers its dependents without spending attempts.
An unsuccessful prerequisite blocks only the dependent website jobs, with the
job number and reason. Retry resolves the relevant prerequisite IDs again.
Availability checks also run at claim time, so changes in website status,
credentials or assignments can produce a visible skip.

| Work | Scope and safeguards |
|---|---|
| Scan, keyword extraction, approval preparation | Per active website. The existing scanner resumes incomplete work. Python prepares suggestions and preserves approved mappings. |
| Keyword research and website blogs | Per website. Active approved Blog Categories and LocalAI support research. Website posting frequency, slots, keywords, instructions, content and integrations stay local. Gemini generates final drafts through the existing quota and cache controls, normally one request per article. |
| Weekly and monthly editorial topics | Per website and period. Existing plans and content are checked first. Website blog plans remain separate. |
| Social drafts | Per website. Requires a completed initial scan, approved new content and keywords, eligible automatic profiles and a verified free-first Gemini provider. |
| Content source refresh and sports synchronization | One job per due supported source ID across both rules. An eligible active assignment supplies the context. Shared NBA and PBA sources retain caches, retrieval locks and provider cooldowns. Scheduled jobs never force a refresh. |
| Medium work | One job per eligible account for the given task. Explicit assignments restrict eligibility. Unrestricted accounts can serve active sites. Each posting type uses its account period, approvals, existing plans and capacity. The worker tries eligible sites in order until it can prepare the work. |
| Indexing and Backlink Bank | Website-scoped. Each inspection checks its property, URL evidence, monitoring window and quotas. The daily Google submission limit and sitemap setting stay on the website. Routine indexing and source refresh use no Gemini requests. |
| Daily activity, Resource Guardian and maintenance | Once globally. The summary uses saved records across sites in the application-local day. Monitoring records host capacity. Maintenance removes stored activity, AI, publishing, scan, indexing, approval and automation logs older than seven days, while protecting outstanding dependencies and domain records. |

Scheduled blog preparation targets the current Manila week on Monday and
the following week on other days. Manual preparation in Blog Generation keeps
its selected Monday. A manual source refresh still requires a valid assignment.
Neither domain action rewrites a schedule.

## Weekly planner jobs

With managed automation running, **Generate Weekly Plan** takes the queue
control lock and reserves missing Social slots in the same MySQL transaction
as the jobs. The response includes the plan ID, new job IDs and reservation
counts. The HTTP request makes no provider calls. Editorial preparation runs
in the worker with its existing limits. Manual destinations remain separate.

Each Social reservation has a unique key derived from the medium, website,
profile, post type, Manila date and slot number. The worker receives those
reservation IDs as planned post IDs. Backlink jobs enter the central queue
before random jobs, grouped by website, medium and account. The existing
job tracks attempts, progress, lease, errors and outcome. A repeated request
sees the existing reservations, including slots waiting for a retry.

Set `WEEKLY_SOCIAL_BATCH_SIZE` to 1–5 (default 5). Keep
`AUTOMATION_MAX_AI_JOBS=1` and `AUTOMATION_MAX_PLAYWRIGHT_JOBS=1` for the
conservative defaults. The writer can split a job further using model
context, output limits, platform length and measured token usage. The
worker checks the live claim and commits each validated draft and first
revision separately. A retry skips saved and edited posts. Provider
timeouts, retry limits, quota checks and Resource Guardian still apply.

Python selects approved, unused links from the assigned site. LocalAI
checks relevance. Random posts reuse validated Content Source records
within the refresh interval. Sports fixtures must start on a later Manila
date than publication. Insufficient evidence leaves the slot awaiting an
update. A connected eligible Gemini provider writes structured captions
only. LocalAI can write when no eligible Gemini provider is available.
Python validates planned IDs, duplicates and caption limits. Full articles
retain their separate single-request workflow.

The planner uses admin-only routes under `/api/v1/editorial/weekly-plans`.
POST the planning window, GET `/progress` with `starts_at`, `ends_at` and
optional `website_id`, or POST `/slots/{slot_id}/retry`. Both POST operations
require CSRF protection. A completed job never approves or publishes a draft.

## Workers and publishing

The existing Supervisor command runs one ordinary consumer and one dedicated
publishing consumer against the same MySQL jobs table. Each has its own
database advisory lock, including across multiple worker processes. Approved
scheduled articles, website blogs and social posts can run during long scans
or generation. Approval stores the revision and planned time in the social
or article publishing queue. **Scheduled social publishing**, **Scheduled
article publishing** and **Scheduled website blog publication** must be enabled
in **Automation → Schedules** for the corresponding destinations. Verify
that managed automation is on, the worker is available and automation is resumed.

The publishing consumer checks all three queues every
`AUTOMATION_WORKER_POLL_SECONDS` (default 5 seconds). The first poll at or
after the saved time can dispatch the site task without waiting for the
next recurring schedule or changing it. Future jobs are visible on the
post or article. The site task appears in **View Execution Queue** when due.
Busy workers, pauses, provider limits, retries and failed checks can delay
publication. Restart the automation worker when deploying worker changes.

Claims record a token, attempt, heartbeat and renewable lease. The worker
checks the token and pause again before execution. Resource Guardian defers
work when capacity is insufficient. AI and Playwright limits still apply.
Temporary failures use bounded exponential backoff and provider retry times.
Expired replay-safe jobs resume within their retry limit. Ambiguous side
effects require verification. The publishing services keep their own
approval, revision, connection, due-time, capacity and duplicate checks.
WordPress.com reconciliation runs within the website's article publication
task. Scheduled publishing never approves a website blog.

Managed mode disables competing API polling and legacy scheduled CLI paths for
publishing, scanning, indexing and Google submission. The old prune command
only dispatches due, enabled maintenance. Use the existing
[aaPanel worker and dispatcher](AAPANEL_SCHEDULER_SETUP.md).

## Upgrade and API

Apply Alembic through `20261218_0038` with the matching
worker, scheduler, API and frontend. Stop old dispatchers and workers during
the switch. No reset or rule deletion is required. The queue view uses MySQL
8 or later for window functions.

Revision `20261218_0038` adds weekly plans and generation fields to existing
reservations and links recognized older Social keys to posts and profiles.

Revision `20261216_0037` retains original website rules, their job references, events,
settings and pending work. Only global rules participate in new dispatches.
Matching schedules use the earliest enabled next run. If any matching rule
is enabled, the shared schedule is enabled. The first enabled rule supplies
notes, retry settings and custom priority. Higher legacy priorities convert
to lower execution order numbers. Conflicting cadences, times or timezones
produce a disabled **Review required** row. Edit and save the intended global
schedule, then enable it. Historical jobs retain their original rule and
website references.

The migration also imports daily Google submission times and preserves
article polling for queued Telegraph or WordPress.com work, remote scheduled
records or automatic Telegraph profiles where no article rule exists.
Enable **System maintenance** to run the seven-day log cleanup automatically.
Downgrade refuses to discard global job history.

Admin endpoints under `/api/v1/automation` use the existing session and CSRF
checks. Read `GET /rules`, update `PUT /rules/{kind}`, and request
`POST /rules/{kind}/run` with `dry_run` or `POST /run-due`. Explicitly verified
integrations use `approve_integration=true` on enable. Both run endpoints
return the number of jobs queued. Use `GET /jobs?view=queue` or
`GET /jobs?view=history`, `GET /jobs/{id}`, `POST /jobs/{id}/actions/{action}`
and `GET` or `PUT /settings`. The website-specific rule routes have been removed.

See [Blog Generation](BLOG_GENERATION.md), [Medium management](MEDIUM_MANAGEMENT.md),
[Content Sources](CONTENT_SOURCES.md) and [Backlink Indexing](BACKLINK_INDEXING.md).


## Centralized Social Weekly Planning & Publishing Failover (2026-12-26)

- **Task-first social generation queue:** `WeeklyPlanning.prepare()` reserves slots per unique social publishing account (`social_publishing_accounts.id` / `account_key`) and queues `weekly_plan` automation jobs in task-first order: all `backlink_post` batches across unique accounts first, then all `random_post` batches across unique accounts.
- **Unique-account limits & round-robin distribution:** A Facebook Page connected to multiple websites receives only its single Medium posting allowance, distributed evenly across assigned websites via `distribute_account_slots()`.
- **Scheduled publishing credential failover:** At execution time, `PublishingService.execute_job()` resolves active Page credentials via `SocialIntegrationService.resolve_publishing_credentials(publishing_account_id, website_id=...)`, automatically failing over across multiple connected OAuth accounts if one expires or is disconnected, and blocking publication if no valid authorization remains.
