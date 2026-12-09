# Content Sources

Open **Content Sources** to register public references for random content, share-link drafts, and sports schedules. A source can belong to several websites. Use **Assigned mediums** to restrict a source to selected accounts. Leaving that field empty makes it available to eligible medium accounts on the assigned websites.

## Register a source

1. Select **Add source**, enter a name, select the source type, and provide its public URL if applicable.
2. Choose the medium accounts that may use it. Leave all accounts unchecked to make it available to every active medium, or assign it only to the intended accounts. For example, assign **PBA FB** and **PBA Official Schedule** to Facebook, and **Evolution** and **Polygon News** to the WordPress medium used for random content.
3. Select one or more usage modes. Add general instructions and any platform-specific directions. These settings describe how the administrator wants the reference used.
4. Set the refresh interval and activate the source. The default interval is 1,440 minutes.

The usage modes are **Share original post**, **Use as reference**, **Summarize information**, **Extract sports schedules**, and **Generate original content ideas**. Sharing uses an original public link and optional commentary. For example, assign the PBA sports schedule to an editorial medium, choose **Extract sports schedules** and **Use as reference**, then add “Use confirmed Philippine start times when preparing original matchup discussions.”

Platform instructions use the destination key, such as `telegram`, `wordpress`, or `editorial` for an editorial fallback. Editorial drafts use website writing guidelines, medium notes, source instructions, and destination instructions. Factual accuracy and administrator approval remain required. Retrieved pages and manually supplied text are reference material. Keep instructions in the source’s instruction fields.

A source’s URL and type identify its cached references. Once it has saved items, use a new source record for a different URL or type and archive the original when appropriate.

## Retrieval and diagnostics

**Refresh website sources** queues a managed job for the selected website. It checks due active sources assigned to that website, up to ten sources per run. The source refresh interval still applies when a job is queued manually. Review the queue and dry-run results in **Automation**. The **Content source refresh** and **Sports schedule synchronization** rules start disabled. The sports rule checks sports sources only. Set the appropriate rule to run on a schedule after reviewing its dependencies.

| Source type | Retrieval |
| --- | --- |
| RSS feed | Public RSS and Atom, with provider IDs and the original published timestamp when available. |
| News feed | Public RSS and Atom, with HTML extraction for an accessible public page when no feed entries are found. |
| Website page and Custom | Public HTML with a readable title and body. Custom sources without a URL use manual references. |
| Sports schedule | Recognized public match data on the official PBA schedule and structured `SportsEvent` data with identifiable teams, sport, and league. |
| Facebook, Instagram, X / Twitter, Threads, Telegram, YouTube, and Manual reference | Open the source’s cached items and add a manual reference. An administrator can register a separately authorized public RSS or Atom feed as an RSS source. |

The worker uses bounded public HTTP retrieval, checks robots policies along redirects, and honors a provider cooldown after HTTP 429. It reuses cached content and supports HTTP conditional requests when the provider supplies an ETag or Last-Modified value. The Resource Guardian can defer work under load. Access restrictions and unsupported or incomplete responses appear in the source’s retrieval status. Cached references remain available for review.

## PBA and NBA

The migration registers these two examples disabled and unassigned. Review the diagnostics before enabling ongoing refresh.

| Source | Observed behavior and available path |
| --- | --- |
| [Official PBA schedule](https://www.pba.ph/schedule) | The inspected public HTML exposes matchups, time labels, and venues. It displays a weekday, month, and day with no explicit match year or stable provider game ID in those rows. The adapter preserves these labels and attaches the reported Philippine timezone. Verify the full date and status before using the match for draft preparation. The fallback identity preserves time or venue corrections for the same day and matchup. When the provider gives no stable ID, confirm a changed match date manually using the existing fixture ID. |
| [Official NBA schedule](https://www.nba.com/schedule) | An ordinary HTTP request from the development environment returned HTTP 403. The seeded source uses the manual verified fixture path when that restriction persists. The NBA documents a separate user-facing calendar subscription in its [NBA eCal help article](https://support.watch.nba.com/hc/en-us/articles/42701077319703-Download-the-NBA-Schedule-to-your-Calendar). |

Open a sports source’s items and choose **Add fixture from source**. For an existing row, use **Edit fixture** to keep the existing match identifier. Record the original public URL, league, teams, confirmed starting time with its source offset, and status. The optional IANA timezone must agree with the offset if both are supplied. Include the venue when the source provides it. A corrected fixture with the same identifier updates the same record. A manual correction takes precedence over the automatically retrieved record for that identifier.

Confirmed times are stored in UTC and displayed in Asia/Manila. Automated random draft preparation uses verified upcoming matches with the scheduled status. An incomplete date, cancellation, postponement, completed match, live match, or unknown status stays available as history or for review.

## Administrator API

All routes below are under `/api/v1/content-sources`. Use an authenticated administrator session and the session-bound CSRF token for mutations.

| Request | Result |
| --- | --- |
| `GET /`, `POST /` | List or create sources. The list accepts an optional `website_id`. |
| `GET /{id}`, `PATCH /{id}` | Read or update one source and its website and medium assignments. |
| `POST /{id}/archive`, `POST /{id}/restore` | Update archive status while preserving history. |
| `POST /{id}/refresh` | Queue the selected website’s source refresh. Send `{"website_id": 42}` with an assigned active website. |
| `GET /{id}/items`, `POST /{id}/items/manual` | Read reference history or save a verified public reference. |
| `GET /{id}/sports`, `POST /{id}/sports/manual` | Read or verify structured fixtures. The response includes UTC `starts_at`, Philippine `starts_at_manila`, and any raw `reported_date` and `reported_time` from retrieval. |

A manual reference accepts `source_url`, `title`, optional `original_id`, `extracted_text`, and optional `published_at` with a timezone offset. A verified sports record accepts `source_url`, `original_id`, `sport`, `league`, `team_a`, `team_b`, `status`, optional `starts_at` with a timezone offset, optional `source_timezone`, and optional `venue`. Reuse a fixture’s existing `original_id` to correct its time, venue, or status.
