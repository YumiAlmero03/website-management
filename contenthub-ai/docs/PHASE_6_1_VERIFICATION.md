# Phase 6.1 verification

The account audit found that Social profile and connection records already
own social credentials, and Editorial publishing profiles already own CMS
credentials. Revision `20261203_0014` associates those profiles with the
Mediums registry. Existing profile IDs and credential fields remain the
source of record. The approved Phase 5 backlog remains deferred.

| Check | Evidence |
|---|---|
| MySQL migration | Downgrade and re-upgrade of the base registry revision on the isolated MySQL test schema, followed by the additive weekly-limit and AI-instruction revisions through `20261203_0016`. Earlier counts were preserved. Temporary legacy Social and WordPress profiles kept their IDs, credential values, and original website links. |
| Shared capacity | Isolated MySQL verified that two websites racing for a shared account cannot both claim the same daily allowance. It also verified independent random and backlink limits, allocation, cancellation, and email completion without a public URL. |
| Editorial topics | MySQL-backed random preparation created a topic and slot using cached evidence. Tests cover separate quotas, rejection and cancellation effects, and reusable article source records. |
| CMS publication | Mocked Telegraph, WordPress, and Blogger cover connection and publication responses. Telegraph draft storage stays local. The tests check stale revisions and Blogger draft reuse. |
| Sources | Offline examples cover duplicate items, retrieval backoff, the manual path, rescheduling with a known ID, and Philippine time conversion. |
| Frontend | Nuxt typecheck, 43 Vitest tests, and the production build passed. |
| Authenticated Chrome | The local QA stack loaded Mediums, Manual tasks, both schedule examples, Editorial Planner, and Website Social Profiles. The editor allowed another account on the same platform and displayed simultaneous limits. New rules were disabled. The anonymous API returned HTTP 401 and the anonymous page redirected to login. |
| Automated verification | Ruff, 188 non-MySQL tests, seven isolated MySQL tests, 43 frontend tests, and the Nuxt typecheck and build passed. |

## Deployment and live verification

Production aaPanel deployment and live CMS account verification remain pending.
The automated checks use mocked CMS responses. Previously verified Social
adapters retain their scope. Platform-specific Social expansion and automated
Social drafts from new source items remain deferred.
Source preparation uses Python validation and selection, followed by the
existing Gemini article workflow after approval. Separate LocalAI
classification for source items remains pending.

The PBA page exposes fixture facts but may omit the calendar year. Incomplete
fixtures require date confirmation. Ordinary requests to the tested NBA
schedule received HTTP 403, so the example uses the verified manual fixture
form unless a permitted feed is configured. [PBA schedule](https://www.pba.ph/schedule) ·
[NBA schedule](https://www.nba.com/schedule) ·
[NBA calendar support](https://support.watch.nba.com/hc/en-us/articles/42701077319703-Download-the-NBA-Schedule-to-your-Calendar)

Use [Medium management](MEDIUM_MANAGEMENT.md), [Content Sources](CONTENT_SOURCES.md),
and [the manual QA checklist](PHASE_6_1_MANUAL_QA.md) for administrator review.
