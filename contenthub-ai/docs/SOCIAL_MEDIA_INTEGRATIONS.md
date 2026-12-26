# Social Media Integrations

ContentHub AI separates social media authentication, posting rules, website account assignments, weekly planning, and background execution into five distinct responsibilities:

| Module | Responsibility |
| --- | --- |
| **Settings → Social Media Integrations** | OAuth authorization, multiple user accounts per platform, Business Portfolio and Page discovery, token health/expiration, global account enable/disable, and Medium inheritance. |
| **Mediums** | Posting frequency (`Backlink post count / frequency`, `Random post count / frequency`), notes, and AI instructions inherited by social publishing accounts. |
| **Websites → Select Website → Social Profiles** | Connect existing authorized social publishing accounts to the current website via the **Connect Accounts** modal, edit website-specific instructions, or remove a website assignment without revoking OAuth. |
| **Editorial Planner** | Unified `M \| T \| W \| Thu \| F \| Sat \| Sun` weekly calendar generating slots once per unique publishing account and distributing backlinks round-robin across assigned websites. |
| **Automation** | Background queue execution, Resource Guardian enforcement, bounded retries, scheduled publishing with multi-OAuth credential failover, and Backlink Bank synchronization. |

## Supported & Planned Platforms

| Platform | Auth Method | Business Portfolios | Status |
| --- | --- | --- | --- |
| **Facebook** | OAuth 2.0 (Meta Graph API `v27.0`) | Supported (`/me/businesses`, `owned_pages`, `client_pages`) | **Active** |
| **Instagram** | OAuth 2.0 | Supported | Planned (Not yet implemented) |
| **Threads** | OAuth 2.0 | Not required | Planned (Not yet implemented) |
| **Telegram** | Bot Token (`bot_token`) | Not required | Planned (Not yet implemented) |
| **X / Twitter** | OAuth 2.0 PKCE | Not required | Planned (Not yet implemented) |
| **YouTube** | OAuth 2.0 | Not required | Planned (Not yet implemented) |
| **LinkedIn** | OAuth 2.0 | Supported | Planned (Not yet implemented) |
| **TikTok** | OAuth 2.0 | Not required | Planned (Not yet implemented) |

Future platforms use the same reusable `SocialIntegrationAdapter` interface in `backend/app/services/social/base.py` and `SocialIntegrationRegistry` in `backend/app/services/social/registry.py`. They are explicitly marked **Not yet implemented** until implemented and verified.

## Administrator Workflow

1. **Configure Meta App credentials once** in **Settings → Social Media Integrations** (`Meta App ID` + `Meta App Secret`, stored Fernet-encrypted in `application_settings`).
2. **Connect Facebook Account** (and optionally click **Connect Additional Account** to add more Facebook user accounts simultaneously — existing tokens and accounts are never overwritten).
3. **Refresh Businesses and Pages** or **Test Connection** at any time to sync Meta Business Portfolios, owned Pages, client Pages, directly managed Pages, permissions, and token expiration.
4. **Assign Social Mediums & Enable/Disable Accounts** in the **Centralized Social Account Registry** table inside Settings.
5. **Connect Pages to Websites** in **Websites → Select Website → Social Profiles → Connect Accounts**:
   - The current website is identified automatically (no website selector).
   - Select one or more authorized Pages using multi-select checkboxes and click **Save Connections** (never initiates a new OAuth login).
   - A Facebook Page already connected to Website 1 remains selectable for Website 2.
   - Removing a connection from Website 2 only detaches Website 2, flags Website 2's unpublished posts on that Page for review, and preserves OAuth tokens, Website 1's connection, and all historical publication records.
6. **Generate Weekly Plan** in **Editorial Planner**:
   - Calculates posting limits once per unique external Page ID (never multiplied by website assignments).
   - Distributes backlink slots round-robin across assigned websites.
   - Publishes approved posts automatically at scheduled times via Automation with multi-OAuth failover.

## Account Statuses

| Status | Meaning |
| --- | --- |
| **Publishing permitted** | Valid Page Access Token obtained, required Meta publish scopes granted, and Page tasks permit content creation (`CREATE_CONTENT` / `MANAGE`). |
| **Connected** | OAuth connection active and Page linked, pending full publish verification. |
| **Discovered** | Page discovered via Business Portfolio (`owned_pages` / `client_pages`), but Meta did not issue a Page Access Token for this user. Assign Full Control / Content access in Meta Business Suite and reauthorize. |
| **Missing permissions** | Required scopes (`pages_manage_posts`, `pages_read_engagement`, `pages_show_list`) or Page tasks (`CREATE_CONTENT` / `MANAGE`) are missing. |
| **Reauthorization required** | Token expired, revoked, or Page was no longer returned on refresh. |
| **Disconnected** | No active OAuth authorization remains for this publishing account; scheduled publishing is blocked until reconnected. |
