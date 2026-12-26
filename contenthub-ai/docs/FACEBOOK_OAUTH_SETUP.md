# Facebook OAuth Setup (Meta Graph API v27.0)

ContentHub AI authorizes Facebook accounts centrally in **Settings → Social Media Integrations** using official Meta Graph API `v27.0` endpoints.

## 1. Meta Developer App Prerequisites

1. Create or open your app at [developers.facebook.com](https://developers.facebook.com/).
2. Add **Facebook Login for Business** (or **Facebook Login**) to the app.
3. Under **Facebook Login → Settings → Valid OAuth Redirect URIs**, add your ContentHub AI Settings callback URL:
   - Production (HTTPS required): `https://your-admin-domain.com/settings?social_oauth_callback=1`
   - Local development: `http://localhost:3100/settings?social_oauth_callback=1`
4. Copy your **App ID** and **App Secret** from **App Settings → Basic**.

## 2. Graph API Endpoints Used

| Endpoint | Purpose |
| --- | --- |
| `GET /v27.0/oauth/access_token` | Exchanges OAuth code for short-lived token, then exchanges via `fb_exchange_token` for a ~60-day long-lived user token. |
| `GET /v27.0/me` | Identifies the authenticated Facebook user (`id`, `name`, `email`, `picture`). |
| `GET /v27.0/me/permissions` | Verifies actual granted vs declined scopes. |
| `GET /v27.0/debug_token` | Confirms token validity (`is_valid`), scopes, and exact expiration timestamp. |
| `GET /v27.0/me/accounts` | Cursor-paginated list of directly managed Pages, tasks, and Page Access Tokens. |
| `GET /v27.0/me/businesses` | Cursor-paginated list of authorized Meta Business Portfolios. |
| `GET /v27.0/{business-id}/owned_pages` | Cursor-paginated Business-owned Pages. |
| `GET /v27.0/{business-id}/client_pages` | Cursor-paginated Client/Shared Pages. |
| `GET /v27.0/{page-id}?fields=access_token` | Resolves a Page Access Token for a business-discovered Page when authorized. |

All Graph API list calls use cursor pagination (`paging.cursors.after` / `paging.next` cursor extraction) and send bearer tokens exclusively to `https://graph.facebook.com`.

## 3. Permissions, Access Levels & Meta App Review

| Permission | Purpose | Requirement |
| --- | --- | --- |
| `pages_show_list` | List Facebook Pages managed by the connected user | Standard Access in Development Mode (app admins/developers/testers); Advanced Access + App Review for external live users |
| `pages_read_engagement` | Read Page metadata, tasks, and engagement/permalink confirmation | Required alongside `pages_manage_posts` |
| `pages_manage_posts` | Publish text, link, and photo posts to Pages | Requires valid Page Access Token + Page `CREATE_CONTENT` / `MANAGE` task |
| `business_management` | Discover Meta Business Portfolios (`me/businesses`, `owned_pages`, `client_pages`) and Pages managed through Business Suite | Required for Business Portfolio discovery; Business Verification + App Review required for Advanced Access in Live Mode |

### Development Mode vs Live Mode

- **Development Mode (single-admin self-hosted use):** App Administrators, Developers, and Testers listed in **App Roles** can authorize Pages and Business Portfolios they manage without full public App Review.
- **Live Mode / External Accounts:** Requires Meta **App Review** approval for `pages_show_list`, `pages_read_engagement`, `pages_manage_posts`, and `business_management`, plus **Business Verification** where Meta mandates it for Business assets.
- **Granular Consent Dialog:** Always select all target Business Portfolios and Pages inside Meta's OAuth dialog (`auth_type=rerequest` is sent automatically so declined assets can be re-selected when reconnecting).

## 4. Connecting Multiple Facebook Accounts in ContentHub AI

1. Open **Settings → Social Media Integrations**.
2. Enter your **Meta App ID** and **Meta App Secret** once and click **Save App Credentials** (stored Fernet-encrypted; never shown in plain text).
3. Click **Connect Facebook Account** and complete Facebook Login.
4. Confirm discovered Business Portfolios and Pages appear in the **Centralized Social Account Registry**.
5. Click **Connect Additional Account** to authorize a second Facebook user account:
   - Existing accounts and tokens remain untouched.
   - If both accounts manage the same Facebook Page, ContentHub AI reuses the single centralized Page record and keeps both OAuth authorizations for automatic failover.
6. Verify publishing permissions:
   - Pages with a Page Access Token + `pages_manage_posts` + `CREATE_CONTENT`/`MANAGE` task show **Publishing permitted**.
   - Pages discovered only via Business Portfolio without a Page Access Token show **Discovered** (not assumed publishable) until Content/Full Control access is granted in Meta Business Suite and **Refresh Businesses and Pages** or **Reconnect Account** is run.

## 5. Connecting Pages to Websites

1. Go to **Websites → Select Website → Social Profiles**.
2. Click **Connect Accounts**.
3. Use the platform filter or search box, check one or more Facebook Pages, and click **Save Connections**.
4. Repeat on another website to share the same Facebook Page across multiple websites (its checkbox remains selectable with an `Assigned websites` indicator).

## 6. Security Controls

- **OAuth State Validation:** 32-byte cryptographically random state stored as SHA-256 hash (`social_oauth_state_sessions`), 15-minute TTL, single-use.
- **HTTPS Redirect Validation:** Non-localhost redirect URIs must use HTTPS and belong to `APP_URL` or `OAUTH_ALLOWED_REDIRECT_HOSTS`.
- **Fernet Encryption:** App ID, App Secret, User OAuth tokens, and Page Access Tokens are encrypted at rest with `APP_ENCRYPTION_KEY`.
- **Zero Frontend Secret Exposure:** API responses return only masked hints (`app_id_masked`, `app_secret_masked`) and statuses; logs pass through `redact_text`.
