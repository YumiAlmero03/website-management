# Blog Generation

Open **Blog Generation**, choose an active website, an optional **Category**
filter, and a Monday–Sunday week, then select **Generate Weekly Blogs**. The
workspace displays active blog categories, planned and reserved articles,
selected categories, keyword selection/rejection audit details, approval and
publication progress, the confirmed public URL, and the latest Google indexing
status. Select an article title to open the existing **Website Blogs** editor.

## Website settings & Blog Categories

Open **Websites → Settings & Brand Profile → Blog Generation**.

1. **Schedule & publishing settings**: Set the number of posts per day, week,
   or month and the preferred time in `Asia/Manila`. Dates that have passed and
   already reserved times are skipped during generation. Set the article
   language, additional writing instructions, and a connected publishing profile
   for the same website (or **Manual posting**). Automatic weekly generation
   starts disabled. Approval is required for every article.
2. **Website-specific Blog Categories**: Configure the website's own topic
   categories (for example: `Casino`, `Slots`, `Live Casino`, `Sports`,
   `Fishing Games`, `Game Guides`). Administrators can add, edit, enable,
   disable, or remove categories per website. Blog Categories are kept separate
   from business `website_categories` and `WebsiteContent.content_type`.
3. **Website Scanner category discovery**: Running a website scan (or selecting
   **Discover from Website Scan**) extracts category candidates in Python from
   website navigation links, blog categories, category archive pages, JSON-LD
   structured data (`BreadcrumbList`, `articleSection`, `genre`, `about`),
   URL/content hierarchy, sitemap names/paths, and page/game classifications.
   LocalAI classifies and normalizes relevant categories and saves them as
   **suggested** (`source = "website_scan"`, `approval_status = "suggested"`,
   `is_enabled = false`) pending administrator approval. Rescanning never
   duplicates categories, never overwrites or deletes manual categories, and
   never reintroduces explicitly rejected or disabled categories.

## Category-based LocalAI keyword research & strict uniqueness

These rules supersede previous Blog Generation behavior that allowed reusing
existing website target keywords.

- **Balanced random category selection**: For each open weekly slot, ContentHub
  retrieves the website's active, approved Blog Categories and randomly picks an
  eligible category while distributing topics evenly across available
  categories. If a category yields no unused keywords after bounded attempts,
  the planner automatically tries another eligible category. Categories are
  strictly scoped per website.
- **LocalAI-exclusive keyword research (zero Gemini)**: LocalAI is the only AI
  provider used for keyword research and topic preparation. Python gathers
  grounded website context first (website name, knowledge profile, selected
  category, target audience, target country, website language, relevant existing
  content summaries, existing blocked keywords, Search Console metrics,
  authorized Content Source references, and centralized banned words) and passes
  it to LocalAI. LocalAI never returns the category name itself as the primary
  keyword and never invents search volume, difficulty, rankings, or URLs.
- **Strict unused keyword enforcement**: Every candidate primary keyword is
  verified against all keyword and content records belonging to the target
  website — homepage, regular pages, game pages, published blogs, primary focus
  keyphrases, secondary keywords, `target_keywords`, `keyword_bank`, existing
  drafts, planned/scheduled/reserved slots, and previously published articles.
  Existing keywords are never reused as a new primary keyword even when the
  proposed search intent differs. Uniqueness is enforced per website using
  Unicode NFKC + casefold + whitespace normalization, stemming, RapidFuzz
  similarity, existing SEO title / H1 / URL slug verification, and LocalAI
  semantic duplicate checks for borderline overlaps (without rejecting solely
  for incidental body word occurrence). Supporting keywords may still appear
  naturally inside articles when relevant.
- **Content inventory warning**: If the website has not completed an initial
  scan or has pending/failed extractions, Blog Generation displays a warning
  recommending refreshing the website scan.
- **Transactional keyword reservation & shortage reporting**: Accepted keywords
  are reserved immediately inside a `SELECT ... FOR UPDATE` website transaction
  with fresh inventory re-validation and database uniqueness constraints,
  preventing concurrent jobs from claiming the same keyword or slot.
  Reservations are retained on generation failure for retry, released when
  cancelled or rejected, and permanently marked `used` upon confirmed
  publication. When no unused keywords remain, Blog Generation reports the
  shortage and audit reasons instead of reusing existing website keywords.

## Title validation & article generation

Python validates both titles before reservation and article generation:

- **SEO title**: Must begin with the complete primary keyphrase and remain at
  most 60 characters.
- **Blog title**: Must contain the complete primary keyphrase and relate
  directly to the selected topic.

Gemini is used **only** for full article generation (one structured request per
article under normal conditions, with no automatic Gemini retries for invalid
drafts). All existing article generation rules remain enforced:

- Introduction of 100 words or fewer in a single paragraph, using the primary
  keyword once.
- At least one H2 and one H3, 1–2 short paragraphs per heading, sentences under
  20 words, natural keyword usage with no bolded keywords, and exactly one
  ending section.
- Centralized banned words validation.
- Five distinct internal destinations (1 homepage link in the introduction, 2
  regular/game page links, and 2 existing blog post links) checked for relevance
  by LocalAI against Content Library records, plus research references when
  needed.

## Approval, scheduling & publishing

From **Website Blogs**, preview and edit the draft, then approve it for the
planned time or another `Asia/Manila` time. Individual approval after
the planned time queues the post as soon as current limits and source
checks allow. Choose a verified website profile in Blog Generation settings
and enable **Scheduled website blog publication** in Automation. The worker
uses the approved revision and checks the destination again when due.
**Approve All Eligible
Articles** approves valid drafts whose publication time is still in the future.
Edits to approved content revoke approval and cancel any pending publication
job. Rescheduling preserves the approved content revision. Cancelling or
rejecting an unpublished draft releases its keyword reservation and slot.

Scheduled website blogs publish through verified WordPress REST, WordPress.com,
or Blogger profiles assigned to the website itself, or through **Manual
posting** (export Markdown, publish on the website, and record the public URL).
After confirmed publication, ContentHub stores the published URL and timestamp,
marks the primary keyword as `used`, updates the Content Library, and queues a
Search Console inspection when configured and within quota.

[Blog Planner](BLOG_PLANNER.md) · [Automation Engine](AUTOMATION_ENGINE.md)
