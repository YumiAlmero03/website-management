# Phase 6.1 manual QA

Use a dedicated test website and mocked external publishers. Use Philippine
dates when comparing daily and monthly counts.

1. Open **Mediums**. Create two accounts on one platform. Verify each has its
   own notes, link, limits, and active state. Use category and search filters.
2. Assign a shared Editorial account to two sites and set a daily maximum of
   one backlink slot. Reserve a slot from the first site. Verify the second is
   blocked for that day and can reserve an independent random slot.
3. In **Editorial Planner**, plan one topic using an approved backlink target,
   then plan a random topic using an active source with cached items. Verify
   that unassigned and Social accounts cannot be selected. Reject the topic
   and verify its reservation is released.
4. In **Articles**, use mocked WordPress and Blogger connections to save and
   update a draft. Approve the current article revision and verify the
   publication job records the actual response URL. Check that an edited draft
   requires fresh approval.
5. In **Articles**, set up a Telegraph test profile with a mocked token.
   Test the connection and verify draft saves make no publishing request.
   On a mocked approved publish, verify a page path and URL are recorded.
6. Under **Websites → Social Profiles**, assign an existing Social account and
   a Manual account. Confirm the Manual tag and that legacy credentials and
   publication history are still visible through their existing screens.
7. Under **Mediums → Manual tasks**, prepare, copy, cancel, and complete a task.
   Complete an email task with no URL and verify it has no public backlink.
8. Under **Content Sources**, configure a test feed and a manual reference.
   Verify instructions, assignment filters, duplicate handling, and retrieval
   statuses. Enter verified sports fixtures with an offset and confirm
   Philippine times, schedule updates, and cancelled-game exclusion.
9. Under **Automation**, check the new rules are disabled. Dry-run each rule,
   then enable appropriate test rules. Simulate high resource usage and
   verify a recoverable deferral. Verify the prior Phase 5 gates remain closed.
