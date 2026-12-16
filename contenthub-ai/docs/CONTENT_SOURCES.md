# Content Sources

Open **Content Sources** to register public references for random content, share-link drafts, and sports schedules. A source can belong to several websites. Use **Assigned mediums** to restrict a source to selected accounts. Leaving that field empty makes it available to eligible medium accounts on the assigned websites.

## Register a source

1. Select **Add source**, enter a name, select the source type, and provide its public URL if applicable.
2. Choose the websites and medium accounts that may use it. An empty website list includes every active website. An empty medium list includes eligible accounts and website blogs. Assigning specific medium accounts restricts the source to those destinations.
3. Select one or more usage modes. Use **AI Instructions for Record Fetching** to describe which records and fields LocalAI should extract. Use **Content Generation Instructions** and platform directions to guide writing. Changing extraction instructions clears cached HTTP validators so the next refresh retrieves fresh evidence.
4. Set the refresh interval and activate the source. The default interval is 1,440 minutes.

The usage modes are **Share original post**, **Use as reference**, **Summarize information**, **Extract sports schedules**, and **Generate original content ideas**. Sharing uses an original public link and optional commentary. For example, assign the PBA sports schedule to an editorial medium, choose **Extract sports schedules** and **Use as reference**, then add “Use confirmed Philippine start times when preparing original matchup discussions.”

Platform instructions use the destination key, such as `telegram`, `wordpress`, or `editorial` for an editorial fallback. Editorial drafts use website writing guidelines, medium notes, source instructions, and destination instructions. Factual accuracy and administrator approval remain required. Retrieved pages and manually supplied text are reference material. Keep instructions in the source’s instruction fields.

A source’s URL and type identify its cached references. Once it has saved items, use a new source record for a different URL or type and archive the original when appropriate.

## Retrieval and diagnostics

**Refresh Source** queues only the selected source. It bypasses the normal interval while honoring an active refresh, a provider cooldown, emergency pause and Resource Guardian. The worker retrieves the URL in Python, checks robots rules, follows safe redirects and uses permitted Playwright rendering for JavaScript shells. It passes cleaned text and structured evidence to LocalAI. Website text cannot supply administrator instructions. Python validates the JSON and verifies the evidence before saving records. Source refresh never calls Gemini.

To run every Monday, open **Automation → Schedules**, select the website, then choose **Edit schedule & notes** for **Content source refresh**. Select **Weekly**, **Monday**, the desired time and **Asia/Manila**, then enable and save. This rule checks up to ten due active sources per run, including sports. **Sports schedule synchronization** checks only sports. If every source should run only on Monday, disable a separate daily sports rule. Keep the source interval shorter than one week so a late job does not skip the next Monday.

Open the source records to inspect **Retrieved**, **Newly added**, **Updated**, **Skipped** and **Invalid** counts. Use **View JSON** on an individual record. A failed refresh shows a diagnostic and keeps the last valid records. A partial result can include a reported date or time without a verified kickoff.

| Source type | Retrieval |
| --- | --- |
| RSS feed | Public RSS and Atom, with provider IDs and the original published timestamp when available. |
| News feed | Public RSS and Atom, with HTML extraction for an accessible public page when no feed entries are found. |
| Website page and Custom | Public HTML with a readable title and body. Custom sources without a URL use manual references. |
| Sports schedule | Structured event records or readable schedule text with identifiable participants. A verified starting instant requires a complete date, time and offset or supported timezone. |
| Facebook, Instagram, X / Twitter, Threads, Telegram and YouTube | A publicly accessible URL with extraction instructions, subject to provider access rules. Use manual references when access is restricted. |
| Manual reference | Add a verified public link and text directly. |

The worker uses bounded public HTTP retrieval, checks robots policies along redirects, and honors a provider cooldown after HTTP 429. It reuses cached content and supports HTTP conditional requests when the provider supplies an ETag or Last-Modified value. The Resource Guardian can defer work under load. Access restrictions and unsupported or incomplete responses appear in the source’s retrieval status. Cached references remain available for review.

## PBA and NBA

The migration registers these two examples disabled and unassigned. Review the diagnostics before enabling ongoing refresh.

| Source | Observed behavior and available path |
| --- | --- |
| [Official PBA schedule](https://www.pba.ph/schedule) | The public page can show a month, day, time and venue without a year or timezone. These labels can be previewed. Confirm the full date, timezone and status before using the match. |
| [Official NBA schedule](https://www.nba.com/schedule) | Some responses contain only filters and team names. If rendering still provides no verifiable fixtures, use a permitted structured source or enter verified fixtures manually. |

Open a sports source’s items and choose **Add fixture from source**. For an existing row, use **Edit fixture** to keep the existing match identifier. Record the original public URL, league, teams, confirmed starting time with its source offset, and status. The optional IANA timezone must agree with the offset if both are supplied. Include the venue when the source provides it. A corrected fixture with the same identifier updates the same record. A manual correction takes precedence over the automatically retrieved record for that identifier.

Confirmed times are stored in UTC and displayed in Asia/Manila. An official match ID takes priority. Otherwise the worker uses the league, normalized pair of teams and kickoff. It reconciles unambiguous corrections while preserving separate meetings.

## Planning and publication

Each scheduled post uses its own Manila publication date. For example, a Friday post in a plan prepared Monday can first use a match on Saturday. The planner prioritizes the nearest confirmed upcoming fixture, excludes matches already assigned for the destination, and requires a record verified within the past seven days. Cancelled, completed, live, postponed and undated records remain available for inspection. A confirmed replacement with a rescheduled status is eligible if its new kickoff qualifies.

When no fixture qualifies, the post shows **Awaiting Source Update**. Refresh or correct the source and explicitly recheck the topic or retry generation. Rescheduling, approval and publication check the saved reference against its current record. A material change blocks publication and requires review and renewed approval. The worker never generates replacement copy automatically. Match-backed WordPress.com schedules stay in the local publishing queue until due so this check can run before sending the article. Enable the appropriate article publishing rule and choose a polling interval suitable for the planned times.

## Administrator API

All routes below are under `/api/v1/content-sources`. Use an authenticated administrator session and the session-bound CSRF token for mutations.

| Request | Result |
| --- | --- |
| `GET /`, `POST /` | List or create sources. The list accepts an optional `website_id`. |
| `GET /{id}`, `PATCH /{id}` | Read or update one source and its website and medium assignments. |
| `POST /{id}/archive`, `POST /{id}/restore` | Update archive status while preserving history. |
| `POST /{id}/refresh` | Queue only this source. Optionally send `{"website_id": 42}` to select an assigned active website. |
| `GET /{id}/items`, `POST /{id}/items/manual` | Read reference history or save a verified public reference. |
| `GET /{id}/sports`, `POST /{id}/sports/manual` | Read or verify structured fixtures. The response includes UTC `starts_at`, Philippine `starts_at_manila`, and any raw `reported_date` and `reported_time` from retrieval. |

A manual reference accepts `source_url`, `title`, optional `original_id`, `extracted_text`, and optional `published_at` with a timezone offset. A verified sports record accepts `source_url`, `original_id`, `sport`, `league`, `team_a`, `team_b`, `status`, optional `starts_at` with a timezone offset, optional `source_timezone`, and optional `venue`. Reuse a fixture’s existing `original_id` to correct its time, venue, or status.
