# Deferred manual QA issues

The administrator approved Phase 6 while continuing to evaluate Phase 5. The
original manual QA run had 14 passed, 10 failed, and 16 untested checks.
Follow-up implementation or lab evidence does not change the administrator's
manual verification status. Revisit each deferred item independently before
enabling its unattended dependency.

## Reported failures

| Module | Reported behavior | Priority | Verification status | Affected automation |
|---|---|---|---|---|
| Social Media | Published post URL and backlink tracking failed | P2 | Deferred, manual QA failed | Backlink verification |
| Search Console | Research analytics retrieval failed | P1 | Deferred, manual QA failed | Search Console refresh |
| Keyword Research | Keyword opportunities check failed | P1 | Deferred, manual QA failed | Keyword opportunity refresh, editorial planning |
| Keyword Research | Keyword cannibalization check failed | P1 | Deferred, manual QA failed | Content gaps, keyword opportunity refresh, editorial planning |
| Editorial Planner | Editorial preferences could not be configured | P1 | Deferred, manual QA failed | Weekly and monthly editorial suggestions, article generation |
| Editorial Planner | Editorial plan generation failed | P1 | Deferred, manual QA failed | Weekly and monthly editorial suggestions |
| Editorial Planner | Manual article topic creation failed | P0 | Deferred, manual QA failed | Editorial planning and article generation |
| Editorial Planner | Article topic approval failed | P0 | Deferred, manual QA failed | Approved article generation and article publishing |
| Articles | Full article generation failed | P0 | Deferred, manual QA failed | Article generation |
| Articles | Editor changes did not persist reliably after refresh | P0 | Deferred, manual QA failed | Article SEO validation and article publishing |

## Untested coverage

The original report supplied the count of 16 and named the pending coverage
areas without assigning row IDs. These 16 entries preserve all named checks,
including grouped checks for related controls. Each remains **Untested in
administrator QA**.

| # | Module and expected behavior | Priority | Affected automation |
|---|---|---|---|
| 1 | Article editor validates SEO title and description | P1 | Article SEO validation |
| 2 | Article editor preserves headings, links, and images | P0 | Article generation, SEO validation, publishing |
| 3 | Article editor suggests internal links and reuses approved anchor text | P1 | Article generation and SEO validation |
| 4 | Article editor retains revision history | P0 | Approved article publishing |
| 5 | Article editor exports the correct HTML and Markdown | P1 | Article publishing |
| 6 | Article publishing profiles can be configured and connections tested | P1 | Article publishing |
| 7 | Article approval gates publication | P0 | Article publishing |
| 8 | Manual export and publication records retain the actual article URL | P1 | Article publishing |
| 9 | WordPress adapter respects approval and captures permalink | P0 | Article publishing |
| 10 | Blogger adapter respects approval and captures permalink | P0 | Article publishing |
| 11 | Hashnode integration where the approved stack supports it | P2 | Article publishing |
| 12 | Registered websites retain settings and website isolation | P0 | All per-website rules |
| 13 | Content Library retains discovered content and Google index state | P0 | Scanning and index rechecks |
| 14 | Content Approval retains review state and approved keyword mappings | P0 | Approval preparation and social draft generation |
| 15 | Social Profiles retain authorized destinations and permission state | P0 | Social draft generation and scheduled social publishing |
| 16 | Social Media retains platform drafts and their approval state | P0 | Social draft generation and scheduled social publishing |

The [Phase 5 verification report](./PHASE_5_VERIFICATION.md) and [manual QA
guide](./PHASE_5_MANUAL_QA.md) remain available for later review.
