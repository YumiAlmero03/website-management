# Phase 6 verification

Phase 6 introduces the central automation engine. The administrator
authorized this phase while Phase 5 review remains deferred. The ten original
failures and 16 untested checks are recorded in [Deferred Issues](DEFERRED_ISSUES.md).

## Engine scope

- Active website configuration, independent disabled-by-default rules,
  schedules, duplicate prevention, database claims, heartbeat and lease
  recovery, retry, cancellation, emergency pause, and searchable execution history.
- Existing scanner, keyword, approval, social draft, URL Inspection, and
  read-only daily reporting services remain the domain owners of their work.
- Dependency-blocked actions are shown individually. These include scheduled
  social publishing, backlinks, Search Console analytics, editorial plans and
  research, article generation, article SEO, and article publishing.
- Admin-confirmed previous indexing request records drive scheduled URL
  rechecks. Google Index remains visible in the Content Library. The manual
  limit remains 10 URLs.
- Website management, indexing, generation, and publication history are kept
  in the existing database. Phase 6 adds only the automation tables.

## Verification evidence

| Check | Scope | Status |
|---|---|---|
| Ruff and non-MySQL Pytest | 169 tests covering recurrence, local-day totals, authorization, CSRF, blocked previews, recovery, resource locks, and earlier regressions | PASS |
| Additive Alembic migration | Applied `20261128_0012 → 20261202_0013` on the dedicated MySQL 8.0.45 test schema. Earlier websites, content, keywords, approvals, articles, and publication counts were unchanged. Generated standalone SQL for this revision as well. | PASS |
| Live isolated job workflow | Used concurrent dispatcher and worker sessions against MySQL. Verified missed-run coalescing, duplicate suppression, completion, pause, cancel, dry-run preview, Resource Guardian deferral and recovery, job search, and dashboard totals. | PASS |
| Managed indexing with mocked Google | Tested recorded-only eligibility, rolling quota limits, exact URL matching after a deferred run, the monitoring cutoff, exclusion of already indexed URLs, manual indexing during pause, and rejection of direct child execution. | PASS |
| Managed AI with mocked Gemini | Verified that stale approvals fail before provider access, native workers skip automation-owned jobs, and manually requested jobs still run. | PASS |
| Frontend typecheck, Vitest, and production build | 35 tests covering Automation schedules, job controls, dashboard metrics, and earlier regressions | PASS |
| Local runtime protection | FastAPI liveness returned HTTP 200, the anonymous automation endpoint returned HTTP 401, and the anonymous Nuxt route redirected to login | PASS |
| Authenticated Chrome | Verified disabled-by-default rules, worker health, blocked dependencies, emergency pause, a zero-call dry run, the saved daily report in job history, and the daily dashboard. The default RAM threshold deferred live work on the QA host. A QA-only threshold override allowed the completion check. | PASS |
| Production aaPanel and live integration acceptance | Deploy using [aaPanel Scheduler Setup](AAPANEL_SCHEDULER_SETUP.md) and complete [manual QA](PHASE_6_MANUAL_QA.md) | Pending deployment and administrator review |

Use dry run and a dedicated site for live acceptance. External publishing
should be tested with mocked platform responses until the administrator
explicitly authorizes an external publication workflow.
