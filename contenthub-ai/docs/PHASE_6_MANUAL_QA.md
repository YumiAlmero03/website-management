# Phase 6 manual QA

Use a dedicated MySQL test database and a test website. Use mocked external
providers for actions that could publish real content.

1. Sign in and open **Automation → Website**. Compare two test websites. New
   rules should be disabled on both. Edit and enable one site's daily activity
   schedule and confirm the other site keeps its settings.
2. Set an interval schedule on the test site and trigger the aaPanel dispatcher
   or its CLI. Restart the worker after the job is queued. Verify the saved job
   completes once and that the next execution advances.
3. Select **Dry Run** on a blocked rule such as **Search Console refresh**.
   Verify the preview explains the dependency and records no API invocation.
   Verify **Enable** and **Run Now** are unavailable and the rule shows why.
4. Select **Emergency pause**. Verify new live work waits and a dry run remains
   inspectable. Use **Resume automation** and check that work resumes.
5. From **Job queue and history → Details**, exercise **Pause**, **Resume**,
   **Cancel job**, and **Retry job** on eligible test work. Verify the filters
   for site, job type, status, dates, and search. Review timing, attempts,
   results, counters, and safe error details.
6. Run the scanner and then enable keyword and approval preparation
   independently. Confirm the scanner reuses persisted pages and that prepared
   content appears in **Content Approval**. An approved mapping should remain
   unchanged after another run.
7. With mocked Gemini, approve a new non-baseline blog post and enable an
   eligible social profile. Run **Social draft generation** and inspect the
   draft in **Social Media**. Historical content should not start generation.
8. In **Content Library**, open an eligible, previously requested URL. Select
   **Record indexing request**, then dry-run and execute **Google index
   rechecks** with mocked Google. Confirm only recorded requests are checked.
   Confirm the normal manual action still checks batches of at most 10.
9. Test a timeout and simulated worker interruption. Verify transient work
   defers, permanent errors fail, and any ambiguous external action requires
   verification. Confirm emergency pause and recovery preserve domain data.
10. Open **Dashboard → Daily Activity**. Compare the counts with the underlying
    scan, content, approval, publishing, indexing, AI, and automation records.
    Check the scope and time zone.
