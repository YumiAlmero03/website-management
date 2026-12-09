# Google Search Console Setup & Quota Policy

ContentHub AI reuses your existing encrypted Google credentials and Search Console verification service to inspect indexing status on authorized publishing domains and record official sitemap submissions.

## 1. Official Google API Policy Compliance

- **Search Console URL Inspection API (`urlInspection/index:inspect`):** Used exclusively to inspect URLs belonging to properties (`sc-domain:` or URL-prefix `https://host/...`) where your configured Google account has verified Search Console access.
- **Google Indexing API (`urlNotifications:publish`):** Restricted by Google to `JobPosting` and `BroadcastEvent` livestream pages. ContentHub AI **never** calls `urlNotifications:publish` for ordinary editorial articles, blog posts, social posts, or backlink pages, and **never** injects misleading structured data.
- **Manual Request Indexing Workflow:** When an authorized ordinary page returns `not_indexed` or `canonical_mismatch`, ContentHub AI marks `google_request_status = ready_to_request`, renders a direct link to Search Console's Inspection UI (`gsc_search_console_url`), lets the administrator click **Record Google Request** once submitted, and schedules automated rechecks.

## 2. Authentication Modes in Settings → Indexing Integrations

Create one or more configurations in **Settings → Indexing Integrations → Google Search Console Properties**:

1. **Reuse Website Credentials (`website_reuse`):**
   - Select any existing Website that already stores `encrypted_gsc_service_account_json` in Website Settings.
   - Avoids duplicating JSON files; uses Fernet-encrypted credentials directly.
2. **Dedicated Service Account JSON (`service_account`):**
   - Paste or upload a `.json` service-account key file via `/api/v1/indexing-integrations/google/{id}/upload-service-account`.
   - Grant the service-account `client_email` **Full User** or **Owner** access in Google Search Console for each target property.
   - Stored Fernet-encrypted (`encrypted_credentials_json`) and masked (`has_credentials: true`) in all API responses and logs.
3. **OAuth 2.0 Refresh Token (`oauth`):**
   - Uses existing OAuth client configuration (`GOOGLE_OAUTH_CLIENT_ID` / `GOOGLE_OAUTH_CLIENT_SECRET` or explicit client credentials) plus an authorized `webmasters` / `webmasters.readonly` refresh token.

## 3. Verifying Properties & Sitemaps

1. Save a Google Search Console configuration and click **Test Connection**.
2. ContentHub AI queries Search Console Sites API (`GET /webmasters/v3/sites`) to verify credentials and populate the property dropdown (`sc-domain:example.com` and `https://example.com/`).
3. Select the exact **Domain** or **URL-prefix** property and save.
4. For Websites with a configured `sitemap_url`, administrators can click **Submit Sitemap** inside the inspection drawer to ping Search Console's official Sitemaps API (`PUT /webmasters/v3/sites/{siteUrl}/sitemaps/{feedpath}`).

## 4. Quotas & General Settings

Recommended defaults under **Settings → Indexing Integrations → General Settings**:

- **Maximum URLs Per Run:** `10`
- **Requests Per Day:** `200` (enforced globally across Backlink Indexing inspection runs)
- **Skip Already Indexed URLs:** `Enabled` (`True`)
- **Monitoring Duration:** `30` days (`24h → 3d → 7d → periodic` rechecks for unindexed URLs)
- **HTTP `429` Handling:** Defers the active indexing job (`status = deferred`) cleanly respecting `Retry-After` without losing prior per-URL checkpoints.
