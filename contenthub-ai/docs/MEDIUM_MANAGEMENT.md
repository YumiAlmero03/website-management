# Medium management

Open **Mediums** and choose **Editorial**, **Social**, or **Manual**. Use
one Social medium per platform and link the website profiles for each page
or account. Keep separate accounts for each WordPress site or Telegraph
identity. Use **Manage platforms** to add a
platform option. An added platform is available for organization and manual
work. An unattended integration requires a supported adapter and verification.

Active accounts can be selected across active websites. Use **Websites →
Social Profiles** to link a website's existing Social profile to a Medium.
A linked legacy profile keeps its existing credentials and history. Manual
destinations show a **Manual** tag and use the posting task workflow.

## Posting targets and limits

Set a count and choose **Daily**, **Weekly**, or **Monthly** for each post
type. For example, set one backlink post daily and three random posts weekly.
Zero disables the corresponding post type. Website allocations can impose
additional limits. Editorial and Manual accounts keep their existing limits.

When an older account has more than one limit for a post type, **Review
required** shows the saved limits. Those limits continue to apply until you
choose a replacement. Editing the account's other fields keeps them in place.

The planner spreads the weekly count from Monday through Sunday and the
monthly count across the actual days of the month. Asia/Manila defines these
boundaries. Planned and reserved slots hold capacity. A failed draft keeps
its planned slot for retry. Cancelled publication reservations release
capacity. Published counts
use the recorded publication time. Manual email completion uses the slot and
has a separate completed count when there is no public publication URL.

## Social weekly planning

**Generate Weekly Plan** applies each Social target to every eligible
website and account pair. A website can have several accounts on one
platform. Profiles must be linked, active and enabled for generation.
Configured API profiles can receive drafts before connection verification.
Manual publishing profiles can also receive drafts. Archived and disabled
destinations are skipped.

For example, three daily backlinks and two daily random posts produce 35
slots per connection in a full week. Two connections produce 42 backlink
and 28 random slots. Weekly and monthly targets use the full calendar
period, so a week crossing a month boundary includes only its share of
each month. Existing planned, queued, scheduled and published work reduces
the available capacity.

Repeated links to the same account on one website count once. The planner
uses the provider target or account ID, then profile URL, then profile ID.
Keep the provider identity consistent across websites. For a shared page,
the planner interleaves the websites, applies the lowest active daily limit
and longest minimum interval, and checks publication history before posting.

In **Editorial Planner**, select a future week and **All websites**, then
click **Generate Weekly Plan**. The seven columns show the site, platform,
account, type, time and status. You can leave the page and return to see
progress. Repeat the action after linking a new account to fill gaps.

Open a social topic marked **Awaiting approval** to review its source and
planned time. Choose **Approve & generate** to queue the caption and
image. Random posts use the configured image generator. Backlink posts
include the reviewed URL and use the page's saved featured image or look
for one at that URL. If the image is unavailable, the draft shows a
warning and you can retry the image from **Social Media**.

The preview updates when the draft is ready. Check the caption, hashtags,
link and image, then choose **Approve & schedule**. The saved posting time
goes into the publishing queue with the approved revision. **Approve & queue now**
means the time has passed. Manual profiles get a reminder, and an undated
post stays approved until you schedule it. **Approve Weekly
Plan** applies the same actions to eligible items visible in the calendar.
New drafts still need approval after generation. **Clear Plan** keeps
approved social topics, their drafts and approved posts.

For **Awaiting Source Update**, refresh the assigned source or provide
approved pages and keywords. Use **Retry post** for a single future slot.
If the reviewed source changes before generation, review the replacement
and approve it again. Only verified integrations
can publish externally. Publication URLs and Backlink Bank updates follow
the existing publishing workflow.

## Editorial destinations

In **Editorial Planner**, choose a website, an assigned Editorial account,
and a post type when creating a topic or generating a plan. Backlink topics
use current approved Content Library targets. Random topics use source
items. Approve a topic before creating the article workspace. The article
editor preserves the usual review and approval workflow.

**Clear Plan** keeps approved editorial topics, their articles and reserved
slots, even when a draft needs review. Published items also stay in place.

**Website Blogs** and **Medium Blogs** open on **Pending topics** across
all websites. The list includes topics awaiting approval, approved topics
that need a draft and articles awaiting review. Each row names its website.
Opening a draft uses that site's publishing profiles and keywords without
changing the global website selector. Choose **All articles** to find
scheduled and published work.

In **Medium Blogs → Medium Publishing Profiles**, connect the account to WordPress,
Blogger, or Telegraph. WordPress accepts the website or API base URL, an
Application Password, and optional author and taxonomy IDs. Blogger accepts
OAuth credentials, a blog selected from the authorized account, and labels.
For Telegraph, supply the token for an existing account or use the explicit
account creation action. Telegraph drafts stay in ContentHub AI until an
approved article is sent to the public API. Unsupported destinations use the
existing article export and manual publication record.

For a planned article, **Approve & schedule** queues the approved revision
on its assigned, enabled publishing profile. The worker waits until both
the planned date and the reserved slot are due. Even with unattended
Telegraph generation turned off, explicitly approving the article schedules it.
Editing the approved content cancels its queued revision. Check the
[publishing worker and enabled rules](AUTOMATION_ENGINE.md#workers-and-publishing)
if an approved item stays scheduled after its date.

### Telegraph setup on aaPanel

If setup failed after saving a medium, reopen that medium and check for
a saved token. Use **Test Telegraph connection** when credentials are present.
If the status is `account_creation_pending`, verify the outcome before
requesting another account. A repeated account name can belong to an
archived medium. Current releases give the new integration a unique internal
name and keep credentials separate.

From the deployed `backend/` directory with the API's environment, check
the connection and compare the installed and expected revisions.

```sh
.venv/bin/python -m app.cli check-db
.venv/bin/python -m alembic current
.venv/bin/python -m alembic heads
```

If the revisions differ, follow the [deployment procedure](DEPLOYMENT.md)
to back up MySQL and apply reviewed migrations before restarting the API
and worker. Check the error class and MySQL code in the API log under
`$STORAGE_ROOT/logs/api.log`. Keep connection strings and tokens private.

The official API contracts describe destination capabilities. [WordPress
posts](https://developer.wordpress.org/rest-api/reference/posts/) · [Blogger
reference](https://developers.google.com/blogger/docs/3.0/reference) ·
[Telegraph API](https://telegra.ph/api)

## Manual posting

Open **Mediums → Manual tasks**. Review the prepared content, scheduled time,
target URL, and posting notes. Use the copy controls and open the destination
profile to do the external work yourself. Complete the task after posting and
record the public URL when applicable. Use cancellation to release an unused
slot. Manual accounts never dispatch an external publisher.


## Centralized Social Publishing Accounts Integration (2026-12-26)

- Social Mediums (`backlink_post_count / frequency`, `random_post_count / frequency`, `notes`, `ai_instructions`) are inherited by centralized `social_publishing_accounts` (configured in **Settings → Social Media Integrations**).
- Multiple Facebook Pages can inherit the same active Facebook Social Medium; conflicting or wrong-platform Medium assignments are blocked by `SocialIntegrationService.update_publishing_account`.
- Posting limits apply **once per unique `publishing_account_id`**, never multiplied by website assignments, OAuth connections, or Business Portfolios.
- Manual Mediums remain independent of OAuth, continue to support **Add Backlink** from both **Mediums** and **Websites → Social Profiles**, and enforce the one-manual-platform-per-website restriction.
- See [Social Media Integrations](SOCIAL_MEDIA_INTEGRATIONS.md) and [Social Account Architecture](SOCIAL_ACCOUNT_ARCHITECTURE.md).
