# Phase 5 manual QA

Use a test website and a dedicated test database. Sign in as the test administrator and select the test website in **Editorial Planner**. Record PASS, FAIL, PARTIAL, BLOCKED, or NOT IMPLEMENTED for each check. For failures, record the action, the visible message, and any job ID.

## Editorial Planner

| Check | Navigation and example | Expected result |
|---|---|---|
| Website preferences | **Editorial Planner → Website editorial settings**. Enter English, Clear and practical, Beginner hikers, PH, 700 words, 2 articles per week, 6 per month, and publication times `09:00, 14:30`. Enter guidelines and internal-linking rules, and use `{"title_min":45,"title_max":65}` for SEO preferences. Select **Save editorial settings**. | Reload and verify the values. Select a second website and confirm it retains its own preferences. |
| Approved keywords | **Content Approval → Keyword Map**. Find a test page with an approved primary keyphrase, secondary terms, and anchor text. In **Editorial Planner → Keyword research**, enter the approved phrase and select **Research**. | The planner shows matching approved evidence and its source. |
| Search Console performance | For a verified test property, use **Websites → [website] → Settings & Brand Profile → Google Index Checker → Test Account**. Then open **Editorial Planner → Search Console performance**, choose a range, and select **Refresh Search Console**. | Query, page, clicks, impressions, CTR, and position are displayed when Google returns them. Empty data and account, permission, quota, or network errors have separate messages. |
| Opportunities | **Editorial Planner → Keyword opportunities → Analyze opportunities**. Try once with saved Search Console data and once on a test website without it. | Each item shows its source, evidence, and action. Google metrics appear only where measured. Local content and keyword evidence remains available independently. |
| Keyword overlap | Seed two approved pages with a shared secondary phrase such as `weekend hiking checklist`. Select **Content gaps and keyword cannibalization → Analyze** and expand the result. | Review both URLs, keyword roles, similarity, search intent, and any Search Console evidence. A target is suggested when the evidence favors one. |
| Editorial plans | Select **Weekly**, **Monthly**, or **Custom dates** beside the website selector. For custom dates, choose two future dates. Select **Create weekly plan**, **Create monthly plan**, or **Create custom plan**. | The plan and proposed topics persist. Try the same evidence again and verify duplicate topics are prevented. Select **Edit topic** to revise a generated entry. |
| Manual topic | Under **Editorial topics**, enter `QA Weekend Trail Packing Essentials`, focus keyphrase `weekend trail packing essentials`, secondary keywords `trail safety checklist, beginner hiking equipment`, category `Hiking guides`, and a future publication date. Select **Add topic** and reload. | The topic remains visible on the selected website with its entered values. The action works independently of AI availability. |
| Topic approval and brief | On the saved topic, select **Approve topic**, then **Generate brief**. Expand **Article brief**. | Approval and the brief persist after reload. The brief contains an outline and the topic's SEO and editorial inputs. |

## Articles

| Check | Navigation and example | Expected result |
|---|---|---|
| Article generation | **Articles → Choose a topic → Create article**. Select the approved test topic and then **Generate with Gemini**. Leave for the planner and reopen the draft. | The same job remains visible. Wait for a final state and inspect the draft. A completed job saves article text and leaves approval to the administrator. Deferred and failed jobs show details. On a separate blank draft, test **Cancel** and verify the status remains visible after reload. |
| Editor persistence | In **Draft editor**, change **Title**, **SEO title**, and **Meta description**. Add an H2 with **Heading**, a link with **Link**, and an HTTPS image with **Image**, including alternative text. Select **Save draft** and wait for **All changes saved**, then reload the browser. | The same article opens with its saved heading, links, image, alternative text, and metadata. Test a blocked save separately and verify the warning and recovery path. |
| Internal links | Open **Internal links → Recommend from approved keywords → Insert link** on a relevant recommendation. Select **Save draft** and reload. | The approved anchor text and correct target URL persist in the article. |
| SEO and revisions | Select **SEO checks**. Review title length, description length, headings, images, links, and the labeled application score. Expand **Revision history**. | Warnings describe actual article issues. Saved revisions are listed. |
| Export and approval | Select **Markdown** and **HTML** and open both downloads. Select **Approve article**. | Each file contains the saved body in the selected format. Approval persists. |
| CMS profile and publication | In **CMS publishing**, select **New profile** and configure test WordPress or Blogger credentials. Save and select **Test**. In automated QA, use mocked provider responses. | The test reports the connection result and protects credentials. An approved draft can queue a publication job and store the returned URL in publication history. |
| Manual publication history | On an approved article that was published through a separately authorized workflow, enter its individual URL in **Publication history → Actual published article URL**, then select **Record URL**. | The URL appears with **Admin reported**. Use a synthetic URL for fixture-only QA. |
| Hashnode | Export **Markdown** for a manual Hashnode workflow. | Automated publishing is currently unavailable under the project's free-only integration requirements. Hashnode requires a Pro publication for its GraphQL write operations. [Hashnode API authorization](https://github.com/Hashnode/gql-skill/blob/main/skills/gql-api/references/auth-and-roles.md) |

## Social and earlier-phase regression checks

1. Open **Websites**, **Content Library**, **Content Approval**, **Connected Accounts**, and **Social Media** for the selected test website. Verify the registered website, source pages, approved keyword mappings, social profile, and social draft remain accessible.
2. Go to **Social Media → Published** on a site without published posts. Expect **No published posts yet**.
3. From an approved fixture draft, select **Manual Publish**. Try the profile homepage URL and expect it to be rejected. Enter an individual fixture permalink, for example `https://social.example.com/qa/posts/42`, plus external post ID `qa-42`. Select **Mark as Published**. The Published view shows the permalink, external ID, linked website target, and **Not Verifiable** in **Google Index** for an external site without an authorized property. Verify the record under **Publication History Log**.
4. Use the mocked job or a dedicated authorized staging post to check **Backlink**. A matching link in the post HTML is **Link verified**. A redirect to a login or profile page reports that the post could not be verified.
5. Open **Websites → [website] → Settings & Brand Profile → Google Index Checker** and verify the single **Run Indexing** action and its manual batch limit of 10. Inspect results in **Content Library** and reload. An indexed URL is skipped by later inspection batches.

Only publish external content with explicit administrator authorization. Keep live test results distinct from mocked adapter and fixture checks in [PHASE_5_VERIFICATION.md](./PHASE_5_VERIFICATION.md).
