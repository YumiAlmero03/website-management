# Social Account Architecture

## Architectural Overview

```mermaid
flowchart LR
    Settings["Settings: Social Media Integrations"] --> OAuth["social_oauth_connections<br/>(Multiple FB Users)"]
    OAuth --> Biz["social_businesses<br/>(Meta Business Portfolios)"]
    OAuth --> Auth["social_account_authorizations<br/>(Per-OAuth Page Token & Failover)"]
    Biz --> Auth
    Auth --> Account["social_publishing_accounts<br/>(Unique per Platform + External Page ID)"]
    Medium["Mediums<br/>(Backlink & Random Limits)"] --> Account
    Account --> Assign["website_social_account_assignments<br/>(Websites > Social Profiles > Connect Accounts)"]
    Assign --> W1["Website 1"]
    Assign --> W2["Website 2"]
    Account --> Planner["Editorial Planner<br/>(WeeklyPlanning: Limits per Unique Account)"]
    Planner --> Queue["MySQL Automation Queue<br/>(Task-First: Backlinks then Random)"]
    Queue --> Publisher["PublishingService<br/>(Multi-OAuth Failover + Backlink Bank)"]
```

## Core Design Principles

1. **Single Deduplicated Account Identity**
   - `social_publishing_accounts` enforces `UNIQUE (platform_key, external_account_id)`.
   - A Facebook Page discovered through multiple Facebook user accounts or multiple Business Portfolios maps to **one** `social_publishing_accounts` row with separate `social_account_authorizations` rows (`UNIQUE (publishing_account_id, oauth_connection_id)`).
2. **Many-to-Many Website Connections**
   - `website_social_account_assignments` enforces `UNIQUE (website_id, publishing_account_id)`.
   - Connecting Page 1 to Website 1 and Website 2 creates two website assignments pointing to the same `publishing_account_id`, each bridging to a website-scoped `social_profiles` row (`social_profiles.publishing_account_id`) so existing posts, revisions, schedules, publication history, and Backlink Bank records remain 100% compatible.
   - Removing an assignment from Website 2 deactivates only Website 2's bridged profile, flags unpublished Website 2 posts as `needs_review` (cancelling pending jobs/schedules), and never revokes OAuth, deletes the account, affects Website 1, or deletes historical publication records.
3. **Posting Limits Per Unique Account**
   - `WeeklyPlanning.prepare()` (`backend/app/services/editorial/weekly_planning.py`) groups eligible targets by unique `account_key` / `publishing_account_id`.
   - Medium limits (`backlink_post_count / frequency`, `random_post_count / frequency`) are calculated **once per unique publishing account** across all assigned websites.
   - Example: Facebook Medium = `2 backlinks/day + 3 random/day`:
     - Page 1 (Website 1 + Website 2) → `2 backlinks/day + 3 random/day` total (never doubled).
     - Page 2 (Website 1) → `2 backlinks/day + 3 random/day` total.
     - Combined across 7 days = `70 posts/week`.
4. **Balanced Round-Robin Backlink Distribution**
   - `distribute_account_slots()` allocates a shared Page's backlink slots evenly across assigned websites based on fewest prior reservations, continuing rotation seamlessly across subsequent days when assigned websites outnumber daily backlink slots.
5. **Multi-OAuth Credential Failover**
   - At publish time, `PublishingService.execute_job()` calls `SocialIntegrationService.resolve_publishing_credentials(publishing_account_id, website_id=post.website_id)`.
   - It verifies the account is active, the website assignment is active, and selects the first valid, unexpired, `publishing_permitted` authorization across all connected OAuth accounts.
   - If Facebook Account 1 is disconnected or expires while Facebook Account 2 still authorizes Page 1, Page 1 continues publishing automatically. If no valid authorization remains, publishing is blocked cleanly with `SOCIAL_REAUTH_REQUIRED`.
6. **Non-Destructive Migration**
   - Alembic migration `20261226_0041_centralized_social_integrations.py` creates all centralized tables, adds `publishing_account_id` bridge columns to `social_profiles` and `medium_publication_reservations` (with `UNIQUE (publishing_account_id, scheduled_at)`), and migrates existing website-specific Facebook API profiles non-destructively while flagging incomplete legacy profiles for administrator review.
