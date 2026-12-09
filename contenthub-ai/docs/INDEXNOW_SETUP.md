# IndexNow Configuration & Verification Guide

ContentHub AI implements the official [IndexNow protocol](https://www.indexnow.org/documentation) using host-scoped batch submissions (`https://api.indexnow.org/indexnow`).

## 1. Host Scope Rules (Strict Ownership)

- An IndexNow key authorizes **only** URLs hosted on the exact hostname where the key verification file is publicly served.
- **Never** reuse a target website's IndexNow key to submit guest posts on third-party platforms (`wordpress.com`, `blogger.com`, `telegra.ph`, `facebook.com`, `x.com`) unless you genuinely control that exact publishing host and can host the verification text file on it.
- Backlinks hosted on third-party platforms you do not control are automatically excluded from IndexNow batches and marked `unsupported` or `key_verification_pending`.

## 2. Step-by-Step Setup in ContentHub AI

1. Navigate to **Settings → Indexing Integrations → IndexNow Host Configurations**.
2. Click **Add IndexNow Host** and fill in:
   - **Configuration Name**: Friendly label (e.g., `Self-Hosted Guest Blog`).
   - **Hostname**: Exact host (e.g., `blog.example.com`, without protocol).
   - **API Endpoint**: Default `https://api.indexnow.org/indexnow`.
   - **IndexNow Key** & **Key Location**: Leave blank to auto-generate a valid 32–64 hex token and default `https://<hostname>/<key>.txt`, or supply an existing key matching official IndexNow rules (`8–128` characters `[a-zA-Z0-9-]`).
3. Click **Download Key File** to download `<key>.txt` containing **only** the plain-text key string (`text/plain; charset=utf-8`).
4. Upload `<key>.txt` to the root of your publishing web server (e.g., `/var/www/blog.example.com/public/<key>.txt`), or configure the corresponding IndexNow WordPress plugin / custom route so `GET https://<hostname>/<key>.txt` returns HTTP `200 OK` with exact body `<key>`.
5. Click **Verify Host** inside **Settings → Indexing Integrations**. ContentHub AI fetches `keyLocation` over SSRF-protected HTTP, checks host matching and response contents, and records a permanent entry in `indexing_host_verifications`.

## 3. Batch Submission & Response Handling

ContentHub AI groups eligible newly accessible or materially updated URLs (`content_fingerprint` changed since `indexnow_last_submitted_hash`) by host configuration and sends:

```json
{
  "host": "blog.example.com",
  "key": "<public-verification-key>",
  "keyLocation": "https://blog.example.com/<public-verification-key>.txt",
  "urlList": ["https://blog.example.com/published-backlink-url"]
}
```

| HTTP Status | Recorded Outcome | Meaning & Behaviour |
|---|---|---|
| `200` | `accepted` | Batch accepted; records `indexnow_last_submitted_hash` so unchanged content is not repeatedly resubmitted. Does **not** mark Google Indexed. |
| `202` | `key_verification_pending` | Received by IndexNow; crawler validation of `keyLocation` is pending. |
| `400` / `403` / `422` | `failed` | Invalid payload, inaccessible key file, or host/protocol mismatch recorded with error details in submission history. |
| `429` | `rate_limited` | Honours `Retry-After` header (stores `indexnow_retry_after_at`) before permitting subsequent submissions. |
